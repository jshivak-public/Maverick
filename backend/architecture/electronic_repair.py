"""Safe deterministic repairs for typed electronic architecture graphs."""

from __future__ import annotations

import copy
import re
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence, Set, Tuple

from .capabilities import infer_capabilities, is_safety_control_component, normalize_category, slug, token
from .electronic_model import build_nets, extract_signal_roles, infer_protocol
from .semantic_contracts import is_root_operating_energy_source


def _effective_capabilities(component: Mapping[str, Any]) -> Set[str]:
    return set(infer_capabilities(component))


def _charging_lifecycle_only(component: Mapping[str, Any]) -> bool:
    """Return whether a node belongs only to the charging lifecycle.

    Dock contacts and chargers may expose outgoing positive edges, but they are
    not the reference source for the live robot power tree.  Keeping this test
    shared by source-root walkers prevents a charging dock from winning over
    the onboard battery when generated capability tags are incomplete.
    """
    caps = _effective_capabilities(component)
    if caps & {"charging_only", "battery_charger"}:
        return True
    identity = token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "role", "description", "type", "category",
    )))
    return bool(re.search(
        r"\b(?:onboard|on board)?\s*(?:lifepo4\s+)?charger\b|"
        r"\b(?:dock|docking|charge|charging)\s+(?:connector|contacts?|inlet|port|interface)\b",
        identity,
    ))


def _real_operating_source(component: Mapping[str, Any]) -> bool:
    """Shared root-source contract used by deterministic repair/provider walks."""
    if _charging_lifecycle_only(component):
        return False
    return is_root_operating_energy_source(component)


def repair_record(
    rule: str,
    subject_type: str,
    subject_id: str,
    field: str,
    original: Any,
    repaired: Any,
    confidence: float,
    changed_buildability: bool,
) -> Dict[str, Any]:
    return {
        "id": f"repair_{slug(rule)}_{slug(subject_id)}_{slug(field)}",
        "rule": rule,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "field": field,
        "original_value": original,
        "repaired_value": repaired,
        "confidence": float(confidence),
        "changed_buildability": bool(changed_buildability),
    }


def _append_repair(
    architecture: MutableMapping[str, Any],
    connection: Optional[MutableMapping[str, Any]],
    record: Mapping[str, Any],
) -> None:
    existing_ids = {item.get("id") for item in architecture.setdefault("repair_log", [])}
    if record.get("id") not in existing_ids:
        architecture["repair_log"].append(dict(record))
    if connection is not None:
        provenance = connection.setdefault("repair_provenance", [])
        if record.get("id") not in provenance:
            provenance.append(record.get("id"))


def _material_component(material: Mapping[str, Any], endpoint_pin: str = "") -> Dict[str, Any]:
    category = str(material.get("category") or material.get("type") or "Component")
    material_id = str(material.get("id") or slug(material.get("name"), "material_component"))
    return {
        "id": material_id,
        "part_id": material_id,
        "label": str(material.get("name") or material.get("exact_part") or material_id),
        "name": str(material.get("name") or material.get("exact_part") or material_id),
        "type": category,
        "category": category,
        "layer": "power" if "power" in token(category) or "battery" in token(material.get("name")) else "system",
        "role": str(material.get("why") or material.get("role") or "Operating component referenced by the graph."),
        "voltage": str(material.get("voltage") or material.get("notes") or ""),
        "interfaces": [endpoint_pin or "electrical interface"],
        "pins": [endpoint_pin] if endpoint_pin else [],
        "verification_status": material.get("verification_status") or "unverified",
        "source_material_id": material_id,
    }


def _can_synthesize_material(material: Mapping[str, Any]) -> bool:
    category = token(material.get("category") or material.get("type"))
    text = token(" ".join(str(material.get(key) or "") for key in (
        "name", "exact_part", "category", "why", "notes"
    )))
    if material.get("required") is False or token(material.get("selected_status")) in {"optional", "rejected"}:
        return False
    if category in {"tool", "support", "wiring", "assembly support", "mechanical structure"}:
        return False
    if any(term in text for term in ("multimeter", "oscilloscope", "smoke stopper", "soldering iron", "protoboard", "perfboard")):
        return False
    return category in {
        "power source", "external power source", "external interface", "controller", "sensor",
        "driver", "actuator", "display", "storage", "regulator", "power distribution",
        "communication", "connector", "passive",
    } or bool(material.get("operating_component"))


def synthesize_uniquely_referenced_material_components(architecture: MutableMapping[str, Any]) -> None:
    """Promote a uniquely referenced operating material into the graph.

    This is limited to exact endpoint references.  A BOM entry is never promoted
    merely because its name resembles an electrical component.
    """
    components = architecture.setdefault("components", [])
    existing_parts = {str(component.get("part_id") or "") for component in components}
    existing_ids = {str(component.get("id") or "") for component in components}
    materials = {
        str(material.get("id")): material
        for material in architecture.get("materials") or []
        if material.get("id") not in (None, "")
    }
    references: Dict[str, List[Tuple[MutableMapping[str, Any], bool]]] = {}
    for connection in architecture.get("connections") or []:
        for source in (True, False):
            prefix = "from" if source else "to"
            values = (
                connection.get(f"{prefix}_part_id"),
                connection.get(f"{prefix}_material_id"),
                connection.get(f"{prefix}_interface_id"),
                connection.get("source_part_id" if source else "target_part_id"),
                connection.get("source_material_id" if source else "target_material_id"),
            )
            for value in values:
                value = str(value or "")
                if value in materials:
                    references.setdefault(value, []).append((connection, source))
    for material_id, usages in references.items():
        if material_id in existing_parts or material_id in existing_ids:
            continue
        material = materials[material_id]
        if not _can_synthesize_material(material):
            continue
        endpoint_pin = next((
            str(connection.get("from_pin" if source else "to_pin") or "")
            for connection, source in usages
            if connection.get("from_pin" if source else "to_pin")
        ), "")
        component = _material_component(material, endpoint_pin)
        components.append(component)
        record = repair_record(
            "REPAIR.MATERIAL_COMPONENT",
            "component",
            component["id"],
            "components",
            None,
            {"id": component["id"], "part_id": component["part_id"]},
            1.0,
            True,
        )
        _append_repair(architecture, None, record)


def repair_external_ac_load_bom_links(architecture: MutableMapping[str, Any]) -> None:
    """Keep installer-supplied AC loads from inheriting a connector BOM row.

    Aggregate field loads are sometimes drawn as an eight-unit component but
    accidentally linked to the one terminal-block material used to connect
    them. That creates a false quantity blocker and corrupts cost accounting.
    For an explicit external 24 VAC valve/solenoid bank, create one external
    load BOM record with the represented quantity and rebind only when the
    existing link is absent or clearly names a connector/terminal rather than
    the load itself.
    """
    materials = architecture.setdefault("materials", [])
    components = architecture.setdefault("components", [])
    material_map: Dict[str, MutableMapping[str, Any]] = {
        str(material.get("id") or ""): material
        for material in materials
        if isinstance(material, MutableMapping) and material.get("id")
    }
    existing_ids = set(material_map)
    for component in components:
        if not isinstance(component, MutableMapping) or component.get("quantity_expanded"):
            continue
        identity = _ac_contract_identity(component)
        if not (
            re.search(r"\b(?:irrigation|zone|field)\b", identity)
            and re.search(r"\b(?:valves?|solenoids?|ac loads?)\b", identity)
            and re.search(r"\b(?:24\s*v\s*ac|24vac|vac|ac load)\b", identity)
        ):
            continue
        quantity = max(1, _declared_quantity(component))
        referenced_id = str(
            component.get("part_id") or component.get("bom_part_id")
            or component.get("source_material_id") or ""
        )
        referenced = material_map.get(referenced_id)
        referenced_text = token(" ".join(str(referenced.get(key) or "") for key in (
            "id", "name", "exact_part", "category", "why", "notes",
        ))) if referenced else ""
        clearly_wrong_link = bool(
            referenced
            and re.search(r"\b(?:terminal|connector|header|block|wire ferrule)\b", referenced_text)
            and not re.search(r"\b(?:valve|solenoid|field load|zone load)\b", referenced_text)
        )
        if referenced and not clearly_wrong_link:
            try:
                capacity = int(referenced.get("total_unit_quantity") or referenced.get("quantity") or 1)
            except (TypeError, ValueError):
                capacity = 1
            if capacity >= quantity:
                continue

        base_id = slug(f"{component.get('id')}_external_field_load", "external_field_load")
        material_id = base_id
        suffix = 2
        while material_id in existing_ids:
            material_id = f"{base_id}_{suffix}"
            suffix += 1
        material: MutableMapping[str, Any] = {
            "id": material_id,
            "name": component.get("label") or component.get("name") or "External 24 VAC field loads",
            "category": "External field load",
            "quantity": quantity,
            "active_quantity": quantity,
            "graph_quantity": quantity,
            "total_unit_quantity": quantity,
            "required": True,
            "selected_status": "external",
            "exact_part": "Installer-supplied 24 VAC irrigation valve solenoids",
            "why": "Represents the external field loads switched by the controller without charging them to the controller electronics BOM.",
            "notes": "Verify each valve coil voltage, steady-state current, inrush, cable length, and transformer capacity during installation.",
            "cost_scope": "excluded_external_field_load",
            "verification_status": "requires_confirmation",
        }
        materials.append(material)
        material_map[material_id] = material
        existing_ids.add(material_id)
        before = {
            "part_id": component.get("part_id"),
            "bom_part_id": component.get("bom_part_id"),
        }
        component["part_id"] = material_id
        component["bom_part_id"] = material_id
        component["source_material_id"] = material_id
        _append_repair(architecture, None, repair_record(
            "REPAIR.EXTERNAL_AC_LOAD_BOM_LINK",
            "component", str(component.get("id") or "field_load"), "bom_link",
            before, {"part_id": material_id, "quantity": quantity}, 0.99, True,
        ))


def synthesize_required_protection_material_components(architecture: MutableMapping[str, Any]) -> None:
    """Promote required electrical protection BOM entries into the live graph.

    Protection parts are often described only in the model-authored BOM because
    they do not own a functional subsystem. A required TVS, MOV, snubber,
    flyback diode, filter, or clamp is nevertheless part of the buildable
    topology. Promote only explicitly required/selected electrical protection
    entries; the topology-specific closure passes below still decide where the
    terminals belong and keep ratings as verification obligations.
    """
    components = architecture.setdefault("components", [])
    represented = {
        str(value)
        for component in components
        if isinstance(component, Mapping)
        for value in (
            component.get("id"), component.get("part_id"),
            component.get("source_material_id"),
        )
        if value not in (None, "")
    }
    protection_re = re.compile(
        r"\b(?:tvs|transient voltage suppressor|mov|varistor|snubber|flyback|freewheel|"
        r"surge suppress|esd protect|clamp diode|protection network|input protection|"
        r"analog protection|voltage divider|resistor divider|divider resistor|series resistor|"
        r"adc filter|analog filter|filter capacitor|decoupling capacitor|bypass capacitor|"
        r"bulk capacitor|bulk capacitance|low[ -]?esr(?: electrolytic)?(?: capacitor)?|"
        r"esc input capacitor|input bulk capacitor|transient suppression capacitor|"
        r"emi filter|common mode choke|current limiting resistor|pull[ -]?(?:up|down))\b",
        re.IGNORECASE,
    )
    for material in architecture.get("materials") or []:
        if not isinstance(material, Mapping):
            continue
        material_id = str(material.get("id") or "")
        if not material_id or material_id in represented:
            continue
        status = token(material.get("selected_status") or material.get("status"))
        if material.get("required") is False or status in {"optional", "rejected", "future"}:
            continue
        category = token(material.get("category") or material.get("type"))
        identity = token(" ".join(str(material.get(key) or "") for key in (
            "id", "name", "exact_part", "category", "type", "why", "notes", "role",
        )))
        explicit_category = category in {
            "protection", "surge protection", "electrical protection",
            "snubber", "esd protection",
        }
        if not explicit_category and not protection_re.search(identity):
            continue
        component = _material_component(material)
        component.update({
            "id": material_id,
            "part_id": material_id,
            "source_material_id": material_id,
            "type": "Passive",
            "category": "Protection",
            "normalized_category": "passive",
            "quantity": material.get("quantity") or 1,
            "capabilities": ["passive", "protection"],
            "power_requirements": {
                "requires_positive_supply": False,
                "requires_return": False,
            },
            "render_in_graph": True,
            "required": True,
            "verification_status": material.get("verification_status") or "requires_confirmation",
        })
        components.append(component)
        represented.add(material_id)
        _append_repair(architecture, None, repair_record(
            "REPAIR.REQUIRED_PROTECTION_COMPONENT",
            "component",
            material_id,
            "components",
            None,
            {"id": material_id, "part_id": material_id},
            0.99,
            True,
        ))



_BULK_CAPACITOR_MATERIAL_RE = re.compile(
    r"\b(?:bulk capacitor|bulk capacitance|low[ -]?esr(?: electrolytic)?(?: capacitor)?|"
    r"esc input capacitor|input bulk capacitor|transient suppression capacitor)\b",
    re.IGNORECASE,
)


def _bulk_capacitor_material_text(material: Mapping[str, Any]) -> str:
    return " ".join(str(material.get(key) or "") for key in (
        "id", "name", "exact_part", "category", "type", "why", "notes", "role",
    ))


def _bulk_capacitor_owner(
    architecture: Mapping[str, Any],
    material: Mapping[str, Any],
    capacitor_id: str,
) -> Optional[MutableMapping[str, Any]]:
    """Return one provable owning powered component, otherwise None."""
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    for key in (
        "target_component_id", "owner_component_id", "owning_component_id",
        "associated_component_id", "circuit_component_id",
    ):
        candidate = components.get(str(material.get(key) or ""))
        if candidate is not None and str(candidate.get("id") or "") != capacitor_id:
            return candidate

    material_text = token(_bulk_capacitor_material_text(material))
    connections = [edge for edge in architecture.get("connections") or [] if isinstance(edge, Mapping)]
    candidates: list[tuple[int, str, MutableMapping[str, Any]]] = []
    for component_id, component in components.items():
        if component_id == capacitor_id or "passive" in _effective_capabilities(component):
            continue
        incident = [
            edge for edge in connections
            if component_id in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }
        ]
        if not any(_edge_has_power_conductor(edge, "positive") for edge in incident):
            continue
        if not any(_edge_has_power_conductor(edge, "return") for edge in incident):
            continue
        identity = token(_ac_contract_identity(component))
        score = 0
        if component_id and re.search(rf"\b{re.escape(token(component_id))}\b", material_text):
            score += 30
        label_words = {
            word for word in re.findall(r"[a-z0-9]+", identity)
            if len(word) >= 4 and word not in {"component", "module", "board", "power"}
        }
        score += 3 * sum(
            1 for word in label_words if re.search(rf"\b{re.escape(word)}\b", material_text)
        )
        if re.search(r"\b(?:esc|electronic speed controller)\b", material_text) and re.search(
            r"\b(?:esc|electronic speed controller)\b", identity
        ):
            score += 20
        if re.search(r"\b(?:driver|motor)\b", material_text) and re.search(
            r"\b(?:driver|motor controller|motor driver)\b", identity
        ):
            score += 12
        candidates.append((score, component_id, component))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], item[1]))
    if len(candidates) == 1:
        return candidates[0][2]
    if candidates[0][0] > candidates[1][0] and candidates[0][0] > 0:
        return candidates[0][2]
    return None


def repair_required_bulk_capacitor_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Materialize and place a required bulk capacitor across one known rail.

    No capacitance, voltage rating, ESR, or ripple-current value is invented.
    The repair acts only when the BOM/material text explicitly identifies a
    bulk/transient capacitor and one powered owning circuit has exactly one
    positive supply edge and one return edge.  Ambiguous placement remains a
    structural finding for promotion by the blocker resolver registry.
    """
    components = architecture.setdefault("components", [])
    component_map: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in components
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.setdefault("connections", [])
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}

    for material in architecture.get("materials") or []:
        if not isinstance(material, MutableMapping):
            continue
        material_id = str(material.get("id") or "")
        if not material_id or material.get("required") is False:
            continue
        if token(material.get("selected_status") or material.get("status")) in {"optional", "rejected", "future", "external"}:
            continue
        if not _BULK_CAPACITOR_MATERIAL_RE.search(_bulk_capacitor_material_text(material)):
            continue

        capacitor = next((
            component for component in components
            if isinstance(component, MutableMapping)
            and material_id in {
                str(component.get("id") or ""),
                str(component.get("part_id") or ""),
                str(component.get("bom_part_id") or ""),
                str(component.get("source_material_id") or ""),
            }
        ), None)
        if capacitor is None:
            capacitor = _material_component(material)
            capacitor.update({
                "id": material_id,
                "part_id": material_id,
                "bom_part_id": material_id,
                "source_material_id": material_id,
                "type": "Passive",
                "category": "Passive",
                "normalized_category": "passive",
                "capabilities": ["passive", "bulk_decoupling"],
                "required": True,
                "render_in_graph": True,
                "power_requirements": {"requires_positive_supply": False, "requires_return": False},
                "verification_status": material.get("verification_status") or "requires_confirmation",
            })
            if material.get("exact_part") not in (None, ""):
                capacitor["exact_part"] = material.get("exact_part")
            components.append(capacitor)
            component_map[material_id] = capacitor
            material["graph_component_id"] = material_id
            material["graph_representation_status"] = "materialized"
            _append_repair(architecture, None, repair_record(
                "REPAIR.REQUIRED_BULK_CAPACITOR_COMPONENT", "component", material_id,
                "components", None, {"id": material_id, "part_id": material_id}, 0.99, True,
            ))

        capacitor_id = str(capacitor.get("id") or material_id)
        incident = [
            edge for edge in connections
            if capacitor_id in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }
        ]
        if len(incident) >= 2 and len(capacitor.get("across_nets") or []) >= 2:
            continue

        owner = _bulk_capacitor_owner(architecture, material, capacitor_id)
        if owner is None:
            continue
        owner_id = str(owner.get("id") or "")
        owner_edges = [
            edge for edge in connections
            if owner_id in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }
        ]
        positive_edges = [edge for edge in owner_edges if _edge_has_power_conductor(edge, "positive")]
        return_edges = [edge for edge in owner_edges if _edge_has_power_conductor(edge, "return")]
        if len(positive_edges) != 1 or len(return_edges) != 1:
            continue
        positive_edge, return_edge = positive_edges[0], return_edges[0]
        positive_net = str(positive_edge.get("net_id") or positive_edge.get("label") or positive_edge.get("id") or "supply")
        return_net = str(return_edge.get("net_id") or return_edge.get("label") or return_edge.get("id") or "return")
        if not positive_net or not return_net or token(positive_net) == token(return_net):
            continue

        positive_terminal = _ensure_discrete_interface(
            capacitor, pin="CAP_POS", name="Bulk capacitor positive terminal", direction="passive",
            interface_role="bulk_capacitor_positive", interface_kind="power_input",
            signal_roles=["POSITIVE"], current_role="none",
        )
        return_terminal = _ensure_discrete_interface(
            capacitor, pin="CAP_NEG", name="Bulk capacitor return terminal", direction="passive",
            interface_role="bulk_capacitor_return", interface_kind="ground",
            signal_roles=["GROUND"], current_role="return",
        )

        def peer_endpoint(edge: Mapping[str, Any]) -> tuple[str, str, str]:
            if _connection_endpoint_id(edge, source=False) == owner_id:
                return (
                    _connection_endpoint_id(edge, source=True),
                    str(edge.get("source_interface_id") or edge.get("from_interface_id") or ""),
                    str(edge.get("source_pin") or edge.get("from_pin") or ""),
                )
            return (
                _connection_endpoint_id(edge, source=False),
                str(edge.get("target_interface_id") or edge.get("to_interface_id") or ""),
                str(edge.get("target_pin") or edge.get("to_pin") or ""),
            )

        created: list[MutableMapping[str, Any]] = []
        for role, original, terminal, net_name in (
            ("positive", positive_edge, positive_terminal, positive_net),
            ("return", return_edge, return_terminal, return_net),
        ):
            peer_id, peer_interface_id, peer_pin = peer_endpoint(original)
            peer = component_map.get(peer_id)
            if peer is None:
                created = []
                break
            edge_id = _unique_connection_id(
                f"{peer_id}_to_{capacitor_id}_{'positive' if role == 'positive' else 'return'}", used_ids
            )
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=peer,
                target_component=capacitor,
                ground=role == "return",
                source_interface_id=peer_interface_id,
                target_interface_id=str(terminal.get("id") or ""),
                source_pin=peer_pin or ("GND" if role == "return" else "POSITIVE"),
                target_pin=str(terminal.get("pin") or ("CAP_NEG" if role == "return" else "CAP_POS")),
                rule="REPAIR.REQUIRED_BULK_CAPACITOR_ACROSS_RAIL",
                reason="Placed the required bulk capacitor across the exact existing supply and return nets of its unambiguous owning circuit.",
                confidence=0.98,
            )
            edge["net_id"] = net_name
            edge["label"] = net_name
            edge["display_label"] = net_name
            edge["verification_status"] = "requires_confirmation"
            created.append(edge)
        if len(created) != 2:
            continue
        connections.extend(created)
        capacitor["across_nets"] = [positive_net, return_net]
        capacitor["owning_component_id"] = owner_id
        if material.get("owning_circuit_id") not in (None, ""):
            capacitor["owning_circuit_id"] = material.get("owning_circuit_id")
        elif owner.get("owning_circuit_id") not in (None, ""):
            capacitor["owning_circuit_id"] = owner.get("owning_circuit_id")
        if material.get("subsystem_id") not in (None, ""):
            capacitor["subsystem_id"] = material.get("subsystem_id")
        elif owner.get("subsystem_id") not in (None, ""):
            capacitor["subsystem_id"] = owner.get("subsystem_id")
        obligations = capacitor.setdefault("verification_obligations", [])
        for obligation in (
            "Verify required capacitance and tolerance from load transient requirements.",
            "Verify capacitor working-voltage rating against the actual rail including transients.",
            "Verify ESR, ripple-current rating, temperature rating, and physical placement at the owning circuit input.",
        ):
            if obligation not in obligations:
                obligations.append(obligation)
        material["graph_component_id"] = capacitor_id
        material["graph_representation_status"] = "connected_across_known_rail"
        _append_repair(architecture, None, repair_record(
            "REPAIR.REQUIRED_BULK_CAPACITOR_ACROSS_RAIL", "component", capacitor_id,
            "across_nets", None, [positive_net, return_net], 0.98, True,
        ))
    architecture["connections"] = connections

def _analog_signal_edge(edge: Mapping[str, Any]) -> bool:
    classification = token(edge.get("classification") or edge.get("connection_kind"))
    protocol = token(edge.get("protocol"))
    roles = {token(value).upper() for value in edge.get("signal_roles") or []}
    text = token(" ".join(str(edge.get(key) or "") for key in (
        "id", "label", "display_label", "interface", "description",
        "source_pin", "target_pin", "from_pin", "to_pin",
    )))
    return bool(
        classification in {"signal", "control", "data"}
        and (
            protocol == "analog"
            or "ANALOG" in roles
            or re.search(r"\b(?:adc|analog|ain|aout|sensor signal)\b", text)
        )
    )


def _controller_ground_interface(component: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    existing = next((
        interface for interface in component.get("typed_interfaces") or []
        if isinstance(interface, MutableMapping)
        and (
            interface.get("interface_kind") == "ground"
            or re.search(r"\b(?:gnd|ground|0v|vss|return)\b", token(" ".join(str(interface.get(key) or "") for key in ("name", "pin"))))
        )
    ), None)
    if existing is not None:
        return existing
    return _ensure_discrete_interface(
        component,
        pin="GND",
        name="Logic ground reference",
        direction="passive",
        interface_role="ground_reference",
        interface_kind="ground",
        signal_roles=["GROUND"],
        current_role="return",
    )


def repair_required_analog_conditioning_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Materialize and wire required analog divider/filter BOM contracts.

    Model output often lists a four-channel moisture-input resistor divider and
    ADC filter capacitors in the BOM but omits them from the live graph.  This
    compiler uses already represented sensor->ADC edges as the authority: it
    inserts divider channels inline and filter capacitors from each ADC net to
    the receiving controller reference.  No pin number or resistor value is
    invented; those remain attached as verification obligations.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    materials = {
        str(material.get("id") or ""): material
        for material in architecture.get("materials") or []
        if isinstance(material, Mapping) and material.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}

    def identity(component: Mapping[str, Any]) -> str:
        material = materials.get(str(component.get("part_id") or component.get("source_material_id") or ""), {})
        return token(" ".join([
            _ac_contract_identity(component),
            " ".join(str(material.get(key) or "") for key in ("name", "exact_part", "why", "notes", "category")),
        ]))

    dividers = [
        component for component in components.values()
        if re.search(
            r"\b(?:voltage divider|resistor divider|divider resistor|analog protection resistor|"
            r"adc scaling resistor|input scaling resistor|moisture analog protection resistor)\b",
            identity(component),
        )
    ]
    filters = [
        component for component in components.values()
        if re.search(
            r"\b(?:adc filter capacitors?|analog filter capacitors?|input filter capacitors?|"
            r"moisture adc filter|rc filter capacitors?)\b",
            identity(component),
        )
    ]

    def sensor_controller_edges() -> List[Tuple[MutableMapping[str, Any], MutableMapping[str, Any], MutableMapping[str, Any], bool]]:
        output = []
        for edge in connections:
            if not _analog_signal_edge(edge):
                continue
            source = components.get(_connection_endpoint_id(edge, source=True))
            target = components.get(_connection_endpoint_id(edge, source=False))
            if source is None or target is None:
                continue
            source_controller = "controller" in _effective_capabilities(source)
            target_controller = "controller" in _effective_capabilities(target)
            if source_controller == target_controller:
                continue
            controller = source if source_controller else target
            sensor = target if source_controller else source
            output.append((edge, sensor, controller, source_controller))
        return output

    # Insert one aggregate divider block inline with every unconditioned analog
    # sensor path.  One physical graph node may represent several identical
    # resistor channels; channel_count records that multiplicity explicitly.
    if dividers:
        divider = sorted(dividers, key=lambda item: str(item.get("id") or ""))[0]
        divider_id = str(divider.get("id") or "analog_divider")
        if not any(divider_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)} for edge in connections):
            candidates = sensor_controller_edges()
            if candidates:
                original_connections = list(connections)
                rebuilt: List[MutableMapping[str, Any]] = []
                candidate_ids = {id(item[0]) for item in candidates}
                for edge in original_connections:
                    if id(edge) not in candidate_ids:
                        rebuilt.append(edge)
                for channel_index, (edge, sensor, controller, controller_was_source) in enumerate(candidates, 1):
                    source_component = sensor
                    target_component = controller
                    sensor_interface_id = str(
                        edge.get("target_interface_id" if controller_was_source else "source_interface_id")
                        or edge.get("to_interface_id" if controller_was_source else "from_interface_id")
                        or ""
                    )
                    controller_interface_id = str(
                        edge.get("source_interface_id" if controller_was_source else "target_interface_id")
                        or edge.get("from_interface_id" if controller_was_source else "to_interface_id")
                        or ""
                    )
                    sensor_interface = _component_interface(sensor, sensor_interface_id) or _ensure_discrete_interface(
                        sensor,
                        pin=str(edge.get("target_pin" if controller_was_source else "source_pin") or f"AOUT{channel_index}"),
                        name=f"Analog sensor output {channel_index}",
                        direction="output",
                        interface_role="analog_output",
                        interface_kind="analog",
                        signal_roles=["ANALOG"],
                    )
                    controller_interface = _component_interface(controller, controller_interface_id) or _ensure_discrete_interface(
                        controller,
                        pin=str(edge.get("source_pin" if controller_was_source else "target_pin") or f"ADC{channel_index}"),
                        name=f"ADC input {channel_index}",
                        direction="input",
                        interface_role="analog_input",
                        interface_kind="analog",
                        signal_roles=["ANALOG"],
                    )
                    divider_in = _ensure_discrete_interface(
                        divider,
                        pin=f"CH{channel_index}_IN",
                        name=f"Divider channel {channel_index} input",
                        direction="input",
                        interface_role=f"analog_divider_input_{channel_index}",
                        interface_kind="analog",
                        signal_roles=["ANALOG"],
                    )
                    divider_out = _ensure_discrete_interface(
                        divider,
                        pin=f"CH{channel_index}_OUT",
                        name=f"Divider channel {channel_index} output",
                        direction="output",
                        interface_role=f"analog_divider_output_{channel_index}",
                        interface_kind="analog",
                        signal_roles=["ANALOG"],
                    )
                    ground = _controller_ground_interface(controller)
                    divider_ground = _ensure_discrete_interface(
                        divider,
                        pin=f"CH{channel_index}_GND",
                        name=f"Divider channel {channel_index} ground",
                        direction="passive",
                        interface_role=f"analog_divider_ground_{channel_index}",
                        interface_kind="ground",
                        signal_roles=["GROUND"],
                        current_role="return",
                    )
                    base_label = str(edge.get("label") or edge.get("net_id") or f"ANALOG_CH{channel_index}")
                    in_edge = _generic_control_edge(
                        edge_id=_unique_connection_id(f"{edge.get('id')}_divider_input", used_ids),
                        source_component=source_component,
                        target_component=divider,
                        source_interface=sensor_interface,
                        target_interface=divider_in,
                        source_pin=str(sensor_interface.get("pin") or sensor_interface.get("name") or "AOUT"),
                        target_pin=f"CH{channel_index}_IN",
                        protocol="analog",
                        signal_role="ANALOG",
                        label=f"{base_label}_RAW",
                        reason="Inserted the required analog protection/scaling divider inline with the existing sensor-to-ADC path.",
                    )
                    out_edge = _generic_control_edge(
                        edge_id=_unique_connection_id(f"{edge.get('id')}_divider_output", used_ids),
                        source_component=divider,
                        target_component=target_component,
                        source_interface=divider_out,
                        target_interface=controller_interface,
                        source_pin=f"CH{channel_index}_OUT",
                        target_pin=str(controller_interface.get("pin") or controller_interface.get("name") or "ADC"),
                        protocol="analog",
                        signal_role="ANALOG",
                        label=f"{base_label}_SCALED",
                        reason="Connected the divider output to the same controller ADC endpoint selected by the generated architecture.",
                    )
                    ground_edge = _make_power_edge(
                        architecture,
                        edge_id=_unique_connection_id(f"{divider_id}_ch{channel_index}_ground", used_ids),
                        source_component=controller,
                        target_component=divider,
                        ground=True,
                        source_interface_id=str(ground.get("id") or ""),
                        target_interface_id=str(divider_ground.get("id") or ""),
                        source_pin=str(ground.get("pin") or "GND"),
                        target_pin=f"CH{channel_index}_GND",
                        rule="REPAIR.REQUIRED_ANALOG_DIVIDER_GROUND",
                        reason="Referenced each analog divider channel to the receiving controller ground.",
                        confidence=0.99,
                    )
                    rebuilt.extend([in_edge, out_edge, ground_edge])
                connections = rebuilt
                divider["channel_count"] = len(candidates)
                divider["functional_multiplicity"] = len(candidates)
                divider["aggregate_node"] = True
                divider["quantity_role"] = "channels"
                divider["graph_quantity"] = 1
                _append_repair(architecture, None, repair_record(
                    "REPAIR.REQUIRED_ANALOG_DIVIDER_TOPOLOGY",
                    "component", divider_id, "channel_count", None,
                    len(candidates), 0.98, True,
                ))

    # Add one shunt/filter branch per ADC net.  The filter does not replace the
    # signal edge; it is connected from the conditioned ADC net to local ground.
    if filters:
        filter_component = sorted(filters, key=lambda item: str(item.get("id") or ""))[0]
        filter_id = str(filter_component.get("id") or "adc_filter")
        if not any(filter_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)} for edge in connections):
            candidates = sensor_controller_edges()
            for channel_index, (edge, _sensor, controller, controller_was_source) in enumerate(candidates, 1):
                controller_interface_id = str(
                    edge.get("source_interface_id" if controller_was_source else "target_interface_id")
                    or edge.get("from_interface_id" if controller_was_source else "to_interface_id")
                    or ""
                )
                controller_interface = _component_interface(controller, controller_interface_id)
                if controller_interface is None:
                    continue
                filter_signal = _ensure_discrete_interface(
                    filter_component,
                    pin=f"CH{channel_index}_ADC",
                    name=f"ADC filter channel {channel_index}",
                    direction="passive",
                    interface_role=f"adc_filter_signal_{channel_index}",
                    interface_kind="analog",
                    signal_roles=["ANALOG"],
                )
                filter_ground = _ensure_discrete_interface(
                    filter_component,
                    pin=f"CH{channel_index}_GND",
                    name=f"ADC filter channel {channel_index} ground",
                    direction="passive",
                    interface_role=f"adc_filter_ground_{channel_index}",
                    interface_kind="ground",
                    signal_roles=["GROUND"],
                    current_role="return",
                )
                ground = _controller_ground_interface(controller)
                label = str(edge.get("label") or edge.get("net_id") or f"ADC_CH{channel_index}")
                signal_edge = _generic_control_edge(
                    edge_id=_unique_connection_id(f"{filter_id}_ch{channel_index}_signal", used_ids),
                    source_component=filter_component,
                    target_component=controller,
                    source_interface=filter_signal,
                    target_interface=controller_interface,
                    source_pin=f"CH{channel_index}_ADC",
                    target_pin=str(controller_interface.get("pin") or controller_interface.get("name") or "ADC"),
                    protocol="analog",
                    signal_role="ANALOG",
                    label=f"{label}_FILTER",
                    reason="Connected the required ADC filter capacitor to the represented ADC net.",
                )
                ground_edge = _make_power_edge(
                    architecture,
                    edge_id=_unique_connection_id(f"{filter_id}_ch{channel_index}_ground", used_ids),
                    source_component=controller,
                    target_component=filter_component,
                    ground=True,
                    source_interface_id=str(ground.get("id") or ""),
                    target_interface_id=str(filter_ground.get("id") or ""),
                    source_pin=str(ground.get("pin") or "GND"),
                    target_pin=f"CH{channel_index}_GND",
                    rule="REPAIR.REQUIRED_ADC_FILTER_GROUND",
                    reason="Returned the required ADC filter capacitor to the same local controller reference.",
                    confidence=0.99,
                )
                connections.extend([signal_edge, ground_edge])
            if candidates:
                filter_component["channel_count"] = len(candidates)
                filter_component["functional_multiplicity"] = len(candidates)
                filter_component["aggregate_node"] = True
                filter_component["quantity_role"] = "channels"
                filter_component["graph_quantity"] = 1
                filter_component["across_nets"] = [
                    str(edge.get("net_id") or edge.get("label") or "adc_signal")
                    for edge, _sensor, _controller, _reversed in candidates
                ] + ["logic_ground"]
                _append_repair(architecture, None, repair_record(
                    "REPAIR.REQUIRED_ADC_FILTER_TOPOLOGY",
                    "component", filter_id, "channel_count", None,
                    len(candidates), 0.98, True,
                ))

    architecture["connections"] = connections


def _unique_part_map(components: Sequence[Mapping[str, Any]]) -> Dict[str, str]:
    candidates: Dict[str, Set[str]] = {}
    for component in components:
        component_id = str(component.get("id") or "")
        for value in (component.get("part_id"), component.get("source_material_id")):
            if value not in (None, ""):
                candidates.setdefault(str(value), set()).add(component_id)
    return {part: next(iter(ids)) for part, ids in candidates.items() if len(ids) == 1}


def _interface_owner_map(components: Sequence[Mapping[str, Any]]) -> Dict[str, str]:
    owners: Dict[str, Set[str]] = {}
    for component in components:
        component_id = str(component.get("id") or "")
        for interface in component.get("typed_interfaces") or []:
            interface_id = str(interface.get("id") or "")
            if interface_id:
                owners.setdefault(interface_id, set()).add(component_id)
    return {interface: next(iter(ids)) for interface, ids in owners.items() if len(ids) == 1}


def repair_connection_component_endpoints(architecture: MutableMapping[str, Any]) -> None:
    components = architecture.get("components") or []
    component_ids = {str(component.get("id") or "") for component in components}
    part_map = _unique_part_map(components)
    interface_owners = _interface_owner_map(components)
    for connection in architecture.get("connections") or []:
        for source in (True, False):
            legacy_key = "from" if source else "to"
            canonical_key = "source_component_id" if source else "target_component_id"
            interface_key = "source_interface_id" if source else "target_interface_id"
            legacy_interface_key = "from_interface_id" if source else "to_interface_id"
            current = str(connection.get(canonical_key) or connection.get(legacy_key) or "")
            references = [
                connection.get("source_part_id" if source else "target_part_id"),
                connection.get("from_part_id" if source else "to_part_id"),
                connection.get("source_material_id" if source else "target_material_id"),
                connection.get("from_material_id" if source else "to_material_id"),
            ]
            interface_ref = str(connection.get(interface_key) or connection.get(legacy_interface_key) or "")
            repaired = ""
            reason = ""
            for reference in references:
                if str(reference or "") in part_map:
                    repaired = part_map[str(reference)]
                    reason = "REPAIR.PART_ID_ENDPOINT"
                    break
            if not repaired and interface_ref in interface_owners:
                repaired = interface_owners[interface_ref]
                reason = "REPAIR.INTERFACE_OWNER_ENDPOINT"
            if not repaired and interface_ref in part_map:
                # Legacy graphs sometimes put the exact material id in the
                # interface field; this was the CAN logger battery failure.
                repaired = part_map[interface_ref]
                reason = "REPAIR.PART_ID_INTERFACE_ENDPOINT"
            if not repaired and current not in component_ids and current in part_map:
                repaired = part_map[current]
                reason = "REPAIR.STALE_COMPONENT_ID"
            if repaired and repaired != current:
                connection[legacy_key] = repaired
                connection[canonical_key] = repaired
                record = repair_record(
                    reason,
                    "connection",
                    str(connection.get("id")),
                    canonical_key,
                    current,
                    repaired,
                    1.0,
                    True,
                )
                _append_repair(architecture, connection, record)
            else:
                connection[legacy_key] = current
                connection[canonical_key] = current


def _interfaces_for_component(component: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [entry for entry in component.get("typed_interfaces") or [] if isinstance(entry, Mapping)]


def repair_declared_signal_interface_kinds(architecture: MutableMapping[str, Any]) -> None:
    """Correct legacy interface entries whose terminal name proves signal semantics.

    Legacy architecture JSON exposes a flat ``interfaces`` list and one component-
    level voltage string. Normalization can therefore turn WDI/WDO, a MOSFET gate,
    Wi-Fi, CSI, or a dry-contact terminal into a power input merely because the
    surrounding component also consumes 3.3 V or 5 V. Exact terminal/protocol names
    are stronger evidence than that component-level voltage and can be repaired
    deterministically before connection endpoint matching.
    """
    protocol_patterns = (
        (r"\b(?:wi[ -]?fi|ieee 802[ ._-]?11)\b", "rf"),
        (r"\b(?:mipi[ -]?csi|csi(?:[ _-]?2)?|camera serial interface)\b", "csi"),
        (r"\b(?:uart|serial tx|serial rx)\b", "uart"),
        (r"\b(?:i2c|sda|scl)\b", "i2c"),
        (r"\b(?:spi|mosi|miso|sclk|sck|chip select)\b", "spi"),
        (r"\b(?:usb|d\+|d-|vbus data)\b", "usb"),
        (r"\b(?:canh|canl|can bus)\b", "can"),
        (r"\b(?:ethernet|rj45)\b", "ethernet"),
    )
    control_pattern = re.compile(
        r"\b(?:wdi|wdo|watchdog input|watchdog output|heartbeat|gpio|gate|enable|en|"
        r"pwm|dir|direction|trigger|trig|echo|xshut|interrupt|irq|reset|rst|estop|e stop|nc|no|com)\b",
        re.I,
    )
    real_power_pattern = re.compile(
        r"\b(?:vcc|vdd|vin|vbat|vbus|power|supply|rail|positive|3v3|5v|12v|24v|"
        r"gnd|ground|return|negative|vss|0v)\b",
        re.I,
    )
    output_pattern = re.compile(r"\b(?:wdo|tx|echo|output|out|heartbeat source)\b", re.I)
    input_pattern = re.compile(r"\b(?:wdi|rx|input|gate|enable|en|pwm|dir|trigger|trig|xshut|interrupt|irq|reset|rst)\b", re.I)

    for component in architecture.get("components") or []:
        if not isinstance(component, MutableMapping):
            continue
        component_id = str(component.get("id") or "")
        component_caps = set(component.get("capabilities") or [])
        dry_contact = "dry_contact" in component_caps
        translator_identity = bool(
            "level_shifter" in component_caps
            or re.search(
                r"\b(?:logic|voltage)\s+(?:level\s+)?(?:shifter|translator|converter)\b|"
                r"\blevel\s+shifter\b",
                token(" ".join(str(component.get(key) or "") for key in (
                    "id", "label", "name", "role", "description", "part_id",
                ))),
            )
        )
        for interface in component.get("typed_interfaces") or []:
            if not isinstance(interface, MutableMapping):
                continue
            identity_blob = token(" ".join(str(interface.get(key) or "") for key in (
                "id", "name", "pin", "signal_role",
            )))
            terminal_identity = token(" ".join(str(interface.get(key) or "") for key in (
                "name", "pin", "signal_role",
            )))
            normalized_identity = re.sub(r"[_/.,-]+", " ", terminal_identity)
            translator_channel = translator_identity and bool(
                re.search(r"\b(?:hv|lv)\s*\d+\b", normalized_identity)
                or re.search(r"\ba\s+b\s+x?\s*\d+\b", normalized_identity)
                or re.search(r"\b(?:channel|channels|signal channels?)\b", normalized_identity)
            )
            if translator_channel:
                original = {
                    "interface_kind": interface.get("interface_kind"),
                    "kind": interface.get("kind"),
                    "direction": interface.get("direction"),
                    "protocol": interface.get("protocol"),
                    "current_role": interface.get("current_role"),
                }
                interface.update({
                    "interface_kind": "data",
                    "kind": "data",
                    "family": "data",
                    "direction": "bidirectional",
                    "current_role": "none",
                    "signal_role": "",
                    "signal_roles": [],
                })
                record = repair_record(
                    "REPAIR.LEVEL_SHIFTER_CHANNEL_INTERFACE",
                    "interface",
                    str(interface.get("id") or component_id),
                    "interface_semantics",
                    original,
                    {
                        "interface_kind": "data",
                        "direction": "bidirectional",
                        "current_role": "none",
                    },
                    0.99,
                    True,
                )
                _append_repair(architecture, interface, record)
                continue
            blob = token(" ".join(filter(None, [identity_blob, str(interface.get("protocol") or "")])))
            # GND/VDD/etc. remain physical power terminals even when a protocol
            # token appears elsewhere in the component.
            if real_power_pattern.search(identity_blob):
                continue
            current_kind = token(interface.get("interface_kind") or interface.get("kind"))
            current_protocol = token(interface.get("protocol"))
            # Infer from terminal identity without allowing the already-stale
            # protocol field to vote for itself.  Exact names such as Camera
            # Serial Interface must repair UART -> CSI even when the interface
            # is already typed as data.
            identity_protocol = next((
                value for pattern, value in protocol_patterns
                if re.search(pattern, identity_blob, re.I)
            ), "")
            protocol_mismatch = bool(
                identity_protocol
                and current_protocol
                and identity_protocol != current_protocol
                and current_protocol in {"uart", "serial"}
            )
            # Preserve authoritative typed signal interfaces unless exact
            # terminal identity proves that the protocol tag itself is wrong.
            if (
                current_kind in {"data", "control", "signal", "rf", "analog", "mechanical", "optical"}
                and not protocol_mismatch
            ):
                continue
            protocol = identity_protocol or next((
                value for pattern, value in protocol_patterns
                if re.search(pattern, blob, re.I)
            ), "")
            contact_terminal = dry_contact and bool(re.search(r"\b(?:nc|no|com|common)\b", blob, re.I))
            control_terminal = bool(control_pattern.search(blob))
            if not protocol and not contact_terminal and not control_terminal:
                continue

            original = {
                "interface_kind": interface.get("interface_kind"),
                "kind": interface.get("kind"),
                "direction": interface.get("direction"),
                "protocol": interface.get("protocol"),
                "current_role": interface.get("current_role"),
            }
            if protocol:
                interface.update({
                    "interface_kind": "rf" if protocol == "rf" else "data",
                    "kind": "rf" if protocol == "rf" else "data",
                    "family": "rf" if protocol == "rf" else "data",
                    "protocol": protocol,
                    "direction": "bidirectional" if protocol in {"rf", "usb", "ethernet", "i2c", "spi"} else interface.get("direction") or "bidirectional",
                    "current_role": "none",
                })
            else:
                direction = "passive" if contact_terminal else "output" if output_pattern.search(blob) else "input" if input_pattern.search(blob) else "bidirectional"
                interface.update({
                    "interface_kind": "control" if control_terminal else "signal",
                    "kind": "control" if control_terminal else "signal",
                    "family": "signal",
                    "protocol": "",
                    "direction": direction,
                    "current_role": "none",
                })
            record = repair_record(
                "REPAIR.DECLARED_SIGNAL_INTERFACE_KIND",
                "interface",
                str(interface.get("id") or component_id),
                "interface_semantics",
                original,
                {
                    "interface_kind": interface.get("interface_kind"),
                    "direction": interface.get("direction"),
                    "protocol": interface.get("protocol"),
                },
                0.99,
                True,
            )
            _append_repair(architecture, interface, record)


def reclassify_mechanical_only_connections(architecture: MutableMapping[str, Any]) -> None:
    """Prevent electrical semantics from terminating on passive structures.

    A generated speaker box, enclosure, frame, or other mechanical-only node
    may retain a stale ``Actuator`` type and an equally stale power/data edge.
    Once capability normalization proves the endpoint is mechanical-only, the
    relationship can safely be represented as a mount instead of inventing an
    electrical load on the structure.
    """
    component_map = {
        str(component.get("id")): component
        for component in architecture.get("components") or []
    }
    interface_kinds = {
        str(interface.get("id")): str(interface.get("interface_kind") or interface.get("kind") or "")
        for component in component_map.values()
        for interface in component.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and interface.get("id")
    }
    for connection in architecture.get("connections") or []:
        source_id = str(connection.get("source_component_id") or connection.get("from") or "")
        target_id = str(connection.get("target_component_id") or connection.get("to") or "")
        endpoints = [component_map.get(source_id), component_map.get(target_id)]
        mechanical_only = any(
            component
            and (
                component.get("mechanical_only") is True
                or (
                    component.get("normalized_category") == "mechanical_structure"
                    and component.get("active") is not True
                )
            )
            for component in endpoints
        )
        if not mechanical_only or connection.get("classification") == "mechanical":
            continue

        edge_semantics = token(" ".join(str(connection.get(key) or "") for key in (
            "label", "interface", "description", "wire_kind", "classification",
            "from_pin", "to_pin",
        )))
        if (
            connection.get("classification") in {"data", "signal"}
            and re.search(r"\b(?:optical|visual|camera observes?|fiducial|april ?tag|visible light|line of sight)\b", edge_semantics)
        ):
            continue

        # Mount/attachment prose plus a passive structural endpoint is strong
        # evidence that stale BAT/VBAT/GND pin hints are representational noise.
        # Normalize the edge and clear those electrical endpoint bindings rather
        # than preserving a contradiction such as FC VBAT -> frame mount.
        explicit_mount_edge = bool(re.search(
            r"\b(?:mount|mounted|mounting|bracket|standoff|screw|frame|chassis|enclosure|attachment|retention|strap)\b",
            edge_semantics,
        ))
        explicit_mechanical_endpoint = any((
            bool(connection.get("source_interface_explicit"))
            and interface_kinds.get(str(connection.get("source_interface_id") or connection.get("from_interface_id") or "")) == "mechanical",
            bool(connection.get("target_interface_explicit"))
            and interface_kinds.get(str(connection.get("target_interface_id") or connection.get("to_interface_id") or "")) == "mechanical",
        ))
        if explicit_mechanical_endpoint and not explicit_mount_edge:
            continue

        original = {
            "classification": connection.get("classification"),
            "kind": connection.get("kind"),
            "wire_kind": connection.get("wire_kind"),
            "label": connection.get("label"),
        }
        connection.update({
            "classification": "mechanical",
            "connection_kind": "mechanical",
            "kind": "mechanical",
            "primary_kind": "mechanical",
            "connection_type": "mechanical",
            "wire_kind": "mechanical",
            "wire_class": "mechanical",
            "direction": "structural",
            "label": "Mechanical attachment",
            "interface": "Mechanical mount",
            "protocol": "",
            "signal_role": "mechanical_mount",
            "signal_roles": [],
            "current_role": "none",
            "voltage_domain": "",
            "logic_level": "",
            "net_id": "",
            "bus_id": "",
            "net_name": "",
            "source_interface_id": "",
            "target_interface_id": "",
            "from_interface_id": "",
            "to_interface_id": "",
            "source_interface_explicit": False,
            "target_interface_explicit": False,
            "from_pin": "mechanical mount",
            "to_pin": "mechanical mount",
            "source_pin": "mechanical mount",
            "target_pin": "mechanical mount",
        })
        record = repair_record(
            "REPAIR.MECHANICAL_ONLY_EDGE",
            "connection",
            str(connection.get("id")),
            "classification",
            original,
            "mechanical",
            1.0,
            True,
        )
        _append_repair(architecture, connection, record)


def _interface_score(interface: Mapping[str, Any], connection: Mapping[str, Any], source: bool) -> int:
    protocol = str(connection.get("protocol") or "")
    roles = set(connection.get("signal_roles") or [])
    pin = token(connection.get("source_pin" if source else "target_pin"))
    direction = token(interface.get("direction"))
    score = 0
    if protocol and interface.get("protocol") == protocol:
        score += 5
    interface_roles = set(interface.get("signal_roles") or [])
    if roles and roles & interface_roles:
        score += 6
    name = token(interface.get("name"))
    connection_hint = token(" ".join(str(connection.get(key) or "") for key in (
        "label", "interface", "description", "wire", "signal_role"
    )))
    if name and name in connection_hint:
        score += 5
    if pin and (pin in name or name in pin):
        score += 4
    if source and direction in {"output", "bidirectional", "passive"}:
        score += 1
    if not source and direction in {"input", "bidirectional", "passive"}:
        score += 1
    classification = connection.get("classification")
    if classification == "positive_power" and interface.get("interface_kind") in {"power_source", "power_input"}:
        score += 2
    if classification == "ground" and interface.get("interface_kind") == "ground":
        score += 2
    return score


def _interface_endpoint_compatible(
    interface: Mapping[str, Any],
    connection: Mapping[str, Any],
    source: bool,
) -> bool:
    classification = str(connection.get("classification") or connection.get("connection_kind") or "").strip().lower().replace(" ", "_")
    kind = str(interface.get("interface_kind") or interface.get("kind") or "").strip().lower().replace(" ", "_")
    direction = str(interface.get("direction") or "").strip().lower()
    if classification == "ground":
        return kind == "ground"
    if classification == "positive_power" and kind not in {"power_source", "power_input"}:
        return False
    if classification in {"control", "data", "signal"} and kind not in {"control", "data", "signal"}:
        return False
    if source and direction == "input" and classification not in {"ground", "mechanical"}:
        return False
    if not source and direction == "output" and classification not in {"ground", "mechanical"}:
        return False
    return True


def synthesize_explicit_mechanical_interfaces(architecture: MutableMapping[str, Any]) -> None:
    """Add mount interfaces when an explicit mechanical edge names one.

    A board does not need to list mounting holes in its electrical interface
    array for an explicit mounting relationship to be structurally traceable.
    """
    component_map = {
        str(component.get("id")): component
        for component in architecture.get("components") or []
    }
    for connection in architecture.get("connections") or []:
        if connection.get("classification") != "mechanical":
            continue
        for source in (True, False):
            component_id = str(connection.get("source_component_id" if source else "target_component_id") or "")
            component = component_map.get(component_id)
            if not component:
                continue
            interfaces = component.setdefault("typed_interfaces", [])
            field = "source_interface_id" if source else "target_interface_id"
            legacy_field = "from_interface_id" if source else "to_interface_id"
            existing = next(
                (interface for interface in interfaces if interface.get("interface_kind") == "mechanical"),
                None,
            )
            if existing:
                connection[field] = str(existing.get("id") or "")
                connection[legacy_field] = connection[field]
                continue
            used_ids = {str(interface.get("id") or "") for interface in interfaces}
            candidate = f"{component_id}_mechanical_mount"
            interface_id = candidate
            suffix = 2
            while interface_id in used_ids:
                interface_id = f"{candidate}_{suffix}"
                suffix += 1
            interface = {
                "id": interface_id,
                "component_id": component_id,
                "name": "Mechanical mount",
                "interface_kind": "mechanical",
                "kind": "mechanical",
                "protocol": "mechanical",
                "direction": "output" if source else "input",
                "required": True,
                "optional": False,
                "bus_id": str(connection.get("bus_id") or connection.get("net_id") or ""),
                "net_id": str(connection.get("net_id") or ""),
                "voltage_domain": "",
                "logic_level": "",
                "current_role": "none",
                "signal_role": "mechanical_mount",
                "signal_roles": [],
                "multiplicity": 1,
                "required_companion_interfaces": [],
                "confidence": 1.0,
                "source_of_truth": "deterministic_explicit_mechanical_edge",
                "verification_status": "verified",
            }
            interfaces.append(interface)
            if "Mechanical mount" not in component.setdefault("interfaces", []):
                component["interfaces"].append("Mechanical mount")
            connection[field] = interface_id
            connection[legacy_field] = interface_id
            record = repair_record(
                "REPAIR.EXPLICIT_MECHANICAL_INTERFACE", "connection",
                str(connection.get("id")), field, None, interface_id, 1.0, False,
            )
            _append_repair(architecture, connection, record)


def _explicit_positive_only_power_edge(connection: Mapping[str, Any]) -> bool:
    """Return True when endpoint pins explicitly describe only a positive rail.

    Normalization can infer both POSITIVE and GROUND roles from a component's
    combined power interface (for example ``BAT+ / BAT-``).  That must not turn
    an explicitly single-conductor edge such as ``JST-PH positive -> BAT+``
    into a synthetic positive/return pair.
    """
    pin_text = " ".join(
        str(connection.get(key) or "")
        for key in ("source_pin", "target_pin", "from_pin", "to_pin")
    )
    if not pin_text.strip():
        return False

    positive = bool(re.search(
        r"\bpositive\b|\b(?:vbat|vcc|vdd|vin|vbus)\b|"
        r"\b\d+(?:\.\d+)?v\b|"
        r"\b(?:bat|load|jst|xt\d*)[a-z0-9_-]*\s*\+",
        pin_text,
        flags=re.IGNORECASE,
    ))
    return_marker = bool(re.search(
        r"\b(?:gnd|ground|return|negative|0v|vss)\b|"
        r"\b(?:bat|load|vbat|xt\d*)[a-z0-9_]*\s*-",
        pin_text,
        flags=re.IGNORECASE,
    ))
    return positive and not return_marker



def _hbridge_single_conductor(connection: Mapping[str, Any]) -> bool:
    """Identify one conductor of a floating brushed-motor H-bridge output.

    A driver M1A/M1B (or AO1/AO2, OUT1/OUT2) terminal connected to a motor
    M+/M- terminal is not a hidden positive/ground pair. Its polarity reverses
    during operation, so splitting it into synthetic supply and return edges
    creates false voltage-domain blockers.
    """
    source_pin = str(connection.get("source_pin") or connection.get("from_pin") or "")
    target_pin = str(connection.get("target_pin") or connection.get("to_pin") or "")
    source_key = re.sub(r"[^a-z0-9+-]+", "", source_pin.lower())
    target_key = re.sub(r"[^a-z0-9+-]+", "", target_pin.lower())
    driver_terminal = bool(
        re.fullmatch(r"m[1-8][abc]", source_key)
        or re.fullmatch(r"(?:a|b)o[12]", source_key)
        or re.fullmatch(r"out(?:[1-8]|[ab])", source_key)
    )
    motor_terminal = bool(re.fullmatch(r"(?:m|motor|load)?[+-]|[ab]", target_key))
    text = " ".join(str(connection.get(key) or "") for key in (
        "label", "interface", "description", "reason", "wire",
    ))
    explicit_return = bool(
        re.search(
            r"\b(?:gnd|ground|return|negative|battery return|driver return|b-|vss|0v)\b",
            " ".join([source_pin, target_pin, text]),
            flags=re.IGNORECASE,
        )
        or source_key in {"bat-", "b-", "gnd", "ground", "vss", "0v"}
        or target_key in {"bat-", "b-", "gnd", "ground", "vss", "0v"}
    )
    semantic = bool(re.search(
        r"\b(?:h[ -]?bridge|driver channel|brushed motor|motor output pair)\b",
        text,
        flags=re.IGNORECASE,
    )) and not bool(re.search(
        r"\b(?:logic|gpio|pwm|dir|enable|uart|i2c|spi|ground return|positive supply|"
        r"battery return|driver return)\b",
        text,
        flags=re.IGNORECASE,
    ))
    return not explicit_return and ((driver_terminal and motor_terminal) or semantic)


def _hbridge_output_bundle(connection: Mapping[str, Any]) -> bool:
    """Identify a bundled floating motor-output path.

    Generated architectures frequently represent four H-bridge pairs in one
    edge (for example ``M1A/M1B..M4A/M4B``).  This is neither a positive rail
    nor a ground-return pair: every conductor reverses polarity.  Treat the
    bundle as a motor-power transfer so deterministic power-pair splitting
    cannot corrupt it into synthetic POSITIVE/GND edges.
    """
    pin_text = " ".join(str(connection.get(key) or "") for key in (
        "source_pin", "target_pin", "from_pin", "to_pin",
    ))
    semantic_text = " ".join(str(connection.get(key) or "") for key in (
        "label", "interface", "description", "reason", "wire",
    ))
    normalized_pins = re.sub(r"[_ -]+", "", pin_text.lower())
    paired_terminal = bool(
        re.search(r"m\d+[ab].*m\d+[ab]", normalized_pins)
        or re.search(r"outa.*outb|out1.*out2|ao1.*ao2|bo1.*bo2", normalized_pins)
        or re.search(r"m\+.*m-", normalized_pins)
    )
    motor_semantics = bool(re.search(
        r"\b(?:h[ -]?bridge|paired motor outputs?|motor conductors?|motor power pairs?|"
        r"dynamic brake|brake outputs?|traction motor outputs?|reversible motor outputs?)\b",
        semantic_text,
        flags=re.IGNORECASE,
    ))
    supply_semantics = bool(re.search(
        r"\b(?:positive supply|ground return|battery positive|supply rail|vcc|vdd|vin|vbat)\b",
        semantic_text,
        flags=re.IGNORECASE,
    ))
    return paired_terminal and (motor_semantics or not supply_semantics)


def repair_floating_motor_output_semantics(architecture: MutableMapping[str, Any]) -> None:
    """Keep H-bridge/driver output bundles out of source/ground reachability.

    Floating motor conductors reverse polarity and must never be modeled as a
    positive-supply plus return pair.  This pass preserves the electrical edge
    for traceability while assigning a dedicated transfer classification.
    """
    for connection in architecture.get("connections") or []:
        if not isinstance(connection, MutableMapping):
            continue
        if not (_hbridge_single_conductor(connection) or _hbridge_output_bundle(connection)):
            continue
        original = {
            "classification": connection.get("classification"),
            "connection_kind": connection.get("connection_kind"),
            "power_conductors": list(connection.get("power_conductors") or []),
            "signal_roles": list(connection.get("signal_roles") or []),
        }
        connection["classification"] = "power_transfer"
        connection["connection_kind"] = "motor_output"
        connection["kind"] = "resource"
        connection["wire_kind"] = "power"
        connection["power_conductors"] = []
        roles = set(connection.get("signal_roles") or [])
        roles.add("MOTOR_OUTPUT")
        connection["signal_roles"] = sorted(roles)
        connection["signal_role"] = "MOTOR_OUTPUT"
        repaired = {
            "classification": "power_transfer",
            "connection_kind": "motor_output",
            "power_conductors": [],
            "signal_roles": sorted(roles),
        }
        if original != repaired:
            _append_repair(architecture, connection, repair_record(
                "REPAIR.FLOATING_MOTOR_OUTPUT_SEMANTICS",
                "connection",
                str(connection.get("id") or "motor_output"),
                "electrical_semantics",
                original,
                repaired,
                1.0,
                True,
            ))


def _combined_power_return(connection: Mapping[str, Any]) -> bool:
    if _hbridge_single_conductor(connection) or _hbridge_output_bundle(connection):
        return False
    if connection.get("classification") in {"ground", "mechanical"} or connection.get("connection_kind") in {"ground", "mechanical"}:
        return False
    if token(connection.get("signal_role")) in {"positive supply", "return"}:
        return False
    if any(
        str(record.get("rule") or "") == "REPAIR.SPLIT_COMBINED_POWER_RETURN"
        for record in connection.get("repair_provenance") or []
        if isinstance(record, Mapping)
    ):
        return False
    if connection.get("wire_kind") != "power" and connection.get("classification") not in {"positive_power", "ground"}:
        return False
    if _explicit_positive_only_power_edge(connection):
        return False
    endpoint_text = token(" ".join(str(connection.get(key) or "") for key in (
        "label", "interface", "source_pin", "target_pin", "from_pin", "to_pin", "wire_role"
    )))
    ground_evidence = bool(re.search(r"\b(?:gnd|ground|return|negative|0v|vss)\b", endpoint_text))
    positive_terminal_evidence = bool(re.search(
        r"\+|(?:\b(?:vbat|vcc|vdd|vin|vbus|positive|bat|xt(?:30|60))\s*\+)",
        endpoint_text,
    ))
    paired_positive_ground = bool(re.search(
        r"(?:\b(?:vbat|vcc|vdd|vin|vbus|[0-9]+(?:\.[0-9]+)?v)\b|\+)"
        r"\s*(?:/|,|&|\band\b)\s*(?:gnd|ground|return|negative|0v|vss|-)\b",
        endpoint_text,
    ))
    # A voltage-domain return label such as 24V_RETURN is one conductor, not a
    # hidden positive/ground pair. Split only when both conductors are explicit.
    if ground_evidence and not positive_terminal_evidence and not paired_positive_ground:
        return False
    roles = set(connection.get("signal_roles") or [])
    if {"POSITIVE", "GROUND"}.issubset(roles):
        return True
    text = " ".join(str(connection.get(key) or "") for key in (
        "label", "interface", "wire", "description", "source_pin", "target_pin", "from_pin", "to_pin"
    )).upper()
    if re.search(r"\b(?:VCC|VDD|VIN|VBAT|VOUT|3V3|5V|12V|24V|POWER)\b", text) and "GND" in text:
        return True
    if re.search(r"(?:\+\s*/\s*-)|(?:[A-Z0-9]*(?:BAT|ESC|XT|VBAT|PWR)[A-Z0-9]*\+\s*/\s*[A-Z0-9]*(?:BAT|ESC|XT|VBAT|PWR)[A-Z0-9]*-)", text):
        return True
    return "POWER PAIR" in text or "POSITIVE AND GROUND" in text or "AND GROUND POWER" in text


def _ensure_power_interface(
    architecture: MutableMapping[str, Any],
    component: MutableMapping[str, Any],
    *,
    source: bool,
    ground: bool,
    connection: MutableMapping[str, Any],
) -> str:
    wanted_kind = "ground" if ground else "power_source" if source else "power_input"
    interfaces = component.setdefault("typed_interfaces", [])
    existing = next((
        interface for interface in interfaces
        if interface.get("interface_kind") == wanted_kind
    ), None)
    if existing:
        return str(existing.get("id"))
    component_id = str(component.get("id"))
    base = f"{component_id}_{'return' if ground else 'positive_out' if source else 'positive_in'}"
    used = {str(interface.get("id") or "") for interface in interfaces}
    interface_id = base
    suffix = 2
    while interface_id in used:
        interface_id = f"{base}_{suffix}"
        suffix += 1
    interface = {
        "id": interface_id,
        "component_id": component_id,
        "name": "Ground/return" if ground else "Positive power output" if source else "Positive power input",
        "interface_kind": wanted_kind,
        "kind": "ground" if ground else "resource",
        "protocol": "",
        "direction": "passive" if ground else "output" if source else "input",
        "required": True,
        "optional": False,
        "bus_id": "",
        "net_id": "gnd" if ground else str(connection.get("net_id") or ""),
        "voltage_domain": 0.0 if ground else component.get("voltage") or "",
        "logic_level": "",
        "current_role": "return" if ground else "positive_output" if source else "positive_input",
        "signal_role": "GROUND" if ground else "POSITIVE",
        "signal_roles": ["GROUND" if ground else "POSITIVE"],
        "multiplicity": 1,
        "required_companion_interfaces": [],
        "confidence": 1.0,
        "source_of_truth": "deterministic_combined_power_pair",
        "verification_status": "verified",
    }
    interfaces.append(interface)
    record = repair_record(
        "REPAIR.COMBINED_POWER_INTERFACE", "component", component_id,
        "typed_interfaces", None, interface_id, 1.0, True,
    )
    _append_repair(architecture, connection, record)
    return interface_id


def split_combined_power_return_connections(architecture: MutableMapping[str, Any]) -> None:
    """Split explicit V+/return pairs into two traceable net edges."""
    components = {
        str(component.get("id")): component
        for component in architecture.get("components") or []
    }
    used_ids = {str(connection.get("id") or "") for connection in architecture.get("connections") or []}
    output: List[MutableMapping[str, Any]] = []
    for connection in architecture.get("connections") or []:
        if not _combined_power_return(connection):
            output.append(connection)
            continue
        source_id = str(connection.get("source_component_id") or connection.get("from") or "")
        target_id = str(connection.get("target_component_id") or connection.get("to") or "")
        if source_id not in components or target_id not in components:
            output.append(connection)
            continue
        base_id = str(connection.get("id") or f"{source_id}_to_{target_id}_power")
        split_edges: List[MutableMapping[str, Any]] = []
        for ground, suffix in ((False, "positive"), (True, "return")):
            edge = copy.deepcopy(connection)
            candidate = f"{base_id}_{suffix}"
            edge_id = candidate
            index = 2
            while edge_id in used_ids:
                edge_id = f"{candidate}_{index}"
                index += 1
            used_ids.add(edge_id)
            source_interface = _ensure_power_interface(
                architecture, components[source_id], source=True, ground=ground, connection=edge,
            )
            target_interface = _ensure_power_interface(
                architecture, components[target_id], source=False, ground=ground, connection=edge,
            )
            edge.update({
                "id": edge_id,
                "from_interface_id": source_interface,
                "to_interface_id": target_interface,
                "source_interface_id": source_interface,
                "target_interface_id": target_interface,
                "display_label": connection.get("display_label") or connection.get("label") or "",
                "label": "GROUND_RETURN" if ground else "POSITIVE_SUPPLY",
                "interface": "ground return conductor" if ground else "positive supply conductor",
                "wire": "return conductor" if ground else "positive conductor",
                "from_pin": "GND" if ground else "POSITIVE",
                "to_pin": "GND" if ground else "POSITIVE",
                "source_pin": "GND" if ground else "POSITIVE",
                "target_pin": "GND" if ground else "POSITIVE",
                "net_id": "gnd" if ground else str(connection.get("net_id") or f"rail_{slug(source_id)}"),
                "bus_id": "",
                "connection_kind": "ground" if ground else "positive_power",
                "classification": "ground" if ground else "positive_power",
                "kind": "resource",
                "protocol": "",
                "wire_class": "ground" if ground else "positive_power",
                "wire_kind": "power",
                "signal_role": "return" if ground else "positive_supply",
                "signal_roles": ["GROUND" if ground else "POSITIVE"],
                "power_conductors": ["return" if ground else "positive"],
            })
            split_edges.append(edge)
        record = repair_record(
            "REPAIR.SPLIT_COMBINED_POWER_RETURN", "connection", base_id,
            "connections", base_id, [edge["id"] for edge in split_edges], 1.0, True,
        )
        for edge in split_edges:
            _append_repair(architecture, edge, record)
        output.extend(split_edges)
    architecture["connections"] = output



def _interface_matching_tokens(component: Mapping[str, Any], wanted: Set[str]) -> List[Mapping[str, Any]]:
    matches: List[Mapping[str, Any]] = []
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping):
            continue
        blob = token(" ".join(str(value or "") for value in (
            interface.get("id"), interface.get("name"), interface.get("pin"),
            interface.get("signal_role"), interface.get("signal_roles"),
            interface.get("interface_kind"),
        )))
        words = set(re.findall(r"\b[a-z0-9+.-]+\b", blob))
        if words & wanted or any(value in blob for value in wanted):
            matches.append(interface)
    return matches



def repair_passive_contact_switched_terminal_roles(architecture: MutableMapping[str, Any]) -> None:
    """Bind explicit NC/NO semantics to existing dry-contact signal edges.

    Catalog switch identities often state ``2NC`` or ``1NO+1NC`` while model
    output emits generic terminal names such as ``CH1``/``CH2`` or leaves the
    contact-side endpoint untyped.  The passive-contact validator correctly
    refuses to count those edges as a closure path, but a model redesign is not
    required when the contact form and the existing incident edges are already
    unambiguous.  This pass annotates only the existing relationship and keeps
    exact supplier terminal numbering as a verification obligation.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]

    def declared_form(component: Mapping[str, Any]) -> Tuple[str, int]:
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
            "pins", "interfaces", "exact_part", "part_number",
        )))
        # Prefer an explicit count/form such as 2NC, dual NC, 1NO+1NC.
        nc_match = re.search(r"\b([1-9])\s*(?:x\s*)?nc\b|\b(?:dual|double)\s+nc\b", identity)
        no_match = re.search(r"\b([1-9])\s*(?:x\s*)?no\b|\b(?:dual|double)\s+no\b", identity)
        if nc_match and not no_match:
            return "NC", int(nc_match.group(1) or 2)
        if no_match and not nc_match:
            return "NO", int(no_match.group(1) or 2)
        # Exact terminal declarations are also authoritative.
        explicit_nc = len(re.findall(r"(?:^|\b)(?:ch\d+[_ -]?)?nc(?:\b|$)", identity))
        explicit_no = len(re.findall(r"(?:^|\b)(?:ch\d+[_ -]?)?no(?:\b|$)", identity))
        if explicit_nc and not explicit_no:
            return "NC", max(1, explicit_nc)
        if explicit_no and not explicit_nc:
            return "NO", max(1, explicit_no)
        return "", 0

    for component_id, component in components.items():
        caps = set(component.get("capabilities") or infer_capabilities(component))
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
        )))
        if not (
            ("dry_contact" in caps and "passive" in caps)
            or re.search(r"\b(?:emergency[ -]?stop|e[ -]?stop|estop|push ?button|limit switch|bumper switch|dry contact)\b", identity)
        ):
            continue
        form, declared_channels = declared_form(component)
        if not form:
            continue

        incident: List[MutableMapping[str, Any]] = []
        for edge in connections:
            source_id = _connection_endpoint_id(edge, source=True)
            target_id = _connection_endpoint_id(edge, source=False)
            if component_id not in {source_id, target_id}:
                continue
            # Existing common/return edges are not switched contact channels.
            edge_blob = token(" ".join(str(edge.get(key) or "") for key in (
                "label", "interface", "description", "reason", "source_pin", "target_pin",
                "from_pin", "to_pin", "classification", "connection_kind", "signal_role",
                "signal_roles",
            )))
            contact_pin = str(
                edge.get("source_pin") or edge.get("from_pin") or ""
                if source_id == component_id
                else edge.get("target_pin") or edge.get("to_pin") or ""
            )
            contact_pin_norm = re.sub(r"[^A-Z0-9]+", "", contact_pin.upper())
            if (
                contact_pin_norm in {"COM", "COMMON", "C"}
                or contact_pin_norm.endswith("COM")
                or _edge_has_power_conductor(edge, "return")
                or re.search(r"\b(?:common reference|contact return|logic ground|gnd_logic)\b", edge_blob)
            ):
                continue
            # Do not reinterpret a series high-current contact as a logic sense
            # path. It already carries explicit positive/coil semantics.
            if _edge_has_power_conductor(edge, "positive") and re.search(
                r"\b(?:coil feed|contactor coil|line|load|mains|motor power)\b", edge_blob
            ):
                continue
            incident.append(edge)

        if not incident:
            continue
        # Only annotate as many channels as the catalog identity declares.
        for index, edge in enumerate(incident[: max(1, declared_channels)], start=1):
            source_side = _connection_endpoint_id(edge, source=True) == component_id
            interface_field = "source_interface_id" if source_side else "target_interface_id"
            legacy_interface_field = "from_interface_id" if source_side else "to_interface_id"
            pin_field = "source_pin" if source_side else "target_pin"
            legacy_pin_field = "from_pin" if source_side else "to_pin"
            existing_pin = str(edge.get(pin_field) or edge.get(legacy_pin_field) or "")
            existing_role = re.sub(r"[^A-Z0-9]+", "", existing_pin.upper())
            if existing_role in {form, f"CH{index}{form}"} or existing_role.endswith(form):
                continue
            pin = f"CH{index}_{form}"
            interface = _ensure_discrete_interface(
                component,
                pin=pin,
                name=f"Channel {index} normally {'closed' if form == 'NC' else 'open'} contact",
                direction="passive",
                interface_role="normally_closed" if form == "NC" else "normally_open",
                interface_kind="control",
                signal_roles=[form],
                current_role="none",
            )
            interface_id = str(interface.get("id") or "")
            edge[interface_field] = interface_id
            edge[legacy_interface_field] = interface_id
            edge[pin_field] = pin
            edge[legacy_pin_field] = pin
            edge["classification"] = "control"
            edge["connection_kind"] = "control"
            edge["kind"] = "control"
            edge["primary_kind"] = "control"
            edge["wire_kind"] = "data"
            edge["wire_class"] = "control"
            edge["protocol"] = ""
            edge["signal_role"] = form
            edge["signal_roles"] = [form]
            edge["compatibility_status"] = "unverified"
            assumptions = edge.setdefault("assumptions", [])
            assumption = (
                f"Mapped this existing channel to the component's explicit {form} contact form. "
                "Verify supplier terminal numbering, channel independence, bias/polarity, and required safety category before release."
            )
            if assumption not in assumptions:
                assumptions.append(assumption)
            _append_repair(architecture, edge, repair_record(
                "REPAIR.PASSIVE_CONTACT_SWITCHED_TERMINAL_ROLE",
                "connection",
                str(edge.get("id") or f"{component_id}_contact_{index}"),
                "contact_terminal_role",
                existing_pin or None,
                pin,
                0.97,
                True,
            ))


def repair_passive_contact_references(architecture: MutableMapping[str, Any]) -> None:
    """Materialize an explicitly described dry-contact return conductor.

    A normally-open/closed microswitch wired to a controller input with an
    internal pull-up is not a powered sensor: the switch terminal goes to the
    GPIO and COM goes to the controller ground reference. Models often put the
    COM-to-ground instruction in connection assumptions instead of emitting a
    second edge. This repair converts that exact evidence into a real bounded
    connection; it never invents a supply for an active sensor.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    used_connection_ids = {str(connection.get("id") or "") for connection in connections}
    connected_interface_ids = {
        str(value)
        for connection in connections
        for value in (
            connection.get("source_interface_id"), connection.get("target_interface_id"),
            connection.get("from_interface_id"), connection.get("to_interface_id"),
        )
        if value not in (None, "")
    }
    additions: List[MutableMapping[str, Any]] = []

    for component_id, component in components.items():
        caps = set(component.get("capabilities") or infer_capabilities(component))
        if "dry_contact" not in caps or "passive" not in caps:
            continue
        common_interfaces = _interface_matching_tokens(component, {"com", "common"})
        signal_interfaces = _interface_matching_tokens(component, {"nc", "no", "normally closed", "normally open"})
        if len(common_interfaces) != 1 or not signal_interfaces:
            continue
        common = common_interfaces[0]
        common_id = str(common.get("id") or "")
        if not common_id or common_id in connected_interface_ids:
            continue

        incident = [
            edge for edge in connections
            if str(edge.get("source_component_id") or edge.get("from") or "") == component_id
            or str(edge.get("target_component_id") or edge.get("to") or "") == component_id
        ]
        signal_edges: List[Tuple[MutableMapping[str, Any], str]] = []
        for edge in incident:
            source_id = str(edge.get("source_component_id") or edge.get("from") or "")
            target_id = str(edge.get("target_component_id") or edge.get("to") or "")
            peer_id = target_id if source_id == component_id else source_id
            if peer_id not in components:
                continue
            edge_blob = token(" ".join(str(value or "") for value in (
                edge.get("classification"), edge.get("connection_kind"), edge.get("kind"),
                edge.get("wire_kind"), edge.get("interface"), edge.get("label"),
                edge.get("description"), edge.get("reason"), edge.get("assumptions"),
                edge.get("from_pin"), edge.get("to_pin"),
            )))
            if re.search(r"\b(?:signal|data|gpio|input|contact|bumper|start)\b", edge_blob):
                signal_edges.append((edge, peer_id))
        peer_ids = list(dict.fromkeys(peer_id for _, peer_id in signal_edges))
        if len(peer_ids) != 1:
            continue
        peer_id = peer_ids[0]
        peer = components[peer_id]
        ground_interfaces = [
            interface for interface in peer.get("typed_interfaces") or []
            if isinstance(interface, Mapping)
            and token(interface.get("interface_kind")) == "ground"
        ]
        if not ground_interfaces:
            continue

        # Normalization may expose both a legacy ``Ground`` interface and an
        # explicit pin-derived ``GND`` interface for the same controller. A
        # passive contact only needs one real reference, so select the most
        # concrete ground endpoint deterministically instead of refusing the
        # bounded repair merely because equivalent aliases exist.
        def ground_rank(interface: Mapping[str, Any]) -> Tuple[int, str]:
            name = token(interface.get("name") or interface.get("pin") or interface.get("id"))
            interface_id = token(interface.get("id"))
            rank = 0
            if name == "gnd":
                rank += 100
            elif name == "ground":
                rank += 90
            elif re.search(r"\bgnd\b", name):
                rank += 80
            elif re.search(r"\bground\b", name):
                rank += 70
            if interface.get("pin") not in (None, ""):
                rank += 20
            if interface.get("net_id") not in (None, ""):
                rank += 10
            if "pin" in interface_id:
                rank += 5
            return (-rank, str(interface.get("id") or ""))

        ground = sorted(ground_interfaces, key=ground_rank)[0]
        ground_id = str(ground.get("id") or "")
        if not ground_id:
            continue

        evidence_blob = token(" ".join(
            [str(component.get(key) or "") for key in ("label", "role", "description", "voltage", "assumptions", "constraints")]
            + [
                str(edge.get(key) or "")
                for edge, _ in signal_edges
                for key in ("description", "reason", "assumptions", "interface", "label")
            ]
        ))
        explicit_return = bool(re.search(
            r"(?:connect|wire).{0,48}\b(?:com|common)\b.{0,32}\b(?:gnd|ground|return)\b|"
            r"\b(?:com|common)\b.{0,32}\b(?:to|->)\b.{0,20}\b(?:gnd|ground|return)\b|"
            r"\b(?:switch contact|contact)\b.{0,30}\bgrounds?\b.{0,24}\binput\b",
            evidence_blob,
        ))
        pullup_context = bool(re.search(r"\b(?:internal )?pull[ -]?up\b", evidence_blob))
        peer_identity = token(" ".join(str(peer.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
        )))
        controller_peer = bool(
            token(peer.get("type") or peer.get("category")) in {"controller", "computer"}
            or re.search(r"\b(?:controller|microcontroller|mcu|stm32|esp32|arduino|processor|computer|jetson)\b", peer_identity)
        )
        peer_caps = _effective_capabilities(peer)
        peer_is_driver = bool(
            "driver" in peer_caps
            or token(peer.get("type") or peer.get("category")) == "driver"
            or re.search(r"\b(?:motor driver|h[- ]?bridge|traction driver|esc|drive controller)\b", peer_identity)
        )
        safety_input_edge = any(
            re.search(
                r"\b(?:enable|inhibit|disable|safe|safety|e[- ]?stop|estop|brake|shutdown|interlock|run permission)\b",
                token(" ".join(str(edge.get(key) or "") for key in (
                    "label", "interface", "description", "reason", "from_pin", "to_pin",
                    "source_pin", "target_pin", "signal_role", "signal_roles",
                ))),
            )
            for edge, _ in signal_edges
        )
        # A dry contact wired directly to a motor-driver ENABLE/INHIBIT input
        # is the same bounded discrete-input topology as a GPIO contact: the
        # switched terminal lands on the safety input and COM references that
        # input domain.  Treat it as provisional until polarity, biasing,
        # diagnostic coverage, and any required rated safety relay are proven.
        unambiguous_discrete_reference = bool(
            (controller_peer or (peer_is_driver and safety_input_edge))
            and len(signal_edges) >= 1
            and len(peer_ids) == 1
            and len(ground_interfaces) >= 1
        )
        if not explicit_return and not pullup_context and not unambiguous_discrete_reference:
            continue

        base_id = f"{slug(component_id)}_com_to_{slug(peer_id)}_ground"
        connection_id = base_id
        suffix = 2
        while connection_id in used_connection_ids:
            connection_id = f"{base_id}_{suffix}"
            suffix += 1
        used_connection_ids.add(connection_id)
        net_id = str(ground.get("net_id") or "") or "gnd_logic"
        edge: MutableMapping[str, Any] = {
            "id": connection_id,
            "from": component_id,
            "to": peer_id,
            "source_component_id": component_id,
            "target_component_id": peer_id,
            "from_interface_id": common_id,
            "to_interface_id": ground_id,
            "source_interface_id": common_id,
            "target_interface_id": ground_id,
            "from_pin": str(common.get("name") or "COM"),
            "to_pin": str(ground.get("name") or "GND"),
            "source_pin": str(common.get("name") or "COM"),
            "target_pin": str(ground.get("name") or "GND"),
            "label": "GND_LOGIC",
            "display_label": "Dry-contact return",
            "interface": "Dry-contact ground return",
            "wire": "logic ground return conductor",
            "net_id": net_id,
            "bus_id": "",
            "classification": "ground",
            "connection_kind": "ground",
            "kind": "resource",
            "primary_kind": "resource",
            "wire_kind": "power",
            "wire_class": "ground",
            "protocol": "",
            "signal_role": "GROUND",
            "signal_roles": ["GROUND"],
            "direction": "passive",
            "compatibility_status": "compatible",
            "confidence": 1.0 if explicit_return else 0.92 if pullup_context else 0.84,
            "reason": (
                "The passive contact COM terminal is explicitly referenced to the controller ground while the GPIO uses a pull-up."
                if explicit_return or pullup_context
                else "The contact has one unambiguous discrete safety-input peer and one reference domain; Maverick completes the canonical dry-contact closure with a provisional bias/polarity contract."
            ),
            "assumptions": [] if explicit_return or pullup_context else [
                "Verify the controller input bias, fail-safe polarity, contact rating, and whether the final safety function requires a dedicated rated safety relay or dual-channel loop."
            ],
            "repair_provenance": [],
        }
        additions.append(edge)
        connected_interface_ids.update({common_id, ground_id})
        record = repair_record(
            "REPAIR.PASSIVE_CONTACT_RETURN",
            "component",
            component_id,
            "connections",
            None,
            connection_id,
            1.0 if explicit_return else 0.92 if pullup_context else 0.84,
            True,
        )
        _append_repair(architecture, edge, record)

    if additions:
        architecture["connections"] = connections + additions


def _semantic_interface_for_connection(
    component: MutableMapping[str, Any],
    connection: Mapping[str, Any],
    *,
    source: bool,
) -> MutableMapping[str, Any]:
    """Create one provisional interface owned by the declared endpoint.

    This repair does not invent a new relationship.  It only turns the pin and
    connection semantics already present on an edge into the typed endpoint the
    canonical graph requires.  Exact supplier pin identity remains visibly
    unverified.
    """
    component_id = str(component.get("id") or "component")
    pin = token(
        connection.get("source_pin" if source else "target_pin")
        or connection.get("from_pin" if source else "to_pin")
        or connection.get("signal_role")
        or connection.get("label")
        or ("OUTPUT" if source else "INPUT")
    )
    classification = token(
        connection.get("classification")
        or connection.get("connection_kind")
        or connection.get("kind")
        or connection.get("wire_kind")
    )
    protocol = token(connection.get("protocol"))
    signal_role = token(connection.get("signal_role"))
    semantic_blob = token(" ".join(str(value or "") for value in (
        pin, classification, signal_role, connection.get("label"),
        connection.get("interface"), connection.get("net_id"),
    )))

    if "mechanical" in classification:
        interface_kind = "mechanical"
        direction = "output" if source else "input"
        current_role = ""
    elif re.search(r"\b(?:gnd|ground|return|0v|vss|neutral|ac n|ac_n)\b", semantic_blob):
        interface_kind = "ground"
        direction = "passive"
        current_role = "return"
    elif re.search(r"\b(?:positive power|positive_power|supply|rail|vbat|vbus|vin|vcc|vdd|ac line|ac_line|live)\b", semantic_blob):
        interface_kind = "power_source" if source else "power_input"
        direction = "output" if source else "input"
        current_role = "positive_output" if source else "positive_input"
    elif protocol or classification in {"data", "signal", "control", "communication"}:
        interface_kind = "control" if classification == "control" or protocol == "dry contact" else "data"
        direction = "output" if source else "input"
        if protocol in {"i2c", "can", "rs485", "usb", "ethernet", "pcie", "sdio"}:
            direction = "bidirectional"
        current_role = ""
    else:
        interface_kind = "resource"
        direction = "output" if source else "input"
        current_role = ""

    interfaces = component.setdefault("typed_interfaces", [])
    existing_ids = {str(item.get("id") or "") for item in interfaces if isinstance(item, Mapping)}
    base = f"{slug(component_id)}_{slug(pin or signal_role or interface_kind)}"
    interface_id = base
    suffix = 2
    while interface_id in existing_ids:
        interface_id = f"{base}_{suffix}"
        suffix += 1
    interface: MutableMapping[str, Any] = {
        "id": interface_id,
        "component_id": component_id,
        "owner_component_id": component_id,
        "name": pin or signal_role or ("Output" if source else "Input"),
        "pin": pin or signal_role or ("OUTPUT" if source else "INPUT"),
        "kind": interface_kind,
        "interface_kind": interface_kind,
        "direction": direction,
        "current_role": current_role or None,
        "signal_role": signal_role or None,
        "protocol": protocol or None,
        "required": True,
        "confidence": 0.78,
        "inferred_terminal": True,
        "source_of_truth": "canonical_connection_endpoint_binding",
        "verification_status": "requires_confirmation",
        "terminal_semantics": (
            "Logical endpoint compiled from the connection's declared component and pin semantics; "
            "verify exact supplier terminal identity before schematic release."
        ),
    }
    interfaces.append(interface)
    pins = component.setdefault("pins", [])
    if isinstance(pins, list) and interface["pin"] not in pins:
        pins.append(interface["pin"])
    names = component.setdefault("interfaces", [])
    if isinstance(names, list) and interface["name"] not in names:
        names.append(interface["name"])
    return interface


def repair_connection_interface_endpoints(architecture: MutableMapping[str, Any]) -> None:
    component_map = {str(component.get("id")): component for component in architecture.get("components") or []}
    for connection in architecture.get("connections") or []:
        for source in (True, False):
            component_id = str(connection.get("source_component_id" if source else "target_component_id") or "")
            component = component_map.get(component_id)
            if not component:
                continue
            canonical_key = "source_interface_id" if source else "target_interface_id"
            legacy_key = "from_interface_id" if source else "to_interface_id"
            current = str(connection.get(canonical_key) or connection.get(legacy_key) or "")
            interfaces = _interfaces_for_component(component)
            valid_ids = {str(interface.get("id")) for interface in interfaces}
            if current in valid_ids:
                # A valid, explicitly owned endpoint is evidence. Do not repair
                # away semantic contradictions; validation must report them.
                connection[canonical_key] = current
                connection[legacy_key] = current
                continue
            # Endpoint ownership alone is insufficient: the candidate must also
            # satisfy the edge's typed electrical semantics.  This prevents a
            # component's only existing AC-line interface from being reused for
            # its neutral conductor, or a data port from being rebound to a
            # power edge merely because it is the sole declared interface.
            compatible_interfaces = [
                interface for interface in interfaces
                if _interface_endpoint_compatible(interface, connection, source)
            ]
            scored = sorted(
                ((_interface_score(interface, connection, source), interface) for interface in compatible_interfaces),
                key=lambda pair: pair[0],
                reverse=True,
            )
            winner = ""
            if len(compatible_interfaces) == 1:
                winner = str(compatible_interfaces[0].get("id"))
            elif scored and scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                winner = str(scored[0][1].get("id"))
            if not winner:
                synthesized = _semantic_interface_for_connection(component, connection, source=source)
                winner = str(synthesized.get("id") or "")
                interfaces = _interfaces_for_component(component)
            if not winner:
                continue
            connection[canonical_key] = winner
            connection[legacy_key] = winner
            record = repair_record(
                "REPAIR.UNIQUE_INTERFACE_ENDPOINT",
                "connection",
                str(connection.get("id")),
                canonical_key,
                current or None,
                winner,
                0.95 if len(interfaces) == 1 else 0.85,
                bool(not current),
            )
            _append_repair(architecture, connection, record)


def split_explicit_across_net_passives(architecture: MutableMapping[str, Any]) -> None:
    component_map = {str(component.get("id")): component for component in architecture.get("components") or []}
    output: List[Dict[str, Any]] = []
    used_ids = {str(connection.get("id")) for connection in architecture.get("connections") or []}
    for connection in architecture.get("connections") or []:
        across = connection.get("across_nets") or connection.get("endpoint_nets")
        if isinstance(across, Mapping):
            across = [across.get("from") or across.get("a"), across.get("to") or across.get("b")]
        if not isinstance(across, (list, tuple)) or len([value for value in across if value]) != 2:
            output.append(connection)
            continue
        passive_id = str(connection.get("passive_component_id") or "")
        if not passive_id:
            for endpoint in (connection.get("source_component_id"), connection.get("target_component_id")):
                caps = set(component_map.get(str(endpoint), {}).get("capabilities") or [])
                if "passive" in caps:
                    passive_id = str(endpoint)
                    break
        if not passive_id:
            output.append(connection)
            continue
        terminals = list(component_map.get(passive_id, {}).get("typed_interfaces") or [])
        base_id = str(connection.get("id") or f"{passive_id}_across")
        replacements = []
        for index, net in enumerate(across[:2]):
            edge = copy.deepcopy(connection)
            candidate = f"{base_id}_terminal_{index + 1}"
            edge_id = candidate
            suffix = 2
            while edge_id in used_ids:
                edge_id = f"{candidate}_{suffix}"
                suffix += 1
            used_ids.add(edge_id)
            edge.update({
                "id": edge_id,
                "from": passive_id,
                "to": "",
                "source_component_id": passive_id,
                "target_component_id": "",
                "target_net_id": str(net),
                "net_id": str(net),
                "bus_id": connection.get("bus_id") or str(net),
                "source_interface_id": str(terminals[index].get("id")) if index < len(terminals) else "",
                "from_interface_id": str(terminals[index].get("id")) if index < len(terminals) else "",
                "across_net_terminal": index + 1,
                "across_nets": list(across[:2]),
            })
            replacements.append(edge)
        output.extend(replacements)
        record = repair_record(
            "REPAIR.SPLIT_ACROSS_NET_PASSIVE",
            "connection",
            base_id,
            "connections",
            {"id": base_id, "across_nets": list(across[:2])},
            [edge["id"] for edge in replacements],
            1.0,
            True,
        )
        _append_repair(architecture, None, record)
    architecture["connections"] = output


def remove_support_from_live_graph(architecture: MutableMapping[str, Any]) -> None:
    support_ids = {
        str(component.get("id"))
        for component in architecture.get("components") or []
        if component.get("support_only") is True
        or component.get("tool") is True
        or set(component.get("capabilities") or []) & {"bench_tool", "assembly_support"}
    }
    if not support_ids:
        return
    live_connections = []
    support_connections = list(architecture.get("support_connections") or [])
    for connection in architecture.get("connections") or []:
        endpoints = {
            str(connection.get("source_component_id") or connection.get("from") or ""),
            str(connection.get("target_component_id") or connection.get("to") or ""),
        }
        if endpoints & support_ids:
            support_connections.append(connection)
            record = repair_record(
                "REPAIR.REMOVE_SUPPORT_EDGE",
                "connection",
                str(connection.get("id")),
                "live_graph",
                True,
                False,
                1.0,
                False,
            )
            _append_repair(architecture, connection, record)
        else:
            live_connections.append(connection)
    architecture["connections"] = live_connections
    architecture["support_connections"] = support_connections


def deduplicate_connections(architecture: MutableMapping[str, Any]) -> None:
    output: List[MutableMapping[str, Any]] = []
    by_key: Dict[Tuple[Any, ...], MutableMapping[str, Any]] = {}
    for connection in architecture.get("connections") or []:
        key = (
            connection.get("source_component_id"),
            connection.get("source_interface_id"),
            connection.get("source_pin"),
            connection.get("target_component_id"),
            connection.get("target_interface_id"),
            connection.get("target_pin"),
            connection.get("target_net_id"),
            connection.get("net_id"),
            connection.get("classification"),
            connection.get("protocol"),
            tuple(sorted(connection.get("signal_roles") or [])),
        )
        if key not in by_key:
            by_key[key] = connection
            output.append(connection)
            continue
        kept = by_key[key]
        for field in ("assumptions", "repair_provenance", "member_wires"):
            merged = list(kept.get(field) or [])
            for value in connection.get(field) or []:
                if value not in merged:
                    merged.append(value)
            if merged:
                kept[field] = merged
        record = repair_record(
            "REPAIR.DEDUPLICATE_EDGE",
            "connection",
            str(connection.get("id")),
            "connections",
            connection.get("id"),
            kept.get("id"),
            1.0,
            False,
        )
        _append_repair(architecture, kept, record)
    architecture["connections"] = output


def repair_explicit_bus_membership(architecture: MutableMapping[str, Any]) -> None:
    """Connect a declared interface to its one explicit bus when unambiguous.

    Partial protocol edges are never completed here, so a missing SPI SCK does
    not disappear merely because another SPI signal is present.
    """
    connections = architecture.get("connections") or []
    component_map = {str(component.get("id")): component for component in architecture.get("components") or []}
    used_ids = {str(connection.get("id")) for connection in connections}
    bus_edges: Dict[str, List[Mapping[str, Any]]] = {}
    for connection in connections:
        bus_id = str(connection.get("bus_id") or "")
        if bus_id:
            bus_edges.setdefault(bus_id, []).append(connection)
    additions = []
    for component in architecture.get("components") or []:
        component_id = str(component.get("id"))
        if not component.get("live", True) or component.get("optional"):
            continue
        for interface in component.get("typed_interfaces") or []:
            bus_id = str(interface.get("bus_id") or "")
            protocol = str(interface.get("protocol") or "")
            if not bus_id or not protocol or interface.get("source_of_truth") != "explicit":
                continue
            existing = bus_edges.get(bus_id) or []
            if not existing or any(component_id in {
                edge.get("source_component_id"), edge.get("target_component_id")
            } for edge in existing):
                continue
            peer_ids = {
                str(endpoint)
                for edge in existing
                for endpoint in (edge.get("source_component_id"), edge.get("target_component_id"))
                if endpoint and str(endpoint) != component_id
            }
            hosts = [
                peer_id for peer_id in peer_ids
                if "protocol_host" in set(component_map.get(peer_id, {}).get("capabilities") or [])
            ]
            if len(hosts) != 1:
                continue
            host = hosts[0]
            host_interfaces = [
                candidate for candidate in component_map[host].get("typed_interfaces") or []
                if candidate.get("protocol") == protocol and candidate.get("bus_id") == bus_id
            ]
            if len(host_interfaces) != 1:
                continue
            candidate = f"{bus_id}_{host}_to_{component_id}"
            edge_id = candidate
            suffix = 2
            while edge_id in used_ids:
                edge_id = f"{candidate}_{suffix}"
                suffix += 1
            used_ids.add(edge_id)
            roles = list(interface.get("signal_roles") or [])
            edge = {
                "id": edge_id,
                "from": host,
                "to": component_id,
                "source_component_id": host,
                "target_component_id": component_id,
                "from_interface_id": host_interfaces[0]["id"],
                "to_interface_id": interface["id"],
                "source_interface_id": host_interfaces[0]["id"],
                "target_interface_id": interface["id"],
                "source_pin": "",
                "target_pin": "",
                "net_id": bus_id,
                "bus_id": bus_id,
                "classification": "data",
                "connection_kind": "data",
                "kind": "data",
                "wire_kind": "data",
                "wire_class": "data",
                "protocol": protocol,
                "signal_roles": roles,
                "signal_role": roles[0] if len(roles) == 1 else "",
                "direction": "source_to_target",
                "optional": False,
                "confidence": 1.0,
                "compatibility_status": "unknown",
                "assumptions": [],
                "repair_provenance": [],
            }
            additions.append(edge)
            record = repair_record(
                "REPAIR.EXPLICIT_BUS_MEMBERSHIP",
                "connection",
                edge_id,
                "connections",
                None,
                edge_id,
                1.0,
                True,
            )
            _append_repair(architecture, edge, record)
    architecture["connections"] = connections + additions



def _connection_endpoint_id(connection: Mapping[str, Any], *, source: bool) -> str:
    return str(
        connection.get("source_component_id" if source else "target_component_id")
        or connection.get("from" if source else "to")
        or ""
    )


def _voltage_domain_bounds(value: Any) -> Optional[Tuple[float, float]]:
    if value in (None, "", [], {}):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return (number, number)
    if isinstance(value, Mapping):
        nominal = value.get("nominal_v") if value.get("nominal_v") is not None else value.get("voltage_v")
        minimum = value.get("min_v") if value.get("min_v") is not None else value.get("minimum_v")
        maximum = value.get("max_v") if value.get("max_v") is not None else value.get("maximum_v")
        try:
            nominal = float(nominal) if nominal is not None else None
            minimum = float(minimum) if minimum is not None else None
            maximum = float(maximum) if maximum is not None else None
        except (TypeError, ValueError):
            return None
        if minimum is not None or maximum is not None:
            low = minimum if minimum is not None else nominal
            high = maximum if maximum is not None else nominal
            if low is None:
                low = high
            if high is None:
                high = low
            if low is not None and high is not None:
                return (min(low, high), max(low, high))
        if nominal is not None:
            return (nominal, nominal)
    text = str(value or "")
    match = re.search(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*v\b",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        low, high = float(match.group(1)), float(match.group(2))
        return (min(low, high), max(low, high))
    values = [
        float(match.group(1))
        for match in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*v\b", text, flags=re.IGNORECASE)
    ]
    return (min(values), max(values)) if values else None


def _component_interface(component: Mapping[str, Any], interface_id: str) -> Optional[MutableMapping[str, Any]]:
    if not interface_id:
        return None
    for interface in component.get("typed_interfaces") or []:
        if isinstance(interface, MutableMapping) and str(interface.get("id") or "") == str(interface_id):
            return interface
    return None


def _component_operating_domain(component: Mapping[str, Any], interface_id: str = "") -> Any:
    interface = _component_interface(component, interface_id)
    if interface is not None:
        value = interface.get("operating_voltage_domain")
        if value not in (None, ""):
            return value
        if interface.get("voltage_rating_domain") in (None, ""):
            value = interface.get("voltage_domain")
            if value not in (None, ""):
                return value
    for key in (
        "output_voltage_v", "input_voltage_v", "operating_voltage_v", "nominal_voltage_v",
    ):
        if component.get(key) not in (None, ""):
            return component.get(key)
    requirements = component.get("power_requirements") or {}
    if isinstance(requirements, Mapping):
        for key in ("output_voltage_v", "input_voltage_v", "operating_voltage_v"):
            if requirements.get(key) not in (None, ""):
                return requirements.get(key)
    voltage = component.get("voltage")
    identity = token(_ac_contract_identity(component))
    if voltage not in (None, "") and not (
        "passive" in _effective_capabilities(component)
        and re.search(r"\b(?:capacitor|resistor|tvs|mov|varistor|snubber|fuse|diode|filter|protection)\b", identity)
    ):
        return voltage
    return None


def repair_passive_operating_voltage_domains(architecture: MutableMapping[str, Any]) -> None:
    """Separate passive withstand ratings from the connected operating rail.

    A passive's 50 V capacitor rating, 60 V MOV standoff, or 125 V fuse rating
    must never be interpreted as a demand that its connected net operate at
    that voltage.  Preserve the rating and bind the terminal's operating domain
    to the unique peer rail.  Dedicated validation still rejects under-rated
    parts after this repair.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    for edge in architecture.get("connections") or []:
        if not isinstance(edge, MutableMapping):
            continue
        classification = token(edge.get("classification") or edge.get("connection_kind")).replace(" ", "_")
        conductors = {token(value).replace(" ", "_") for value in edge.get("power_conductors") or []}
        if classification not in {"positive_power", "ac_power"} and not conductors & {"positive", "ac_line", "ac_hot"}:
            continue
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if source is None or target is None:
            continue
        source_interface_id = str(edge.get("source_interface_id") or edge.get("from_interface_id") or "")
        target_interface_id = str(edge.get("target_interface_id") or edge.get("to_interface_id") or "")
        pairs = (
            (source, source_interface_id, target, target_interface_id),
            (target, target_interface_id, source, source_interface_id),
        )
        for passive, passive_interface_id, peer, peer_interface_id in pairs:
            if "passive" not in _effective_capabilities(passive):
                continue
            interface = _component_interface(passive, passive_interface_id)
            if interface is None:
                continue
            peer_domain = _component_operating_domain(peer, peer_interface_id)
            if _voltage_domain_bounds(peer_domain) is None:
                continue
            old_domain = interface.get("operating_voltage_domain") or interface.get("voltage_domain")
            explicit_rating = any(
                interface.get(key) not in (None, "")
                for key in ("rated_voltage_domain", "voltage_rating_v", "rated_voltage_v", "maximum_voltage_v")
            ) or any(
                passive.get(key) not in (None, "")
                for key in ("voltage_rating_domain", "rated_voltage_domain", "voltage_rating_v", "rated_voltage_v", "maximum_voltage_v", "max_voltage_rating_v")
            )
            rating_text = " ".join(str(passive.get(key) or "") for key in (
                "voltage", "label", "name", "exact_part", "description", "role",
            ))
            conventional_rating_identity = bool(
                re.search(r"\b(?:rated|rating|withstand|working voltage|standoff|stand[ -]?off|piv|blocking voltage)\b", rating_text, flags=re.IGNORECASE)
                or (
                    re.search(r"\b(?:capacitor|tvs|mov|varistor)\b", rating_text, flags=re.IGNORECASE)
                    and re.search(r"(?<![\d.])\d+(?:\.\d+)?\s*v\b", rating_text, flags=re.IGNORECASE)
                )
            )
            # Never manufacture a withstand rating from an ordinary rail
            # declaration such as a 5 V pull-up supply or fuse terminal. A
            # missing rating remains an evidence gap; it is not equal to the
            # nominal operating voltage.
            if (
                interface.get("voltage_rating_domain") in (None, "")
                and old_domain not in (None, "")
                and (explicit_rating or conventional_rating_identity)
            ):
                interface["voltage_rating_domain"] = copy.deepcopy(old_domain)
            if _voltage_domain_bounds(interface.get("operating_voltage_domain")) == _voltage_domain_bounds(peer_domain):
                continue
            interface["operating_voltage_domain"] = copy.deepcopy(peer_domain)
            interface["voltage_domain"] = copy.deepcopy(peer_domain)
            _append_repair(architecture, edge, repair_record(
                "REPAIR.PASSIVE_OPERATING_VOLTAGE_DOMAIN",
                "interface",
                str(interface.get("id") or passive_interface_id or passive.get("id") or "passive"),
                "operating_voltage_domain",
                old_domain,
                copy.deepcopy(peer_domain),
                0.99,
                True,
            ))


def _edge_has_power_conductor(connection: Mapping[str, Any], conductor: str) -> bool:
    declared = set(connection.get("power_conductors") or [])
    if declared:
        return conductor in declared
    classification = token(connection.get("classification") or connection.get("connection_kind"))
    if conductor == "positive":
        return classification in {"positive power", "positive_power"}
    return classification in {"ground", "return"}


def _unique_connection_id(base: str, used: Set[str]) -> str:
    candidate = slug(base, "connection")
    value = candidate
    index = 2
    while value in used:
        value = f"{candidate}_{index}"
        index += 1
    used.add(value)
    return value


def _make_power_edge(
    architecture: MutableMapping[str, Any],
    *,
    edge_id: str,
    source_component: MutableMapping[str, Any],
    target_component: MutableMapping[str, Any],
    ground: bool,
    source_interface_id: str = "",
    target_interface_id: str = "",
    source_pin: str = "",
    target_pin: str = "",
    rule: str,
    reason: str,
    confidence: float,
) -> MutableMapping[str, Any]:
    seed: MutableMapping[str, Any] = {
        "id": edge_id,
        "net_id": "gnd" if ground else f"rail_{slug(source_component.get('id'), 'source')}",
    }
    source_interface_id = source_interface_id or _ensure_power_interface(
        architecture,
        source_component,
        source=True,
        ground=ground,
        connection=seed,
    )
    target_interface_id = target_interface_id or _ensure_power_interface(
        architecture,
        target_component,
        source=False,
        ground=ground,
        connection=seed,
    )
    source_id = str(source_component.get("id") or "")
    target_id = str(target_component.get("id") or "")
    edge: MutableMapping[str, Any] = {
        "id": edge_id,
        "from": source_id,
        "to": target_id,
        "source_component_id": source_id,
        "target_component_id": target_id,
        "from_interface_id": source_interface_id,
        "to_interface_id": target_interface_id,
        "source_interface_id": source_interface_id,
        "target_interface_id": target_interface_id,
        "from_pin": source_pin or ("GND" if ground else "POSITIVE"),
        "to_pin": target_pin or ("GND" if ground else "POSITIVE"),
        "source_pin": source_pin or ("GND" if ground else "POSITIVE"),
        "target_pin": target_pin or ("GND" if ground else "POSITIVE"),
        "label": "GND_COMMON" if ground else "OPERATING_SUPPLY",
        "interface": "ground return conductor" if ground else "positive supply conductor",
        "description": reason,
        "reason": reason,
        "net_id": "gnd" if ground else f"rail_{slug(source_id, 'source')}",
        "bus_id": "",
        "classification": "ground" if ground else "positive_power",
        "connection_kind": "ground" if ground else "positive_power",
        "kind": "resource",
        "wire_kind": "power",
        "wire_class": "ground" if ground else "positive_power",
        "protocol": "",
        "signal_role": "return" if ground else "positive_supply",
        "signal_roles": ["GROUND" if ground else "POSITIVE"],
        "power_conductors": ["return" if ground else "positive"],
        "direction": "source_to_target",
        "optional": False,
        "confidence": confidence,
        "compatibility_status": "unknown",
        "assumptions": [reason],
        "repair_provenance": [],
    }
    record = repair_record(
        rule,
        "connection",
        edge_id,
        "connections",
        None,
        edge_id,
        confidence,
        True,
    )
    _append_repair(architecture, edge, record)
    return edge





def _parse_rail_voltage_token(value: str) -> Optional[float]:
    text = token(value).replace(" ", "")
    match = re.fullmatch(r"([0-9]+)v([0-9]+)", text)
    if match:
        return float(f"{match.group(1)}.{match.group(2)}")
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)v?", text)
    if match:
        return float(match.group(1))
    return None


def repair_regulator_voltage_domains(architecture: MutableMapping[str, Any]) -> None:
    """Bind converter VIN/VOUT terminals to their declared input/output rails.

    Legacy display normalization can relabel a DC/DC converter as generic power
    distribution and can then copy the input voltage onto VOUT. That hides the
    only usable 5 V or 3.3 V source from deterministic fanout. Repair only when
    the component identity explicitly states a conversion such as ``24 V to 5
    V`` or ``5V_LOGIC to 3V3_LOGIC``. Input ranges remain ranges; they are not
    collapsed to their maximum value.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }

    for component_id, component in components.items():
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description", "voltage",
        )))
        if not re.search(r"\b(?:regulator|converter|buck|boost|dc[ /-]?dc)\b", identity):
            continue
        compact = identity.replace("_", " ")
        requirements = component.get("power_requirements") or {}

        def declared_number(*values: Any) -> Optional[float]:
            for value in values:
                if value in (None, ""):
                    continue
                try:
                    return float(value)
                except (TypeError, ValueError):
                    parsed = _parse_rail_voltage_token(str(value))
                    if parsed is not None:
                        return parsed
            return None

        output_value: Optional[float] = declared_number(
            component.get("output_voltage_v"),
            requirements.get("output_voltage_v") if isinstance(requirements, Mapping) else None,
        )
        input_value: Optional[float] = declared_number(
            component.get("input_voltage_v"),
            requirements.get("input_voltage_v") if isinstance(requirements, Mapping) else None,
        )
        input_min = declared_number(
            component.get("input_voltage_min_v"),
            requirements.get("input_voltage_min_v") if isinstance(requirements, Mapping) else None,
        )
        input_max = declared_number(
            component.get("input_voltage_max_v"),
            requirements.get("input_voltage_max_v") if isinstance(requirements, Mapping) else None,
        )
        input_domain: Any = None
        if input_min is not None or input_max is not None:
            lower = input_min if input_min is not None else input_max
            upper = input_max if input_max is not None else input_min
            input_domain = {"min_v": min(lower, upper), "max_v": max(lower, upper)}

        range_match = re.search(
            r"\b(?P<minimum>[0-9]+(?:\.[0-9]+)?)\s*[-–]\s*"
            r"(?P<maximum>[0-9]+(?:\.[0-9]+)?)\s*v?\s*(?:input|in)\b",
            compact,
        )
        if range_match:
            minimum = float(range_match.group("minimum"))
            maximum = float(range_match.group("maximum"))
            input_domain = {"min_v": minimum, "max_v": maximum}

        # Endpoint metadata is often more precise than the component summary.
        # In particular, generated converter components may expose a VOUT+
        # interface with 19 V/5 V while omitting output_voltage_v entirely.
        # Recover that declared output so the converter topology pass still
        # runs and can synthesize/rebind the missing VIN side.
        for declared_interface in component.get("typed_interfaces") or []:
            if not isinstance(declared_interface, Mapping):
                continue
            declared_kind = token(
                declared_interface.get("interface_kind")
                or declared_interface.get("kind")
            )
            declared_direction = token(declared_interface.get("direction"))
            declared_role = token(
                declared_interface.get("interface_role")
                or declared_interface.get("current_role")
            )
            declared_low, declared_high = _voltage_domain_numbers(
                declared_interface.get("voltage_domain")
            )
            if declared_low is None or declared_high is None:
                continue
            if output_value is None and (
                declared_kind in {"power source", "power_source"}
                or declared_direction == "output"
                or declared_role in {"regulated output", "regulated_output", "power output"}
            ):
                if abs(float(declared_low) - float(declared_high)) <= 0.15:
                    output_value = (float(declared_low) + float(declared_high)) / 2.0
            if input_domain is None and input_value is None and (
                declared_kind in {"power input", "power_input"}
                or declared_direction == "input"
                or declared_role in {"source input", "source_input", "power input"}
            ):
                input_domain = {
                    "min_v": float(declared_low),
                    "max_v": float(declared_high),
                }

        conversion = re.search(
            r"\b(?P<input>[0-9]+(?:v[0-9]+|\.[0-9]+)?)(?:\s*v)?(?:\s+\w+){0,3}\s+(?:to|into|->)\s+"
            r"(?P<output>[0-9]+(?:v[0-9]+|\.[0-9]+)?)(?:\s*v)?\b",
            compact,
        )
        if conversion:
            if input_domain is None:
                input_value = _parse_rail_voltage_token(conversion.group("input"))
            output_value = _parse_rail_voltage_token(conversion.group("output"))
        if output_value is None:
            output_match = re.search(
                r"\b(?:output|out|generates?|creates?)\s+(?P<value>[0-9]+(?:v[0-9]+|\.[0-9]+)?)(?:\s*v)?\b|"
                r"\b(?P<value2>[0-9]+(?:v[0-9]+|\.[0-9]+)?)(?:\s*v)?\s+(?:logic\s+)?(?:output|rail)\b",
                compact,
            )
            if output_match:
                output_value = _parse_rail_voltage_token(output_match.group("value") or output_match.group("value2"))
        if input_domain is None and input_value is None:
            input_match = re.search(
                r"\b(?:input|in)\s+(?P<value>[0-9]+(?:v[0-9]+|\.[0-9]+)?)(?:\s*v)?\b|"
                r"\b(?P<value2>[0-9]+(?:v[0-9]+|\.[0-9]+)?)(?:\s*v)?\s+(?:logic\s+)?(?:input|in)\b",
                compact,
            )
            if input_match:
                input_value = _parse_rail_voltage_token(input_match.group("value") or input_match.group("value2"))
        if output_value is None:
            continue

        component["normalized_category"] = "regulator"
        component["category"] = "Regulator"
        caps = set(component.get("capabilities") or infer_capabilities(component))
        caps.update({"power_conversion", "consumes_power", "provides_power", "requires_positive_supply", "requires_return"})
        caps.discard("passive")
        component["capabilities"] = sorted(caps)
        component.setdefault("output_voltage_v", output_value)
        if input_domain is not None:
            if isinstance(input_domain, Mapping):
                if input_domain.get("min_v") is not None:
                    component.setdefault("input_voltage_min_v", input_domain.get("min_v"))
                if input_domain.get("max_v") is not None:
                    component.setdefault("input_voltage_max_v", input_domain.get("max_v"))
            else:
                component.setdefault("input_voltage_v", input_domain)
        elif input_value is not None:
            component.setdefault("input_voltage_v", input_value)

        interfaces_by_pin: Dict[str, MutableMapping[str, Any]] = {}
        for interface in component.get("typed_interfaces") or []:
            if not isinstance(interface, MutableMapping):
                continue
            terminal_text = token(" ".join(str(interface.get(key) or "") for key in (
                "name", "label", "pin", "interface_role",
            )))
            kind = slug(interface.get("interface_kind"), "")
            is_output = bool(re.search(r"\b(?:vout|out|output|5v|3v3)\b", terminal_text))
            is_input = bool(re.search(r"\b(?:vin|input|in)\b", terminal_text))
            is_ground = bool(re.search(r"\b(?:gnd|ground|return|vout-|vin-)\b", terminal_text))

            if is_ground or kind == "ground":
                interface["interface_kind"] = "ground"
                interface["interface_role"] = "ground_reference"
                interface["voltage_domain"] = 0.0
                interface["direction"] = "passive"
            elif kind == "power_source" or (kind == "power" and is_output and not is_input):
                interface["interface_kind"] = "power_source"
                interface["interface_role"] = "regulated_output"
                interface["voltage_domain"] = output_value
                interface["direction"] = "output"
            elif kind == "power_input" or (kind == "power" and is_input):
                interface["interface_kind"] = "power_input"
                interface["interface_role"] = "source_input"
                interface["voltage_domain"] = input_domain if input_domain is not None else input_value
                interface["direction"] = "input"

            pin_key = token(interface.get("pin") or interface.get("name"))
            if pin_key:
                interfaces_by_pin.setdefault(pin_key, interface)

        typed_interfaces = component.setdefault("typed_interfaces", [])
        positive_inputs = [
            interface for interface in typed_interfaces
            if isinstance(interface, MutableMapping)
            and token(interface.get("interface_kind") or interface.get("kind")) in {"power input", "power_input"}
            and not re.search(r"\b(?:gnd|ground|return|vin-|input-)\b", token(" ".join(
                str(interface.get(key) or "") for key in ("id", "name", "pin", "label", "interface_role")
            )))
        ]
        positive_outputs = [
            interface for interface in typed_interfaces
            if isinstance(interface, MutableMapping)
            and token(interface.get("interface_kind") or interface.get("kind")) in {"power source", "power_source"}
            and not re.search(r"\b(?:gnd|ground|return|vout-|output-)\b", token(" ".join(
                str(interface.get(key) or "") for key in ("id", "name", "pin", "label", "interface_role")
            )))
        ]
        inbound_positive = any(
            isinstance(connection, Mapping)
            and _connection_endpoint_id(connection, source=False) == component_id
            and token(connection.get("classification") or connection.get("connection_kind")) in {"positive power", "positive_power", "power"}
            for connection in architecture.get("connections") or []
        )
        outbound_positive = any(
            isinstance(connection, Mapping)
            and _connection_endpoint_id(connection, source=True) == component_id
            and token(connection.get("classification") or connection.get("connection_kind")) in {"positive power", "positive_power", "power"}
            for connection in architecture.get("connections") or []
        )

        def unique_interface_id(seed: str) -> str:
            existing = {
                str(interface.get("id") or "")
                for interface in typed_interfaces
                if isinstance(interface, Mapping)
            }
            candidate = seed
            index = 2
            while candidate in existing:
                candidate = f"{seed}_{index}"
                index += 1
            return candidate

        # Every non-bidirectional converter necessarily has an input terminal
        # and an output terminal even when the model only emitted VOUT.  Create
        # topology placeholders rather than validating a battery feed against
        # the regulated output voltage.  The VIN acceptance remains explicitly
        # unverified until a datasheet supplies min/max ratings.
        if inbound_positive and not positive_inputs:
            interface_id = unique_interface_id(f"{component_id}__vin_positive")
            inferred_input: MutableMapping[str, Any] = {
                "id": interface_id,
                "component_id": component_id,
                "name": "VIN+",
                "label": "Converter input positive",
                "pin": "VIN+",
                "interface_kind": "power_input",
                "kind": "power_input",
                "interface_role": "source_input",
                "current_role": "sink",
                "direction": "input",
                "voltage_domain": copy.deepcopy(input_domain if input_domain is not None else input_value),
                "signal_role": "POSITIVE",
                "signal_roles": ["POSITIVE"],
                "confidence": 0.72,
                "source_of_truth": "deterministic_converter_topology",
                "verification_status": "requires_confirmation",
                "assumptions": [
                    "A DC/DC converter requires a positive VIN terminal; verify the selected part's exact input range and pin assignment."
                ],
            }
            typed_interfaces.append(inferred_input)
            positive_inputs.append(inferred_input)
            interfaces_by_pin[token("VIN+")] = inferred_input
            pins = component.setdefault("pins", [])
            if "VIN+" not in pins:
                pins.append("VIN+")
            labels = component.setdefault("interfaces", [])
            if "VIN+" not in labels:
                labels.append("VIN+")
            _append_repair(architecture, inferred_input, repair_record(
                "REPAIR.SYNTHESIZE_CONVERTER_INPUT",
                "component",
                component_id,
                "typed_interfaces",
                None,
                interface_id,
                0.72,
                True,
            ))

        if outbound_positive and not positive_outputs:
            interface_id = unique_interface_id(f"{component_id}__vout_positive")
            inferred_output: MutableMapping[str, Any] = {
                "id": interface_id,
                "component_id": component_id,
                "name": "VOUT+",
                "label": "Regulated output positive",
                "pin": "VOUT+",
                "interface_kind": "power_source",
                "kind": "power_source",
                "interface_role": "regulated_output",
                "current_role": "source",
                "direction": "output",
                "voltage_domain": output_value,
                "signal_role": "POSITIVE",
                "signal_roles": ["POSITIVE"],
                "confidence": 0.9,
                "source_of_truth": "deterministic_converter_topology",
                "verification_status": "requires_confirmation",
                "assumptions": [
                    "A DC/DC converter requires a positive VOUT terminal; verify the selected part's exact output setpoint and pin assignment."
                ],
            }
            typed_interfaces.append(inferred_output)
            positive_outputs.append(inferred_output)
            interfaces_by_pin[token("VOUT+")] = inferred_output
            pins = component.setdefault("pins", [])
            if "VOUT+" not in pins:
                pins.append("VOUT+")
            labels = component.setdefault("interfaces", [])
            if "VOUT+" not in labels:
                labels.append("VOUT+")
            _append_repair(architecture, inferred_output, repair_record(
                "REPAIR.SYNTHESIZE_CONVERTER_OUTPUT",
                "component",
                component_id,
                "typed_interfaces",
                None,
                interface_id,
                0.9,
                True,
            ))

        preferred_input = sorted(positive_inputs, key=lambda item: _power_interface_rank(item, source=False))[0] if positive_inputs else None
        preferred_output = sorted(positive_outputs, key=lambda item: _power_interface_rank(item, source=True))[0] if positive_outputs else None

        # Rebind and classify the converter's concrete conductors before logic
        # fanout searches for a grounded regulated output.
        for connection in architecture.get("connections") or []:
            if not isinstance(connection, MutableMapping):
                continue
            source_id = _connection_endpoint_id(connection, source=True)
            target_id = _connection_endpoint_id(connection, source=False)
            if component_id not in {source_id, target_id}:
                continue
            is_source = source_id == component_id
            pin = token(
                connection.get("source_pin" if is_source else "target_pin")
                or connection.get("from_pin" if is_source else "to_pin")
            )
            endpoint = interfaces_by_pin.get(pin)
            is_positive_edge = token(
                connection.get("classification") or connection.get("connection_kind")
            ) in {"positive power", "positive_power", "power"} or "positive" in set(connection.get("power_conductors") or [])
            if is_positive_edge:
                # Edge direction is the strongest topology evidence for a
                # one-way converter: inbound positive conductors terminate at
                # VIN+, outbound conductors originate at VOUT+.  Never compare
                # the battery against the converter's regulated output domain.
                endpoint = preferred_output if is_source else preferred_input
            if endpoint is not None:
                endpoint_id = endpoint.get("id")
                endpoint_pin = str(endpoint.get("pin") or endpoint.get("name") or "")
                if is_source:
                    previous_id = connection.get("source_interface_id") or connection.get("from_interface_id")
                    connection["source_interface_id"] = endpoint_id
                    connection["from_interface_id"] = endpoint_id
                    if endpoint_pin:
                        connection["source_pin"] = endpoint_pin
                        connection["from_pin"] = endpoint_pin
                else:
                    previous_id = connection.get("target_interface_id") or connection.get("to_interface_id")
                    connection["target_interface_id"] = endpoint_id
                    connection["to_interface_id"] = endpoint_id
                    if endpoint_pin:
                        connection["target_pin"] = endpoint_pin
                        connection["to_pin"] = endpoint_pin
                if previous_id != endpoint_id and is_positive_edge:
                    _append_repair(architecture, connection, repair_record(
                        "REPAIR.CONVERTER_POWER_DIRECTION_BINDING",
                        "connection",
                        str(connection.get("id") or f"{component_id}_power"),
                        "source_endpoint" if is_source else "target_endpoint",
                        previous_id,
                        endpoint_id,
                        0.995,
                        True,
                    ))
            endpoint_kind = str((endpoint or {}).get("interface_kind") or "")
            if endpoint_kind == "ground":
                connection.update({
                    "classification": "ground",
                    "connection_kind": "ground",
                    "kind": "resource",
                    "wire_kind": "power",
                    "signal_role": "GROUND",
                    "signal_roles": ["GROUND"],
                    "power_conductors": ["return"],
                })
            elif endpoint_kind in {"power_input", "power_source"}:
                connection.update({
                    "classification": "positive_power",
                    "connection_kind": "positive_power",
                    "kind": "resource",
                    "wire_kind": "power",
                    "signal_role": "POSITIVE",
                    "signal_roles": ["POSITIVE"],
                    "power_conductors": ["positive"],
                })

def _interface_for_signal_role(
    component: Mapping[str, Any],
    role: str,
    *,
    protocol: str = "",
) -> Optional[MutableMapping[str, Any]]:
    wanted = str(role or "").upper()
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, MutableMapping):
            continue
        interface_protocol = token(interface.get("protocol"))
        roles = {str(value or "").upper() for value in interface.get("signal_roles") or []}
        roles.update(extract_signal_roles(
            interface.get("name"), interface.get("pin"), protocol=protocol or interface_protocol,
        ))
        if protocol and interface_protocol not in {"", token(protocol)}:
            continue
        if wanted in roles:
            return interface
    return None


def _interface_named(
    component: Mapping[str, Any],
    *patterns: str,
) -> Optional[MutableMapping[str, Any]]:
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, MutableMapping):
            continue
        text = token(" ".join(str(interface.get(key) or "") for key in (
            "id", "name", "label", "pin", "interface_role",
        )))
        if any(re.search(pattern, text) for pattern in patterns):
            return interface
    return None


def _make_signal_edge(
    architecture: MutableMapping[str, Any],
    *,
    edge_id: str,
    source_component: MutableMapping[str, Any],
    target_component: MutableMapping[str, Any],
    source_interface: MutableMapping[str, Any],
    target_interface: MutableMapping[str, Any],
    source_pin: str,
    target_pin: str,
    label: str,
    protocol: str,
    signal_roles: Sequence[str],
    classification: str,
    direction: str,
    bus_id: str,
    rule: str,
    reason: str,
    confidence: float = 0.96,
) -> MutableMapping[str, Any]:
    source_id = str(source_component.get("id") or "")
    target_id = str(target_component.get("id") or "")
    roles = [str(value or "").upper() for value in signal_roles if str(value or "").strip()]
    edge: MutableMapping[str, Any] = {
        "id": edge_id,
        "from": source_id,
        "to": target_id,
        "source_component_id": source_id,
        "target_component_id": target_id,
        "from_interface_id": str(source_interface.get("id") or ""),
        "to_interface_id": str(target_interface.get("id") or ""),
        "source_interface_id": str(source_interface.get("id") or ""),
        "target_interface_id": str(target_interface.get("id") or ""),
        "from_pin": source_pin,
        "to_pin": target_pin,
        "source_pin": source_pin,
        "target_pin": target_pin,
        "label": label,
        "interface": reason,
        "description": reason,
        "reason": reason,
        "net_id": bus_id or slug(label, edge_id),
        "bus_id": bus_id,
        "classification": classification,
        "connection_kind": classification,
        "kind": "data" if classification == "data" else "control",
        "primary_kind": "data" if classification == "data" else "control",
        "wire_kind": "data" if classification == "data" else "signal",
        "wire_class": "data" if classification == "data" else "control",
        "protocol": protocol,
        "signal_role": roles[0] if len(roles) == 1 else "",
        "signal_roles": roles,
        "direction": direction,
        "optional": False,
        "confidence": confidence,
        "compatibility_status": "compatible",
        "assumptions": [reason],
        "repair_provenance": [],
    }
    record = repair_record(
        rule,
        "connection",
        edge_id,
        "connections",
        None,
        edge_id,
        confidence,
        True,
    )
    _append_repair(architecture, edge, record)
    return edge


def _required_live_component(component: Mapping[str, Any]) -> bool:
    if component.get("live") is False or component.get("render_in_graph") is False:
        return False
    if component.get("optional") is True or component.get("required") is False:
        return False
    caps = set(component.get("capabilities") or infer_capabilities(component))
    if caps & {"external_interface", "self_powered", "mechanical_structure", "bench_tool", "assembly_support"}:
        return False
    return True



_SELECTABLE_OPERATING_PROTOCOLS = {"i2c", "uart", "spi"}
_PROTOCOL_REQUIRED_ROLES: Dict[str, Set[str]] = {
    "i2c": {"SDA", "SCL"},
    "uart": {"TX", "RX"},
    "spi": {"SCK", "CS"},
}


def _strong_protocol_from_connection(edge: Mapping[str, Any]) -> str:
    """Return a protocol proven by conductor names, independent of stale tags.

    TX/RX alone is intentionally not treated as UART proof: RF receivers,
    video links, CAN transceivers, and other interfaces use those same tokens.
    UART correction therefore requires explicit UART/serial context. SDA/SCL
    and SPI conductor names remain strong protocol-specific evidence.
    """
    values = (
        edge.get("source_pin"), edge.get("target_pin"),
        edge.get("from_pin"), edge.get("to_pin"),
        edge.get("source_signal_role"), edge.get("target_signal_role"),
        edge.get("signal_role"), edge.get("signal_roles"),
        edge.get("label"), edge.get("interface"),
    )
    i2c_roles = set(extract_signal_roles(*values, protocol="i2c"))
    uart_roles = set(extract_signal_roles(*values, protocol="uart"))
    spi_roles = set(extract_signal_roles(*values, protocol="spi"))
    has_i2c = bool(i2c_roles & {"SDA", "SCL"})
    has_uart = bool(uart_roles & {"TX", "RX"})
    has_spi = bool(spi_roles & {"SCK", "MOSI", "MISO", "CS"})
    context_values = (
        edge.get("protocol"), edge.get("interface"), edge.get("label"), edge.get("description"),
    )
    context = token(" ".join(str(value or "") for value in context_values))
    current = _connection_protocol(edge)
    uart_context = bool(
        current == "uart"
        or infer_protocol(*context_values) == "uart"
        or re.search(r"\b(?:uart|serial|usart)\b", context)
    )
    non_uart_context = bool(
        current in {"rf", "analog", "can", "rs485", "usb"}
        or re.search(r"\b(?:rf|radio|wireless|cvbs|video|can|rs485|usb)\b", context)
    )
    if has_i2c:
        return "i2c"
    if has_uart and uart_context and not non_uart_context:
        return "uart"
    if has_spi and not has_i2c:
        return "spi"
    return ""


def _connection_protocol(edge: Mapping[str, Any]) -> str:
    value = str(edge.get("protocol") or "")
    return infer_protocol(value) or slug(value, "")


def _connection_protocol_roles(edge: Mapping[str, Any], protocol: str) -> Set[str]:
    return set(extract_signal_roles(
        edge.get("source_pin"), edge.get("target_pin"),
        edge.get("from_pin"), edge.get("to_pin"),
        edge.get("source_signal_role"), edge.get("target_signal_role"),
        edge.get("signal_role"), edge.get("signal_roles"),
        edge.get("label"), edge.get("interface"),
        protocol=protocol,
    ))


def repair_single_operating_protocol_selection(architecture: MutableMapping[str, Any]) -> None:
    """Choose one represented operating bus for ordinary multi-protocol devices.

    Sensors and modules often *support* I2C, SPI, and UART, but one assembled
    design normally selects one of those transports. A generated partial SDA
    edge mislabeled as UART previously enrolled the same IMU in both validators,
    producing mutually contradictory I2C and full-duplex UART blockers. This
    repair first trusts unambiguous conductor names, then records the sole
    connected/complete transport as the operating protocol while retaining the
    other interfaces as supported-but-not-selected capabilities.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]

    # Correct protocol tags from exact conductor evidence before any protocol
    # completeness rule or interface-selection heuristic runs.
    for edge in connections:
        strong = _strong_protocol_from_connection(edge)
        if not strong:
            continue
        current = _connection_protocol(edge)
        if current == strong:
            continue
        original = edge.get("protocol")
        edge["protocol"] = strong
        edge["protocol_explicit"] = False
        edge["connection_kind"] = "data"
        edge["classification"] = "data"
        edge["kind"] = "data"
        edge["wire_kind"] = "data"
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        old_bus = str(edge.get("bus_id") or "")
        if not old_bus or (current and old_bus.startswith(current)):
            edge["bus_id"] = f"{strong}_{slug(source_id or target_id, 'bus')}"
        if not edge.get("net_id") or edge.get("net_id") == old_bus:
            edge["net_id"] = edge.get("bus_id")
        record = repair_record(
            "REPAIR.CONDUCTOR_PROTOCOL",
            "connection",
            str(edge.get("id") or f"{source_id}_to_{target_id}"),
            "protocol",
            original,
            strong,
            1.0,
            True,
        )
        _append_repair(architecture, edge, record)

    incident: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for edge in connections:
        protocol = _connection_protocol(edge)
        if protocol not in _SELECTABLE_OPERATING_PROTOCOLS:
            continue
        for component_id in {
            _connection_endpoint_id(edge, source=True),
            _connection_endpoint_id(edge, source=False),
        }:
            if not component_id:
                continue
            bucket = incident.setdefault(component_id, {}).setdefault(
                protocol, {"roles": set(), "edge_ids": []}
            )
            bucket["roles"].update(_connection_protocol_roles(edge, protocol))
            bucket["edge_ids"].append(str(edge.get("id") or ""))

    for component_id, component in components.items():
        caps = set(component.get("capabilities") or infer_capabilities(component))
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
        )))
        # Bridges/translators intentionally terminate two protocol families.
        if caps & {"physical_transceiver", "protocol_bridge", "gateway"} or re.search(
            r"\b(?:bridge|translator|gateway|protocol converter|usb[ -]to[ -]uart)\b",
            identity,
        ):
            continue
        if component.get("multi_protocol_required") is True or component.get("redundant_protocols") is True:
            continue
        # Hosts/controllers routinely operate several buses at once. Protocol
        # selection is for a peripheral module's alternative operating modes,
        # not for pruning an MCU, SBC, gateway, or communications controller to
        # one transport.
        if caps & {"controller", "protocol_host", "communication_controller", "computer"}:
            continue

        interfaces = [
            interface for interface in component.get("typed_interfaces") or []
            if isinstance(interface, MutableMapping)
        ]
        declared = {
            str(interface.get("protocol") or "")
            for interface in interfaces
            if str(interface.get("protocol") or "") in _SELECTABLE_OPERATING_PROTOCOLS
        }
        raw_protocols = component.get("protocols") or []
        if isinstance(raw_protocols, str):
            raw_protocols = [raw_protocols]
        declared.update(
            infer_protocol(value) or slug(value, "")
            for value in raw_protocols
            if (infer_protocol(value) or slug(value, "")) in _SELECTABLE_OPERATING_PROTOCOLS
        )
        declared.discard("")
        if len(declared) < 2:
            continue

        explicit = (
            component.get("operating_protocol")
            or component.get("selected_protocol")
            or component.get("active_protocol")
        )
        selected = infer_protocol(explicit) or slug(explicit, "") if explicit else ""
        if selected not in declared:
            selected = ""

        connected = incident.get(component_id, {})
        complete = []
        for protocol, evidence in connected.items():
            required_roles = _PROTOCOL_REQUIRED_ROLES.get(protocol, set())
            roles = set(evidence.get("roles") or set())
            if required_roles and required_roles.issubset(roles):
                complete.append(protocol)
        if not selected and len(complete) == 1:
            selected = complete[0]
        if not selected:
            connected_protocols = [
                protocol for protocol, evidence in connected.items()
                if evidence.get("edge_ids")
            ]
            if len(connected_protocols) == 1:
                selected = connected_protocols[0]
        if not selected:
            continue

        prior = component.get("operating_protocol") or component.get("selected_protocol")
        supported = set(declared)
        existing_supported = component.get("supported_protocols") or []
        if isinstance(existing_supported, str):
            existing_supported = [existing_supported]
        supported.update(
            infer_protocol(value) or slug(value, "")
            for value in existing_supported
            if value
        )
        component["supported_protocols"] = sorted(value for value in supported if value)
        component["operating_protocol"] = selected
        component["selected_protocol"] = selected
        component["active_protocols"] = [selected]
        component["protocols"] = [selected]

        for interface in interfaces:
            protocol = str(interface.get("protocol") or "")
            if protocol not in declared:
                continue
            is_selected = protocol == selected
            interface["active"] = is_selected
            interface["selection_status"] = "selected" if is_selected else "supported_not_selected"
            if is_selected:
                interface["optional"] = False
                interface["required"] = True
                interface["required_for_operation"] = True
            else:
                interface["optional"] = True
                interface["required"] = False
                interface["required_for_operation"] = False

        record = repair_record(
            "REPAIR.SELECT_OPERATING_PROTOCOL",
            "component",
            component_id,
            "operating_protocol",
            prior,
            selected,
            0.99,
            True,
        )
        _append_repair(architecture, None, record)


def repair_required_i2c_device_fanout(architecture: MutableMapping[str, Any]) -> None:
    """Complete an omitted required I2C sensor fanout before validation.

    A model can explicitly create five required ToF components and a valid
    STM32 I2C host yet omit every repetitive SDA/SCL/VCC/GND edge.  The old
    validator then multiplied that one omission into five isolated-component,
    five power-positive, five return, five SDA, and five SCL blockers.  This
    repair is deliberately generic: it only connects required onboard devices
    that expose explicit SDA *and* SCL terminals, and only when exactly one
    live I2C host is available.  Devices with XSHUT/enable terminals also receive
    distinct logical controller outputs so same-address sensor families have a
    complete first-pass topology without inventing package pin numbers.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}

    hosts: List[Tuple[MutableMapping[str, Any], MutableMapping[str, Any], MutableMapping[str, Any]]] = []
    for component in components.values():
        caps = set(component.get("capabilities") or infer_capabilities(component))
        if not caps & {"controller", "protocol_host", "communication_controller"}:
            continue
        sda = _interface_for_signal_role(component, "SDA", protocol="i2c")
        scl = _interface_for_signal_role(component, "SCL", protocol="i2c")
        if sda is not None and scl is not None:
            hosts.append((component, sda, scl))
    if len(hosts) != 1:
        return
    host, host_sda, host_scl = hosts[0]
    host_id = str(host.get("id") or "")
    bus_id = str(host_sda.get("bus_id") or host_scl.get("bus_id") or f"i2c_{host_id}_bus")
    host_sda["bus_id"] = bus_id
    host_scl["bus_id"] = bus_id

    targets: List[Tuple[MutableMapping[str, Any], MutableMapping[str, Any], MutableMapping[str, Any]]] = []
    for component_id, component in components.items():
        if component_id == host_id or not _required_live_component(component):
            continue
        caps = set(component.get("capabilities") or infer_capabilities(component))
        if not caps & {"sensor", "protocol_device", "physical_transceiver", "storage", "display"}:
            continue
        sda = _interface_for_signal_role(component, "SDA", protocol="i2c")
        scl = _interface_for_signal_role(component, "SCL", protocol="i2c")
        if sda is None or scl is None:
            continue
        sda["bus_id"] = bus_id
        scl["bus_id"] = bus_id
        targets.append((component, sda, scl))

    def has_role_edge(component_id: str, role: str) -> bool:
        wanted = role.upper()
        for edge in connections:
            if component_id not in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }:
                continue
            roles = {str(value or "").upper() for value in edge.get("signal_roles") or []}
            roles.update(extract_signal_roles(
                edge.get("source_pin"), edge.get("target_pin"), edge.get("label"),
                edge.get("interface"), protocol="i2c",
            ))
            if wanted in roles:
                return True
        return False

    xshut_targets: List[MutableMapping[str, Any]] = []
    for target, target_sda, target_scl in targets:
        target_id = str(target.get("id") or "")
        if not has_role_edge(target_id, "SDA"):
            edge_id = _unique_connection_id(f"{host_id}_to_{target_id}_i2c_sda", used_ids)
            connections.append(_make_signal_edge(
                architecture,
                edge_id=edge_id,
                source_component=host,
                target_component=target,
                source_interface=host_sda,
                target_interface=target_sda,
                source_pin=str(host_sda.get("pin") or host_sda.get("name") or "SDA"),
                target_pin=str(target_sda.get("pin") or target_sda.get("name") or "SDA"),
                label="I2C_SDA",
                protocol="i2c",
                signal_roles=["SDA"],
                classification="data",
                direction="bidirectional",
                bus_id=bus_id,
                rule="REPAIR.REQUIRED_I2C_FANOUT",
                reason="Connected a required onboard I2C device to the architecture's single explicit SDA host.",
            ))
        if not has_role_edge(target_id, "SCL"):
            edge_id = _unique_connection_id(f"{host_id}_to_{target_id}_i2c_scl", used_ids)
            connections.append(_make_signal_edge(
                architecture,
                edge_id=edge_id,
                source_component=host,
                target_component=target,
                source_interface=host_scl,
                target_interface=target_scl,
                source_pin=str(host_scl.get("pin") or host_scl.get("name") or "SCL"),
                target_pin=str(target_scl.get("pin") or target_scl.get("name") or "SCL"),
                label="I2C_SCL",
                protocol="i2c",
                signal_roles=["SCL"],
                classification="data",
                direction="source_to_target",
                bus_id=bus_id,
                rule="REPAIR.REQUIRED_I2C_FANOUT",
                reason="Connected a required onboard I2C device to the architecture's single explicit SCL host.",
            ))
        if _interface_named(target, r"\bxshut\b", r"\bshutdown\b", r"\benable\b") is not None:
            xshut_targets.append(target)

    # Distinct logical enable lines are safe to synthesize because the device
    # terminals are explicit and the architecture already selected a controller.
    # Exact MCU package/header pins remain a visible verification obligation.
    for index, target in enumerate(xshut_targets, start=1):
        target_id = str(target.get("id") or "")
        if any(
            target_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}
            and re.search(r"\bxshut\b", token(" ".join(str(edge.get(key) or "") for key in (
                "label", "interface", "source_pin", "target_pin", "from_pin", "to_pin",
            ))))
            for edge in connections
        ):
            continue
        host_pin = f"TOF{index}_XSHUT"
        host_interface = _ensure_discrete_interface(
            host,
            pin=host_pin,
            name=f"Range sensor {index} shutdown output",
            direction="output",
            interface_role="control_output",
            interface_kind="control",
            signal_roles=["ENABLE", "XSHUT"],
        )
        host_interface["protocol"] = "gpio"
        target_interface = _ensure_discrete_interface(
            target,
            pin="XSHUT",
            name="XSHUT",
            direction="input",
            interface_role="control_input",
            interface_kind="control",
            signal_roles=["ENABLE", "XSHUT"],
        )
        target_interface["protocol"] = "gpio"
        edge_id = _unique_connection_id(f"{host_id}_to_{target_id}_xshut", used_ids)
        connections.append(_make_signal_edge(
            architecture,
            edge_id=edge_id,
            source_component=host,
            target_component=target,
            source_interface=host_interface,
            target_interface=target_interface,
            source_pin=host_pin,
            target_pin="XSHUT",
            label=f"{target_id.upper()}_XSHUT",
            protocol="gpio",
            signal_roles=["ENABLE", "XSHUT"],
            classification="control",
            direction="source_to_target",
            bus_id="",
            rule="REPAIR.REQUIRED_I2C_XSHUT",
            reason="Added a distinct logical shutdown/address-assignment control for a required same-bus I2C range sensor.",
        ))

    architecture["connections"] = connections
    if xshut_targets:
        requirement_id = "verify_i2c_sensor_xshut_pin_mapping"
        if not any(
            str(item.get("id") or "") == requirement_id
            for item in architecture.get("validation_requirements") or []
            if isinstance(item, Mapping)
        ):
            architecture.setdefault("validation_requirements", []).append({
                "id": requirement_id,
                "requirement": "Verify physical MCU pin assignments and startup sequencing for each generated I2C sensor XSHUT line.",
                "status": "needs_datasheet",
                "reason": "The logical topology is complete; exact controller header/package pins and sensor address sequence remain implementation evidence.",
                "related_component_ids": [host_id, *[str(item.get("id") or "") for item in xshut_targets]],
                "related_material_ids": [],
            })


def _motor_corner_token(component: Mapping[str, Any], index: int) -> str:
    text = token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "role", "description",
    )))
    patterns = (
        (r"\b(?:left[ -]?front|front[ -]?left|lf)\b", "LF"),
        (r"\b(?:left[ -]?rear|rear[ -]?left|lr)\b", "LR"),
        (r"\b(?:right[ -]?front|front[ -]?right|rf)\b", "RF"),
        (r"\b(?:right[ -]?rear|rear[ -]?right|rr)\b", "RR"),
    )
    for pattern, value in patterns:
        if re.search(pattern, text):
            return value
    return f"M{index}"



def _standalone_encoder_instances(
    architecture: Mapping[str, Any],
    component: Mapping[str, Any],
) -> int:
    values: List[Any] = [
        component.get("quantity"), component.get("required_quantity"),
        component.get("instance_count"), component.get("count"),
    ]
    component_keys = {
        str(component.get(key) or "")
        for key in ("id", "part_id", "bom_part_id", "source_material_id")
        if component.get(key)
    }
    for material in architecture.get("materials") or []:
        if not isinstance(material, Mapping):
            continue
        material_keys = {
            str(material.get(key) or "")
            for key in ("id", "part_id", "bom_part_id")
            if material.get(key)
        }
        if component_keys & material_keys:
            values.extend([material.get("quantity"), material.get("required_quantity"), material.get("count")])
    for value in values:
        try:
            count = int(value)
        except (TypeError, ValueError):
            continue
        if count > 0:
            return max(1, min(count, 16))
    identity = token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "role", "description",
    )))
    return 2 if re.search(r"\b(?:wheel encoders|left and right encoders|encoder pair|dual encoders)\b", identity) else 1


def _preferred_encoder_controller(
    components: Mapping[str, MutableMapping[str, Any]],
) -> Optional[MutableMapping[str, Any]]:
    ranked: List[Tuple[int, str, MutableMapping[str, Any]]] = []
    for component_id, component in components.items():
        if not _required_live_component(component):
            continue
        caps = _effective_capabilities(component)
        if not caps & {"controller", "protocol_host", "communication_controller"}:
            continue
        if caps & {"driver", "actuator", "power_conversion", "provides_power"}:
            continue
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
        )))
        score = 0
        if re.search(r"\b(?:real[ -]?time|motion|motor|safety)\s+(?:controller|mcu|processor)\b", identity):
            score += 40
        if re.search(r"\b(?:stm32|mcu|microcontroller|rp2040|esp32|teensy|arduino)\b", identity):
            score += 25
        if any(
            isinstance(interface, Mapping)
            and re.search(r"\b(?:encoder|quadrature|timer capture|input capture)\b", token(" ".join(
                str(interface.get(key) or "") for key in ("id", "name", "pin", "label", "protocol")
            )))
            for interface in component.get("typed_interfaces") or []
        ):
            score += 20
        ranked.append((-score, component_id, component))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1]))
    return ranked[0][2]


def repair_standalone_encoder_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Compile orphan incremental/absolute encoder modules into full contracts.

    Standalone wheel/shaft encoders are sensors, not motor-internal terminals.
    Every required instance receives an explicit controller feedback path and a
    power/reference obligation. Exact timer pins, supply level, pull-ups, edge
    conditioning, and mechanical coupling remain verification items.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    controller = _preferred_encoder_controller(components)
    if controller is None:
        return
    controller_id = str(controller.get("id") or "")
    connections: List[MutableMapping[str, Any]] = [
        item for item in architecture.get("connections") or []
        if isinstance(item, MutableMapping)
    ]
    used_ids = {str(item.get("id") or "") for item in connections}
    changed_ids: List[str] = []

    for encoder_id, encoder in components.items():
        if encoder is controller or not _required_live_component(encoder):
            continue
        identity = token(" ".join(str(encoder.get(key) or "") for key in (
            "id", "label", "name", "exact_part", "type", "category", "role", "description", "interfaces", "pins",
        )))
        caps = _effective_capabilities(encoder)
        encoder_identity = bool(re.search(
            r"\b(?:incremental|quadrature|absolute|rotary|linear|wheel|shaft|position)?\s*encoders?\b|"
            r"\b(?:resolver|hall quadrature sensor)\b",
            identity,
        ))
        if not encoder_identity:
            continue
        # A motor with internal encoder terminals is handled by the existing
        # actuator feedback compiler, not by this standalone sensor pass.
        if caps & {"actuator", "inductive_load", "driver"} or (
            re.search(r"\b(?:motor|gearmotor|servo motor)\b", identity)
            and not re.search(r"\b(?:encoder kit|encoder module|separate encoder|external encoder)\b", identity)
        ):
            continue

        canonical_caps = set(encoder.get("capabilities") or [])
        canonical_caps.update({"sensor", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"})
        canonical_caps.difference_update({"provides_power", "driver", "actuator", "inductive_load"})
        encoder["capabilities"] = sorted(canonical_caps)
        encoder["normalized_category"] = "sensor"
        encoder.setdefault("power_requirements", {}).update({
            "requires_positive_supply": True,
            "requires_return": True,
        })

        explicit_voltages: Set[float] = set()
        explicit_voltages.update(_voltage_candidates_from_value(encoder.get("voltage")))
        explicit_voltages.update(_voltage_candidates_from_value(encoder.get("power_requirements")))
        for interface in encoder.get("typed_interfaces") or []:
            if isinstance(interface, Mapping):
                explicit_voltages.update(_voltage_candidates_from_value(interface.get("voltage_domain")))
                explicit_voltages.update(_declared_voltage_values(interface.get("name"), interface.get("pin")))
        low_voltage_values = sorted(value for value in explicit_voltages if 1.0 <= value <= 12.0)
        supply_voltage = low_voltage_values[0] if len(low_voltage_values) == 1 else 5.0
        supply = _ensure_discrete_interface(
            encoder,
            pin="VCC",
            name="Encoder logic supply",
            direction="input",
            interface_role="source_input",
            interface_kind="power_input",
            signal_roles=["POSITIVE", "ENCODER_SUPPLY"],
            current_role="sink",
        )
        supply["voltage_domain"] = {
            "min_v": round(supply_voltage * 0.95, 3),
            "nominal_v": supply_voltage,
            "max_v": round(supply_voltage * 1.05, 3),
            "rail": "encoder_logic_provisional" if not low_voltage_values else "encoder_logic_declared",
        }
        supply["verification_status"] = "requires_confirmation"
        ground = _ensure_discrete_interface(
            encoder,
            pin="GND",
            name="Encoder logic return",
            direction="input",
            interface_role="ground_reference",
            interface_kind="ground",
            signal_roles=["GROUND", "ENCODER_RETURN"],
            current_role="return",
        )
        ground["voltage_domain"] = 0.0

        count = _standalone_encoder_instances(architecture, encoder)
        for instance in range(1, count + 1):
            station = f"{instance}" if count > 1 else ""
            bus_id = f"encoder_{slug(encoder_id)}_{instance}"
            for phase in ("A", "B"):
                encoder_pin = f"ENC_{station + '_' if station else ''}{phase}".replace("__", "_")
                controller_pin = f"ENC_{slug(encoder_id).upper()}_{instance}_{phase}"
                source_interface = _ensure_discrete_interface(
                    encoder,
                    pin=encoder_pin,
                    name=f"Encoder {instance} channel {phase}" if count > 1 else f"Encoder channel {phase}",
                    direction="output",
                    interface_role="data_output",
                    interface_kind="data",
                    signal_roles=[f"ENCODER_{phase}", "QUADRATURE"],
                )
                source_interface.update({"protocol": "encoder", "kind": "data", "family": "data"})
                target_interface = _ensure_discrete_interface(
                    controller,
                    pin=controller_pin,
                    name=f"{encoder.get('label') or encoder_id} {instance} channel {phase}",
                    direction="input",
                    interface_role="data_input",
                    interface_kind="data",
                    signal_roles=[f"ENCODER_{phase}", "QUADRATURE"],
                )
                target_interface.update({"protocol": "encoder", "kind": "data", "family": "data"})
                already = any(
                    encoder_id in {
                        _connection_endpoint_id(edge, source=True),
                        _connection_endpoint_id(edge, source=False),
                    }
                    and str(source_interface.get("id") or "") in {
                        str(edge.get("source_interface_id") or edge.get("from_interface_id") or ""),
                        str(edge.get("target_interface_id") or edge.get("to_interface_id") or ""),
                    }
                    for edge in connections
                )
                if already:
                    continue
                edge_id = _unique_connection_id(f"{encoder_id}_to_{controller_id}_{instance}_{phase.lower()}", used_ids)
                connections.append(_make_signal_edge(
                    architecture,
                    edge_id=edge_id,
                    source_component=encoder,
                    target_component=controller,
                    source_interface=source_interface,
                    target_interface=target_interface,
                    source_pin=encoder_pin,
                    target_pin=controller_pin,
                    label=f"{slug(encoder_id).upper()}_{instance}_{phase}",
                    protocol="encoder",
                    signal_roles=[f"ENCODER_{phase}", "QUADRATURE"],
                    classification="data",
                    direction="source_to_target",
                    bus_id=bus_id,
                    rule="REPAIR.STANDALONE_ENCODER_CONTRACT",
                    reason="Connected the required standalone encoder channel to a provisional logical capture endpoint on the preferred real-time controller.",
                    confidence=0.88,
                ))
        changed_ids.append(encoder_id)
        _append_repair(architecture, None, repair_record(
            "REPAIR.STANDALONE_ENCODER_CONTRACT",
            "component",
            encoder_id,
            "integration_contract",
            None,
            f"{count} encoder instance(s): supply, return, A/B capture",
            0.88,
            True,
        ))

    architecture["connections"] = connections
    if changed_ids:
        requirement_id = "verify_standalone_encoder_contracts"
        if not any(
            isinstance(item, Mapping) and str(item.get("id") or "") == requirement_id
            for item in architecture.get("validation_requirements") or []
        ):
            architecture.setdefault("validation_requirements", []).append({
                "id": requirement_id,
                "requirement": "Verify standalone encoder supply voltage, output electrical type, pull-ups/conditioning, timer-pin mapping, counts per revolution, direction convention, and mechanical coupling to each measured shaft or wheel.",
                "status": "needs_datasheet",
                "reason": "The canonical electrical topology is complete; exact part and implementation evidence remain unresolved.",
                "related_component_ids": [controller_id, *changed_ids],
                "related_material_ids": [],
            })

def repair_required_encoder_feedback_paths(architecture: MutableMapping[str, Any]) -> None:
    """Complete explicit quadrature-encoder terminals on required drive motors.

    The repair never guesses a package pin.  It creates logical ENC_<corner>_A
    and ENC_<corner>_B controller endpoints, powers the already-declared encoder
    electronics from the single compatible low-voltage rail, and leaves exact
    timer/header allocation plus encoder voltage as verification work.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}
    controllers = [
        component for component in components.values()
        if _required_live_component(component)
        and set(component.get("capabilities") or infer_capabilities(component)) & {"controller", "protocol_host"}
        and re.search(r"\b(?:stm32|microcontroller|mcu|real[ -]?time controller|rover controller)\b", token(" ".join(
            str(component.get(key) or "") for key in ("id", "label", "name", "role")
        )))
    ]
    if len(controllers) != 1:
        return
    controller = controllers[0]
    controller_id = str(controller.get("id") or "")
    motors: List[MutableMapping[str, Any]] = []
    for component in components.values():
        if not _required_live_component(component):
            continue
        caps = set(component.get("capabilities") or infer_capabilities(component))
        if not caps & {"actuator", "inductive_load"}:
            continue
        if (
            _interface_named(component, r"\benc(?:oder)?[ _-]?a\b") is not None
            and _interface_named(component, r"\benc(?:oder)?[ _-]?b\b") is not None
            and _interface_named(component, r"\benc(?:oder)?[ _-]?(?:vcc|v\+|supply)\b") is not None
            and _interface_named(component, r"\benc(?:oder)?[ _-]?(?:gnd|ground|return)\b") is not None
        ):
            motors.append(component)
    if not motors:
        return

    sources = _power_output_candidates(components, connections, 3.3)
    if len(sources) != 1:
        return
    source_component, source_interface = sources[0]
    source_ground = _preferred_output_return_interface(source_component)
    if source_ground is None:
        return

    def endpoint_connected(component_id: str, interface_id: str, roles: Set[str]) -> bool:
        for edge in connections:
            if component_id not in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }:
                continue
            if interface_id and interface_id in {
                str(edge.get("source_interface_id") or edge.get("from_interface_id") or ""),
                str(edge.get("target_interface_id") or edge.get("to_interface_id") or ""),
            }:
                classification = slug(edge.get("classification") or edge.get("connection_kind"), "")
                encoder_signal_roles = {"ENCODER_A", "ENCODER_B", "QUADRATURE"}
                if roles & encoder_signal_roles and classification not in {"data", "control", "signal"}:
                    # A stale endpoint resolver can attach a chassis mount or
                    # motor phase edge to ENC_A.  That must not suppress the
                    # real electrical feedback conductor.
                    pass
                else:
                    return True
            edge_roles = {str(value or "").upper() for value in edge.get("signal_roles") or []}
            if edge_roles & roles:
                return True
        return False

    for index, motor in enumerate(motors, start=1):
        motor_id = str(motor.get("id") or "")
        corner = _motor_corner_token(motor, index)
        enc_v = _ensure_discrete_interface(
            motor,
            pin="ENC_VCC",
            name="Encoder electronics supply",
            direction="input",
            interface_role="source_input",
            interface_kind="power_input",
            signal_roles=["POSITIVE", "ENCODER_SUPPLY"],
            current_role="sink",
        )
        enc_v["voltage_domain"] = {
            "min_v": 3.3,
            "nominal_v": 3.3,
            "max_v": 5.0,
            "rail": "encoder_auxiliary_unverified",
        }
        enc_gnd = _ensure_discrete_interface(
            motor,
            pin="ENC_GND",
            name="Encoder electronics return",
            direction="input",
            interface_role="ground_reference",
            interface_kind="ground",
            signal_roles=["GROUND", "ENCODER_RETURN"],
            current_role="return",
        )
        if not endpoint_connected(motor_id, str(enc_v.get("id") or ""), {"ENCODER_SUPPLY"}):
            edge_id = _unique_connection_id(f"{source_component.get('id')}_to_{motor_id}_encoder_supply", used_ids)
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=source_component,
                target_component=motor,
                ground=False,
                source_interface_id=str(source_interface.get("id") or ""),
                target_interface_id=str(enc_v.get("id") or ""),
                source_pin=str(source_interface.get("pin") or source_interface.get("name") or "3V3"),
                target_pin="ENC_VCC",
                rule="REPAIR.REQUIRED_ENCODER_POWER",
                reason="Powered the explicitly declared encoder electronics from the graph's single compatible low-voltage rail.",
                confidence=0.9,
            )
            edge.update({
                "label": "3V3_ENCODER",
                "net_id": "rail_3v3_encoder",
                "signal_roles": ["POSITIVE", "ENCODER_SUPPLY"],
                "compatibility_status": "unverified",
            })
            connections.append(edge)
        if not endpoint_connected(motor_id, str(enc_gnd.get("id") or ""), {"ENCODER_RETURN"}):
            edge_id = _unique_connection_id(f"{source_component.get('id')}_to_{motor_id}_encoder_return", used_ids)
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=source_component,
                target_component=motor,
                ground=True,
                source_interface_id=str(source_ground.get("id") or ""),
                target_interface_id=str(enc_gnd.get("id") or ""),
                source_pin=str(source_ground.get("pin") or source_ground.get("name") or "GND"),
                target_pin="ENC_GND",
                rule="REPAIR.REQUIRED_ENCODER_RETURN",
                reason="Referenced the encoder electronics to the same grounded low-voltage rail as the controller.",
                confidence=0.95,
            )
            edge["signal_roles"] = ["GROUND", "ENCODER_RETURN"]
            connections.append(edge)

        for phase in ("A", "B"):
            motor_interface = _ensure_discrete_interface(
                motor,
                pin=f"ENC_{phase}",
                name=f"Encoder channel {phase}",
                direction="output",
                interface_role="data_output",
                interface_kind="data",
                signal_roles=[f"ENCODER_{phase}", "QUADRATURE"],
            )
            motor_interface.update({"protocol": "encoder", "kind": "data", "family": "data"})
            controller_pin = f"ENC_{corner}_{phase}"
            controller_interface = _ensure_discrete_interface(
                controller,
                pin=controller_pin,
                name=f"{corner} encoder channel {phase}",
                direction="input",
                interface_role="data_input",
                interface_kind="data",
                signal_roles=[f"ENCODER_{phase}", "QUADRATURE"],
            )
            controller_interface.update({"protocol": "encoder", "kind": "data", "family": "data"})
            if endpoint_connected(motor_id, str(motor_interface.get("id") or ""), {f"ENCODER_{phase}"}):
                continue
            edge_id = _unique_connection_id(f"{motor_id}_to_{controller_id}_enc_{phase.lower()}", used_ids)
            connections.append(_make_signal_edge(
                architecture,
                edge_id=edge_id,
                source_component=motor,
                target_component=controller,
                source_interface=motor_interface,
                target_interface=controller_interface,
                source_pin=f"ENC_{phase}",
                target_pin=controller_pin,
                label=f"ENC_{corner}_{phase}",
                protocol="encoder",
                signal_roles=[f"ENCODER_{phase}", "QUADRATURE"],
                classification="data",
                direction="source_to_target",
                bus_id=f"encoder_{corner.lower()}",
                rule="REPAIR.REQUIRED_ENCODER_FEEDBACK",
                reason="Connected an explicit quadrature encoder channel to a logical controller capture endpoint.",
                confidence=0.9,
            ))

    architecture["connections"] = connections
    requirement_id = "verify_encoder_voltage_and_timer_pin_mapping"
    if not any(
        str(item.get("id") or "") == requirement_id
        for item in architecture.get("validation_requirements") or []
        if isinstance(item, Mapping)
    ):
        architecture.setdefault("validation_requirements", []).append({
            "id": requirement_id,
            "requirement": "Confirm encoder supply/output levels and map each logical A/B channel to documented controller timer pins.",
            "status": "needs_datasheet",
            "reason": "The encoder topology is complete, while exact motor electronics and MCU header allocation remain procurement/implementation evidence.",
            "related_component_ids": [controller_id, *[str(item.get("id") or "") for item in motors]],
            "related_material_ids": [],
        })


def repair_watchdog_relay_common_supply(architecture: MutableMapping[str, Any]) -> None:
    """Feed a watchdog relay COM from the same protected rail as its VIN.

    A very common generated safety chain wires RELAY_NO -> E-stop -> contactor
    coil but forgets RELAY_COM.  The relay operating VIN edge is already explicit
    evidence of the intended protected safety domain, so duplicating that source
    onto the dry-contact common is a bounded topology completion rather than a
    new design choice.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}
    for component_id, component in components.items():
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "role", "description", "part_id",
        )))
        if not re.search(r"\bwatchdog\b", identity):
            continue
        relay_com = _interface_named(component, r"\brelay[ _-]?com\b", r"\bcontact[ _-]?com\b")
        relay_no = _interface_named(component, r"\brelay[ _-]?no\b", r"\bcontact[ _-]?no\b")
        if relay_com is None or relay_no is None:
            continue
        no_connected = any(
            str(relay_no.get("id") or "") in {
                str(edge.get("source_interface_id") or edge.get("from_interface_id") or ""),
                str(edge.get("target_interface_id") or edge.get("to_interface_id") or ""),
            }
            or (
                component_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}
                and re.search(r"\brelay[ _-]?no\b", token(" ".join(str(edge.get(key) or "") for key in (
                    "source_pin", "target_pin", "from_pin", "to_pin",
                ))))
            )
            for edge in connections
        )
        com_connected = any(
            str(relay_com.get("id") or "") in {
                str(edge.get("source_interface_id") or edge.get("from_interface_id") or ""),
                str(edge.get("target_interface_id") or edge.get("to_interface_id") or ""),
            }
            or (
                component_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}
                and re.search(r"\brelay[ _-]?com\b", token(" ".join(str(edge.get(key) or "") for key in (
                    "source_pin", "target_pin", "from_pin", "to_pin",
                ))))
            )
            for edge in connections
        )
        if not no_connected or com_connected:
            continue
        vin_edges = [
            edge for edge in connections
            if _connection_endpoint_id(edge, source=False) == component_id
            and _edge_has_power_conductor(edge, "positive")
            and not re.search(r"\brelay[ _-]?(?:com|no|nc)\b", token(" ".join(str(edge.get(key) or "") for key in (
                "target_pin", "to_pin", "label", "interface",
            ))))
        ]
        if len(vin_edges) != 1:
            continue
        vin_edge = vin_edges[0]
        source_id = _connection_endpoint_id(vin_edge, source=True)
        source_component = components.get(source_id)
        if source_component is None:
            continue
        relay_com = _ensure_discrete_interface(
            component,
            pin="RELAY_COM",
            name="Watchdog relay common",
            direction="input",
            interface_role="switched_source_input",
            interface_kind="power_input",
            signal_roles=["POSITIVE", "SWITCHED_SOURCE"],
            current_role="through",
        )
        edge_id = _unique_connection_id(f"{source_id}_to_{component_id}_relay_common", used_ids)
        edge = _make_power_edge(
            architecture,
            edge_id=edge_id,
            source_component=source_component,
            target_component=component,
            ground=False,
            source_interface_id=str(vin_edge.get("source_interface_id") or vin_edge.get("from_interface_id") or ""),
            target_interface_id=str(relay_com.get("id") or ""),
            source_pin=str(vin_edge.get("source_pin") or vin_edge.get("from_pin") or "SAFETY_OUT"),
            target_pin="RELAY_COM",
            rule="REPAIR.WATCHDOG_RELAY_COMMON_SUPPLY",
            reason="Completed the explicit normally-deenergized watchdog relay contact path from the same protected safety rail that powers the watchdog.",
            confidence=0.95,
        )
        edge.update({
            "label": str(vin_edge.get("label") or "24V_SAFETY_FUSED"),
            "net_id": str(vin_edge.get("net_id") or "rail_24v_safety_fused"),
            "compatibility_status": "unverified",
            "signal_roles": ["POSITIVE", "SWITCHED_SOURCE"],
        })
        connections.append(edge)
    architecture["connections"] = connections


def _declared_voltage_values(*values: Any) -> Set[float]:
    """Extract numeric, ordinary, and rail-style voltages.

    Typed interfaces commonly store ``voltage_domain`` as a float or as a
    ``{min_v, nominal_v, max_v}`` mapping.  The previous text-only parser ignored
    those authoritative values unless a literal ``V`` suffix happened to be
    present, which made a repaired 3.3 V regulator invisible to later fanout.
    """
    output: Set[float] = set()
    text_values: List[str] = []
    for value in values:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            output.add(float(value))
            continue
        if isinstance(value, Mapping):
            for key in ("nominal_v", "min_v", "max_v", "voltage_v", "value"):
                candidate = value.get(key)
                if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                    output.add(float(candidate))
            text_values.append(str(value.get("rail") or value.get("label") or ""))
            continue
        text_values.append(str(value or ""))
    text = token(" ".join(text_values))
    for match in re.finditer(r"(?<![a-z0-9])([0-9]+(?:\.[0-9]+)?)\s*v(?![a-z0-9])", text):
        output.add(float(match.group(1)))
    for match in re.finditer(r"(?<![a-z0-9])([0-9]+)v([0-9]+)(?![a-z0-9])", text):
        output.add(float(f"{match.group(1)}.{match.group(2)}"))
    return output


def _interface_voltage_values(
    component: Mapping[str, Any],
    interface: Mapping[str, Any],
) -> Set[float]:
    """Return explicit voltage values for one component-owned interface.

    Interface metadata is intentionally considered before broad component text.
    A controller that says ``5 V input, 3.3 V GPIO`` must not make its 5 V input
    look like a 3.3 V source merely because both numbers occur on the component.
    """
    values = _declared_voltage_values(
        interface.get("voltage_domain"),
        interface.get("voltage"),
        interface.get("name"),
        interface.get("label"),
        interface.get("pin"),
    )
    if values:
        return values
    fallback = _declared_voltage_values(component.get("voltage"))
    # A converter description such as ``24 V in, 5 V out`` contains two
    # domains.  An unlabeled generic POWER interface cannot safely inherit one
    # of them.  Only a single-domain component may use the component-level
    # fallback.
    return fallback if len(fallback) == 1 else set()


def _owned_endpoint_interface(
    component: Mapping[str, Any],
    connection: Mapping[str, Any],
    *,
    source: bool,
) -> Optional[Mapping[str, Any]]:
    requested = {
        str(connection.get("source_interface_id" if source else "target_interface_id") or ""),
        str(connection.get("from_interface_id" if source else "to_interface_id") or ""),
    }
    requested.discard("")
    if not requested:
        return None
    for interface in component.get("typed_interfaces") or []:
        if isinstance(interface, Mapping) and str(interface.get("id") or "") in requested:
            return interface
    return None


def _explicit_interface_voltage_interval(
    component: Mapping[str, Any],
    interface: Mapping[str, Any],
) -> Optional[Tuple[float, float]]:
    """Return one explicit terminal voltage interval without mixing domains."""
    domain = interface.get("voltage_domain")
    values: List[float] = []
    if isinstance(domain, Mapping):
        for key in ("min_v", "nominal_v", "max_v", "voltage_v", "value"):
            candidate = domain.get(key)
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                values.append(float(candidate))
    elif isinstance(domain, (int, float)) and not isinstance(domain, bool):
        values.append(float(domain))
    if not values:
        values = sorted(_declared_voltage_values(
            interface.get("voltage"),
            interface.get("nominal_voltage"),
            interface.get("name"),
            interface.get("label"),
            interface.get("pin"),
        ))
    if not values:
        fallback = sorted(_declared_voltage_values(component.get("voltage")))
        if len(fallback) == 1:
            values = fallback
    if not values:
        return None
    return min(values), max(values)


def repair_miswired_low_voltage_power_domains(architecture: MutableMapping[str, Any]) -> None:
    """Remove a provably wrong low-voltage feed so the power compiler can rebind it.

    A generated graph often wires a 5 V logic output directly to a terminal that
    explicitly accepts only 3.3 V.  Leaving that edge in place prevents the
    ordinary missing-supply compiler from inserting or selecting the correct
    rail.  This pass removes only an explicit, non-overlapping low-voltage
    source/input pair.  The later power-domain compiler then selects one unique
    compatible source or creates the bounded 5 V -> 3.3 V regulator contract.
    Ambiguous or high-energy domains remain untouched and therefore blocked.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    kept: List[MutableMapping[str, Any]] = []
    rejected = architecture.setdefault("rejected_generated_connections", [])
    if not isinstance(rejected, list):
        rejected = []
        architecture["rejected_generated_connections"] = rejected

    for connection in connections:
        if not _operating_supply_positive_edge(connection):
            kept.append(connection)
            continue
        source_id = _connection_endpoint_id(connection, source=True)
        target_id = _connection_endpoint_id(connection, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            kept.append(connection)
            continue
        source_interface = _owned_endpoint_interface(source, connection, source=True)
        target_interface = _owned_endpoint_interface(target, connection, source=False)
        if not source_interface or not target_interface:
            kept.append(connection)
            continue
        if token(source_interface.get("interface_kind")) != "power source" or token(target_interface.get("interface_kind")) not in {"power input", "power"}:
            kept.append(connection)
            continue
        source_interval = _explicit_interface_voltage_interval(source, source_interface)
        target_interval = _explicit_interface_voltage_interval(target, target_interface)
        if source_interval is None or target_interval is None:
            kept.append(connection)
            continue
        source_low, source_high = source_interval
        target_low, target_high = target_interval
        tolerance = max(0.15, min(max(source_high, target_high), 12.0) * 0.04)
        overlaps = not (
            source_high + tolerance < target_low
            or target_high + tolerance < source_low
        )
        if overlaps or max(source_high, target_high) > 12.0 or min(source_low, target_low) < 0.5:
            kept.append(connection)
            continue
        source_caps = _effective_capabilities(source)
        target_caps = _effective_capabilities(target)
        if "provides_power" not in source_caps:
            kept.append(connection)
            continue
        if target_caps & {"provides_power", "power_conversion", "driver", "actuator", "inductive_load"}:
            kept.append(connection)
            continue
        if not target_caps & {
            "sensor", "protocol_device", "protocol_host", "controller",
            "communication_controller", "physical_transceiver", "rf_transceiver",
            "storage", "display",
        }:
            kept.append(connection)
            continue

        connection_id = str(connection.get("id") or f"{source_id}_to_{target_id}_power")
        reason = (
            f"Removed generated {source_low:g}-{source_high:g} V feed from the explicit "
            f"{target_low:g}-{target_high:g} V input contract so the power-domain compiler can select or synthesize a compatible rail."
        )
        rejected.append({
            "connection_id": connection_id,
            "source_component_id": source_id,
            "target_component_id": target_id,
            "source_voltage_range_v": [source_low, source_high],
            "target_voltage_range_v": [target_low, target_high],
            "rule_id": "REPAIR.MISWIRED_LOW_VOLTAGE_POWER_DOMAIN",
            "reason": reason,
        })
        _append_repair(architecture, connection, repair_record(
            "REPAIR.MISWIRED_LOW_VOLTAGE_POWER_DOMAIN",
            "connection",
            connection_id,
            "power_domain_binding",
            {"source_v": [source_low, source_high], "target_v": [target_low, target_high]},
            "removed_for_compatible_rail_rebind",
            0.99,
            True,
        ))

    architecture["connections"] = kept


def _low_voltage_supply_interface(
    component: Mapping[str, Any],
) -> Optional[Tuple[Mapping[str, Any], float]]:
    """Return one unambiguous <=5.5 V operating input for a logic module."""
    candidates: List[Tuple[Mapping[str, Any], float]] = []
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping):
            continue
        if interface.get("interface_kind") not in {"power_input", "power"}:
            continue
        values = sorted(
            value for value in _interface_voltage_values(component, interface)
            if 1.0 <= value <= 5.5
        )
        if len(values) == 1:
            candidates.append((interface, values[0]))
    if not candidates:
        return None
    distinct = {round(value, 2) for _, value in candidates}
    if len(distinct) != 1:
        return None
    # Prefer a concrete terminal over a generic synthesized interface.
    candidates.sort(key=lambda pair: (
        0 if pair[0].get("pin") else 1,
        str(pair[0].get("id") or ""),
    ))
    return candidates[0]


def _power_output_candidates(
    components: Mapping[str, MutableMapping[str, Any]],
    connections: Sequence[MutableMapping[str, Any]],
    voltage: float,
) -> List[Tuple[MutableMapping[str, Any], Mapping[str, Any]]]:
    """Find one usable output per component for the requested voltage rail.

    Normalization may retain both a semantic ``5V output`` interface and an
    explicit ``VOUT+`` terminal for the same physical rail. Those aliases must
    not make an otherwise unique regulator look ambiguous.
    """
    output: List[Tuple[MutableMapping[str, Any], Mapping[str, Any]]] = []
    for component_id, component in components.items():
        caps = set(component.get("capabilities") or infer_capabilities(component))
        if "provides_power" not in caps:
            continue
        if not _return_roots_for_node(component_id, components, connections):
            continue
        matches: List[Mapping[str, Any]] = []
        for interface in component.get("typed_interfaces") or []:
            if not isinstance(interface, Mapping):
                continue
            if interface.get("interface_kind") != "power_source":
                continue
            values = _interface_voltage_values(component, interface)
            if any(abs(value - voltage) <= 0.15 for value in values):
                matches.append(interface)
        if not matches:
            continue

        def rank(interface: Mapping[str, Any]) -> Tuple[int, int, str]:
            text = token(" ".join(str(interface.get(key) or "") for key in ("pin", "name", "label")))
            explicit_output = bool(re.search(r"\b(?:vout\+?|out\+?|output|[0-9]+v(?:[0-9]+)?\s*output)\b", text))
            physical = bool(interface.get("pin") or interface.get("physical_terminal"))
            return (0 if explicit_output else 1, 0 if physical else 1, str(interface.get("id") or ""))

        output.append((component, sorted(matches, key=rank)[0]))
    return output

def _preferred_output_return_interface(component: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    grounds = [
        interface for interface in component.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and interface.get("interface_kind") == "ground"
    ]
    if not grounds:
        return None

    def rank(interface: Mapping[str, Any]) -> Tuple[int, str]:
        text = token(" ".join(str(interface.get(key) or "") for key in ("name", "label", "pin", "interface_role")))
        if re.search(r"\b(?:vout|out|output)[ -]?(?:-|gnd|return)?\b", text):
            return (0, str(interface.get("id") or ""))
        if re.search(r"\b(?:gnd|ground|return|0v|vss)\b", text):
            return (1, str(interface.get("id") or ""))
        return (2, str(interface.get("id") or ""))

    return sorted(grounds, key=rank)[0]


def _add_inferred_logic_regulator(
    architecture: MutableMapping[str, Any],
    components: MutableMapping[str, MutableMapping[str, Any]],
    connections: List[MutableMapping[str, Any]],
    *,
    upstream_component: MutableMapping[str, Any],
    upstream_interface: Mapping[str, Any],
    output_voltage: float,
    used_ids: Set[str],
) -> Optional[Tuple[MutableMapping[str, Any], Mapping[str, Any], Mapping[str, Any]]]:
    """Add one explicitly assumed low-voltage regulator to close a power tree.

    This is used only for ordinary <=5.5 V logic modules when the architecture
    already contains a single grounded regulated upstream rail but omitted the
    lower rail entirely.  The exact regulator/current rating remains a visible
    verification obligation; the compiler does not pretend a catalog part was
    selected.
    """
    if abs(output_voltage - 3.3) > 0.15:
        return None
    upstream_values = _interface_voltage_values(upstream_component, upstream_interface)
    if not any(abs(value - 5.0) <= 0.15 for value in upstream_values):
        return None
    upstream_ground = _preferred_output_return_interface(upstream_component)
    if upstream_ground is None:
        return None

    component_id = "inferred_3v3_logic_regulator"
    material_id = "inferred_3v3_logic_regulator_material"
    existing = components.get(component_id)
    if existing is not None:
        output_interface = next((
            interface for interface in existing.get("typed_interfaces") or []
            if interface.get("interface_kind") == "power_source"
            and any(abs(value - 3.3) <= 0.15 for value in _interface_voltage_values(existing, interface))
        ), None)
        ground_interface = _preferred_output_return_interface(existing)
        if output_interface and ground_interface:
            return existing, output_interface, ground_interface
        return None

    regulator: MutableMapping[str, Any] = {
        "id": component_id,
        "label": "Assumed 3.3 V logic regulator",
        "name": "Assumed 3.3 V logic regulator",
        "type": "Regulator",
        "category": "Regulator",
        "normalized_category": "regulator",
        "layer": "power",
        "role": "Creates the missing 3.3 V sensor and bus rail from the existing regulated 5 V rail.",
        "description": (
            "Compiler-added conservative assumption. Select a documented 5 V to 3.3 V regulator "
            "whose current and thermal ratings cover the connected logic modules."
        ),
        "part_id": material_id,
        "voltage": "5 V input, 3.3 V output",
        "interfaces": ["VIN", "3V3 output", "GND"],
        "pins": ["VIN", "VOUT", "GND"],
        "quantity": 1,
        "selected_status": "uncertain",
        "verification_status": "unverified",
        "verification_required_fields": [
            "exact_part", "input_voltage_range", "3.3_v_output_current", "thermal_rating",
        ],
        "uncertainty": [{
            "field": "exact_part",
            "issue": "The architecture omitted a required 3.3 V rail; regulator selection and load budget remain unverified.",
            "evidence": "Existing grounded 5 V rail and explicit 3.3 V module inputs.",
        }],
        "typed_interfaces": [
            {
                "id": f"{component_id}_vin",
                "component_id": component_id,
                "name": "VIN",
                "pin": "VIN",
                "interface_kind": "power_input",
                "interface_role": "source_input",
                "kind": "resource",
                "direction": "input",
                "protocol": "",
                "voltage_domain": 5.0,
                "signal_roles": ["POSITIVE"],
                "required": True,
                "optional": False,
                "confidence": 0.9,
                "source_of_truth": "deterministic_power_tree_assumption",
                "verification_status": "unverified",
            },
            {
                "id": f"{component_id}_vout",
                "component_id": component_id,
                "name": "3V3 output",
                "pin": "VOUT",
                "interface_kind": "power_source",
                "interface_role": "regulated_output",
                "kind": "resource",
                "direction": "output",
                "protocol": "",
                "voltage_domain": 3.3,
                "signal_roles": ["POSITIVE"],
                "required": True,
                "optional": False,
                "confidence": 0.9,
                "source_of_truth": "deterministic_power_tree_assumption",
                "verification_status": "unverified",
            },
            {
                "id": f"{component_id}_gnd",
                "component_id": component_id,
                "name": "GND",
                "pin": "GND",
                "interface_kind": "ground",
                "interface_role": "ground_reference",
                "kind": "ground",
                "direction": "passive",
                "protocol": "",
                "voltage_domain": 0.0,
                "signal_roles": ["GROUND"],
                "required": True,
                "optional": False,
                "confidence": 0.95,
                "source_of_truth": "deterministic_power_tree_assumption",
                "verification_status": "unverified",
            },
        ],
    }
    regulator["capabilities"] = infer_capabilities(regulator)
    regulator["power_requirements"] = {
        "requires_positive_supply": True,
        "requires_return": True,
        "self_powered": False,
    }
    architecture.setdefault("components", []).append(regulator)
    components[component_id] = regulator
    if not any(str(material.get("id") or "") == material_id for material in architecture.get("materials") or []):
        architecture.setdefault("materials", []).append({
            "id": material_id,
            "name": "5 V to 3.3 V logic regulator module",
            "category": "Regulator",
            "quantity": 1,
            "required": True,
            "exact_part": (
                "Specification-controlled 5 V to 3.3 V regulator; output current must exceed "
                "the summed connected logic load with engineering margin"
            ),
            "selected_status": "uncertain",
            "why": "Supplies the explicit 3.3 V IMU, I2C multiplexer, and sensor rail.",
            "notes": "Select from datasheet after summing connected load current and thermal margin.",
            "verification_status": "unverified",
        })
    assumption = (
        "A dedicated 5 V to 3.3 V regulator is assumed for low-voltage sensors and bus devices; "
        "its exact part and current budget must be verified before schematic release."
    )
    if assumption not in architecture.setdefault("assumptions", []):
        architecture["assumptions"].append(assumption)
    requirement_id = "verify_inferred_3v3_logic_regulator"
    if not any(str(item.get("id") or "") == requirement_id for item in architecture.get("validation_requirements") or [] if isinstance(item, Mapping)):
        architecture.setdefault("validation_requirements", []).append({
            "id": requirement_id,
            "requirement": "Select and verify the inferred 3.3 V regulator and total connected logic load.",
            "status": "needs_datasheet",
            "reason": "Generation omitted the 3.3 V power tree even though several required modules explicitly use that rail.",
            "related_material_ids": [material_id],
            "related_component_ids": [component_id],
        })

    input_edge_id = _unique_connection_id(f"{upstream_component.get('id')}_to_{component_id}_input", used_ids)
    input_edge = _make_power_edge(
        architecture,
        edge_id=input_edge_id,
        source_component=upstream_component,
        target_component=regulator,
        ground=False,
        source_interface_id=str(upstream_interface.get("id") or ""),
        target_interface_id=f"{component_id}_vin",
        source_pin=str(upstream_interface.get("pin") or upstream_interface.get("name") or "5V"),
        target_pin="VIN",
        rule="REPAIR.SYNTHESIZE_LOW_VOLTAGE_RAIL",
        reason="Derived the omitted 3.3 V logic rail from the graph's single grounded regulated 5 V source.",
        confidence=0.9,
    )
    input_edge.update({
        "label": "5V_LOGIC",
        "net_id": "rail_5v_logic",
        "compatibility_status": "unverified",
    })
    return_edge_id = _unique_connection_id(f"{upstream_component.get('id')}_to_{component_id}_return", used_ids)
    return_edge = _make_power_edge(
        architecture,
        edge_id=return_edge_id,
        source_component=upstream_component,
        target_component=regulator,
        ground=True,
        source_interface_id=str(upstream_ground.get("id") or ""),
        target_interface_id=f"{component_id}_gnd",
        source_pin=str(upstream_ground.get("pin") or upstream_ground.get("name") or "GND"),
        target_pin="GND",
        rule="REPAIR.SYNTHESIZE_LOW_VOLTAGE_RAIL",
        reason="Referenced the inferred 3.3 V regulator to the same real return domain as its 5 V input source.",
        confidence=0.95,
    )
    connections.extend([input_edge, return_edge])
    return regulator, regulator["typed_interfaces"][1], regulator["typed_interfaces"][2]



def _add_provisional_auxiliary_regulator(
    architecture: MutableMapping[str, Any],
    components: MutableMapping[str, MutableMapping[str, Any]],
    connections: List[MutableMapping[str, Any]],
    *,
    output_voltage: float,
    used_ids: Set[str],
) -> Optional[Tuple[MutableMapping[str, Any], Mapping[str, Any], Mapping[str, Any]]]:
    """Create a specification-controlled auxiliary rail from one real source.

    This is a topology obligation, not a supplier-part claim. It is used only
    when a low-voltage live module already has a required data/control role and
    the graph has one unambiguous operating source but omitted the converter.
    """
    regulator_id = f"provisional_{str(output_voltage).replace('.', 'v')}_auxiliary_regulator"
    existing = components.get(regulator_id)
    if existing is not None:
        outputs = _power_interfaces(existing, source=True)
        ground = _preferred_output_return_interface(existing)
        if outputs and ground is not None:
            return existing, outputs[0], ground

    sources = [item for item in components.values() if _real_operating_source(item)]
    if len(sources) != 1:
        return None
    source = sources[0]
    source_outputs = _power_interfaces(source, source=True)
    source_positive = source_outputs[0] if source_outputs else _ensure_discrete_interface(
        source,
        pin="SOURCE+",
        name="Operating source positive",
        direction="output",
        interface_role="regulated_output",
        interface_kind="power_source",
        signal_roles=["POSITIVE"],
        current_role="source",
    )
    source_ground = _operating_input_ground(source) or _ensure_discrete_interface(
        source,
        pin="SOURCE-",
        name="Operating source return",
        direction="passive",
        interface_role="ground_reference",
        interface_kind="ground",
        signal_roles=["GROUND"],
        current_role="return",
    )
    source_ground["voltage_domain"] = 0.0

    regulator: MutableMapping[str, Any] = {
        "id": regulator_id,
        "part_id": regulator_id,
        "label": f"Provisional {output_voltage:g} V auxiliary regulator",
        "name": f"Provisional {output_voltage:g} V auxiliary regulator",
        "type": "Power Converter",
        "category": "Power Converter",
        "normalized_category": "regulator",
        "layer": "power",
        "role": f"Specification-controlled conversion stage for required {output_voltage:g} V electronics.",
        "capabilities": ["consumes_power", "provides_power", "power_conversion", "requires_positive_supply", "requires_return"],
        "pins": [],
        "interfaces": [],
        "typed_interfaces": [],
        "verification_status": "requires_confirmation",
        "provisional_selection": True,
        "selected_status": "provisional",
        "power_requirements": {"requires_positive_supply": True, "requires_return": True},
        "assumptions": [
            "Select a regulator whose input range, current rating, transient response, efficiency, protection, and thermal design satisfy every attached load."
        ],
    }
    vin = _ensure_discrete_interface(
        regulator,
        pin="VIN",
        name="Auxiliary regulator input",
        direction="input",
        interface_role="source_input",
        interface_kind="power_input",
        signal_roles=["POSITIVE"],
        current_role="sink",
    )
    gnd_in = _ensure_discrete_interface(
        regulator,
        pin="GND_IN",
        name="Auxiliary regulator input return",
        direction="input",
        interface_role="ground_reference",
        interface_kind="ground",
        signal_roles=["GROUND"],
        current_role="return",
    )
    vout = _ensure_discrete_interface(
        regulator,
        pin="VOUT",
        name=f"{output_voltage:g} V auxiliary output",
        direction="output",
        interface_role="regulated_output",
        interface_kind="power_source",
        signal_roles=["POSITIVE"],
        current_role="source",
    )
    gnd_out = _ensure_discrete_interface(
        regulator,
        pin="GND_OUT",
        name="Auxiliary regulator output return",
        direction="passive",
        interface_role="ground_reference",
        interface_kind="ground",
        signal_roles=["GROUND"],
        current_role="return",
    )
    vout["voltage_domain"] = {
        "min_v": round(output_voltage * 0.97, 3),
        "nominal_v": output_voltage,
        "max_v": round(output_voltage * 1.03, 3),
        "rail": f"provisional_{str(output_voltage).replace('.', 'v')}_aux",
    }
    gnd_in["voltage_domain"] = 0.0
    gnd_out["voltage_domain"] = 0.0
    components[regulator_id] = regulator
    architecture.setdefault("components", []).append(regulator)

    pos_id = _unique_connection_id(f"{source.get('id')}_to_{regulator_id}_vin", used_ids)
    pos = _make_power_edge(
        architecture,
        edge_id=pos_id,
        source_component=source,
        target_component=regulator,
        ground=False,
        source_interface_id=str(source_positive.get("id") or ""),
        target_interface_id=str(vin.get("id") or ""),
        source_pin=str(source_positive.get("pin") or source_positive.get("name") or "SOURCE+"),
        target_pin="VIN",
        rule="REPAIR.PROVISIONAL_AUXILIARY_RAIL",
        reason=f"Created a provisional conversion obligation for the required {output_voltage:g} V electronics rail.",
        confidence=0.82,
    )
    pos.update({"compatibility_status": "unverified", "verification_status": "requires_confirmation"})
    ret_id = _unique_connection_id(f"{source.get('id')}_to_{regulator_id}_return", used_ids)
    ret = _make_power_edge(
        architecture,
        edge_id=ret_id,
        source_component=source,
        target_component=regulator,
        ground=True,
        source_interface_id=str(source_ground.get("id") or ""),
        target_interface_id=str(gnd_in.get("id") or ""),
        source_pin=str(source_ground.get("pin") or source_ground.get("name") or "SOURCE-"),
        target_pin="GND_IN",
        rule="REPAIR.PROVISIONAL_AUXILIARY_RAIL",
        reason="Referenced the provisional auxiliary rail to the operating-source return.",
        confidence=0.88,
    )
    ret.update({"compatibility_status": "unverified", "verification_status": "requires_confirmation"})
    connections.extend([pos, ret])

    material_id = regulator_id
    if not any(
        isinstance(item, Mapping) and str(item.get("id") or "") == material_id
        for item in architecture.get("materials") or []
    ):
        architecture.setdefault("materials", []).append({
            "id": material_id,
            "name": regulator["name"],
            "type": "Power Converter",
            "category": "Power Converter",
            "required": True,
            "selected_status": "provisional",
            "exact_part": "",
            "why": regulator["role"],
            "voltage": f"{output_voltage:g} V output",
        })
    requirement_id = f"select_verify_{regulator_id}"
    if not any(
        isinstance(item, Mapping) and str(item.get("id") or "") == requirement_id
        for item in architecture.get("validation_requirements") or []
    ):
        architecture.setdefault("validation_requirements", []).append({
            "id": requirement_id,
            "requirement": f"Select and verify the {output_voltage:g} V auxiliary regulator, protection, current capacity, and thermal margin.",
            "status": "needs_component_selection",
            "reason": "The required rail topology was missing from the generated graph.",
            "related_component_ids": [str(source.get("id") or ""), regulator_id],
            "related_material_ids": [material_id],
        })
    _append_repair(architecture, None, repair_record(
        "REPAIR.PROVISIONAL_AUXILIARY_RAIL",
        "component",
        regulator_id,
        "selection",
        None,
        f"{output_voltage:g} V specification-controlled converter",
        0.82,
        True,
    ))
    return regulator, vout, gnd_out

def repair_missing_low_voltage_module_supplies(architecture: MutableMapping[str, Any]) -> None:
    """Complete routine low-voltage sensor/bus power before validation.

    The architecture model frequently emits complete I2C/SPI/UART data paths
    but omits the boring VIN/GND fanout.  Treating each omission as two separate
    structural blockers makes one missing logic rail look like a protocol
    failure.  This repair uses only explicit module voltage terminals and an
    existing grounded regulated source.  When a 3.3 V rail is absent but one
    grounded 5 V rail exists, it adds one specification-controlled regulator
    assumption rather than guessing a catalog part.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    used_ids = {str(connection.get("id") or "") for connection in connections}

    targets_by_voltage: Dict[float, List[Tuple[str, MutableMapping[str, Any], Mapping[str, Any]]]] = {}
    for component_id, component in components.items():
        caps = set(component.get("capabilities") or infer_capabilities(component))
        if caps & {
            "provides_power", "power_conversion", "driver", "actuator", "inductive_load",
            "passive", "dry_contact", "external_interface", "self_powered",
            "mechanical_structure", "assembly_support", "bench_tool",
        }:
            continue
        if not caps & {
            "sensor", "protocol_device", "protocol_host", "communication_controller",
            "physical_transceiver", "controller", "rf_transceiver", "storage", "display",
        }:
            continue
        supply = _low_voltage_supply_interface(component)
        if supply is None:
            continue
        target_interface, voltage = supply
        incident = [
            edge for edge in connections
            if component_id in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }
        ]
        # Composite CSI/USB transport is already a complete physical supply and
        # return; do not add fictional separate wires to that peripheral.
        if any(edge.get("composite_power_transport") for edge in incident):
            continue
        if any(
            _connection_endpoint_id(edge, source=False) == component_id
            and _operating_supply_positive_edge(edge)
            for edge in incident
        ):
            continue
        # Only close power for a module that is already a participant in the
        # electrical graph. This prevents an unused optional BOM item from being
        # silently promoted to an onboard load.
        if not any(
            token(edge.get("classification") or edge.get("connection_kind"))
            in {"data", "control", "signal"}
            for edge in incident
        ):
            continue
        targets_by_voltage.setdefault(round(voltage, 2), []).append((component_id, component, target_interface))

    for voltage, targets in sorted(targets_by_voltage.items()):
        sources = _power_output_candidates(components, connections, voltage)
        if len(sources) == 1:
            source_component, source_interface = sources[0]
            source_ground = _preferred_output_return_interface(source_component)
        elif not sources and abs(voltage - 3.3) <= 0.15:
            upstream = _power_output_candidates(components, connections, 5.0)
            if len(upstream) == 1:
                synthesized = _add_inferred_logic_regulator(
                    architecture,
                    components,
                    connections,
                    upstream_component=upstream[0][0],
                    upstream_interface=upstream[0][1],
                    output_voltage=voltage,
                    used_ids=used_ids,
                )
            else:
                synthesized = _add_provisional_auxiliary_regulator(
                    architecture,
                    components,
                    connections,
                    output_voltage=voltage,
                    used_ids=used_ids,
                )
            if synthesized is None:
                continue
            source_component, source_interface, source_ground = synthesized
        elif not sources and 0.5 <= voltage <= 12.0:
            synthesized = _add_provisional_auxiliary_regulator(
                architecture,
                components,
                connections,
                output_voltage=voltage,
                used_ids=used_ids,
            )
            if synthesized is None:
                continue
            source_component, source_interface, source_ground = synthesized
        else:
            continue
        if source_ground is None:
            continue

        for target_id, target, target_interface in targets:
            target_ground = next((
                interface for interface in target.get("typed_interfaces") or []
                if isinstance(interface, Mapping) and interface.get("interface_kind") == "ground"
            ), None)
            if target_ground is None:
                continue
            positive_id = _unique_connection_id(
                f"{source_component.get('id')}_to_{target_id}_{str(voltage).replace('.', 'v')}_supply",
                used_ids,
            )
            positive = _make_power_edge(
                architecture,
                edge_id=positive_id,
                source_component=source_component,
                target_component=target,
                ground=False,
                source_interface_id=str(source_interface.get("id") or ""),
                target_interface_id=str(target_interface.get("id") or ""),
                source_pin=str(source_interface.get("pin") or source_interface.get("name") or "VOUT"),
                target_pin=str(target_interface.get("pin") or target_interface.get("name") or "VIN"),
                rule="REPAIR.LOW_VOLTAGE_MODULE_SUPPLY",
                reason=(
                    f"Connected the omitted {voltage:g} V operating supply for an already-wired "
                    "low-voltage module to the graph's single compatible regulated rail."
                ),
                confidence=0.95,
            )
            rail_name = f"{int(voltage)}V" if float(voltage).is_integer() else f"{voltage:g}".replace(".", "V")
            positive.update({
                "label": f"{rail_name}_LOGIC",
                "net_id": f"rail_{rail_name.lower()}_logic",
                "compatibility_status": "compatible",
            })
            return_id = _unique_connection_id(f"{source_component.get('id')}_to_{target_id}_return", used_ids)
            return_edge = _make_power_edge(
                architecture,
                edge_id=return_id,
                source_component=source_component,
                target_component=target,
                ground=True,
                source_interface_id=str(source_ground.get("id") or ""),
                target_interface_id=str(target_ground.get("id") or ""),
                source_pin=str(source_ground.get("pin") or source_ground.get("name") or "GND"),
                target_pin=str(target_ground.get("pin") or target_ground.get("name") or "GND"),
                rule="REPAIR.LOW_VOLTAGE_MODULE_RETURN",
                reason=(
                    "Connected the module return to the same grounded regulated source used for its positive rail."
                ),
                confidence=0.97,
            )
            connections.extend([positive, return_edge])

    architecture["connections"] = connections


def _level_shifter_rail_requirements(component: Mapping[str, Any]) -> Dict[str, float]:
    """Return explicit HV/LV voltage declarations without inventing rail values."""
    text = token(" ".join(str(component.get(key) or "") for key in (
        "voltage", "description", "role", "constraints", "assumptions",
    )))
    requirements: Dict[str, float] = {}
    patterns = (
        r"(?P<value>[0-9]+(?:\.[0-9]+)?)\s*v\s*(?P<rail>hv|lv)\b",
        r"\b(?P<rail>hv|lv)\s*(?:rail|side|supply)?\s*[:=]?\s*(?P<value>[0-9]+(?:\.[0-9]+)?)\s*v\b",
        r"(?P<whole>[0-9]+)v(?P<fraction>[0-9]+)\s*(?P<rail>hv|lv)\b",
        r"\b(?P<rail>hv|lv)\s*(?:rail|side|supply)?\s*[:=]?\s*(?P<whole>[0-9]+)v(?P<fraction>[0-9]+)\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            rail = str(match.group("rail") or "").upper()
            value = match.groupdict().get("value")
            if value is not None:
                requirements[rail] = float(value)
            else:
                requirements[rail] = float(f"{match.group('whole')}.{match.group('fraction')}")
    return requirements


def _rail_interface(component: Mapping[str, Any], rail: str) -> Optional[Mapping[str, Any]]:
    rail_token = token(rail)
    matches = []
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping):
            continue
        terminal_names = {
            token(interface.get(key))
            for key in ("name", "label", "pin")
            if interface.get(key) not in (None, "")
        }
        if rail_token in terminal_names and interface.get("interface_kind") in {"power_input", "power_source", "power"}:
            matches.append(interface)
    return matches[0] if len(matches) == 1 else None


def _matching_supply_sources(
    components: Mapping[str, MutableMapping[str, Any]],
    connections: Sequence[MutableMapping[str, Any]],
    voltage: float,
) -> List[Tuple[MutableMapping[str, Any], MutableMapping[str, Any]]]:
    """Find source components already proven to emit the requested rail."""
    by_source: Dict[str, Tuple[MutableMapping[str, Any], MutableMapping[str, Any]]] = {}
    for connection in connections:
        if not _edge_has_power_conductor(connection, "positive"):
            continue
        values = _declared_voltage_values(
            connection.get("label"), connection.get("interface"), connection.get("wire"),
            connection.get("description"), connection.get("source_pin"), connection.get("from_pin"),
        )
        if not any(abs(value - voltage) <= 0.11 for value in values):
            continue
        source_id = _connection_endpoint_id(connection, source=True)
        source = components.get(source_id)
        if source is None:
            continue
        by_source.setdefault(source_id, (source, connection))
    return list(by_source.values())


def repair_level_shifter_supply_rails(architecture: MutableMapping[str, Any]) -> None:
    """Wire explicit HV/LV/GND terminals when their existing sources are unique.

    Logic level converters commonly arrive from the model with their channel
    conductors connected but their three operating rails omitted.  A repair is
    safe only when the component explicitly states both rail voltages, exposes
    exact HV/LV/GND terminals, and the graph already has one unique source for
    each voltage plus one common upstream return.  This does not guess a new
    regulator, voltage, or ground domain.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    used_ids = {str(connection.get("id") or "") for connection in connections}
    additions: List[MutableMapping[str, Any]] = []

    for component_id, component in components.items():
        caps = set(component.get("capabilities") or infer_capabilities(component))
        if "level_shifter" not in caps:
            continue
        rail_values = _level_shifter_rail_requirements(component)
        if set(rail_values) != {"HV", "LV"}:
            continue
        hv_interface = _rail_interface(component, "HV")
        lv_interface = _rail_interface(component, "LV")
        ground_interfaces = [
            interface for interface in component.get("typed_interfaces") or []
            if isinstance(interface, Mapping) and interface.get("interface_kind") == "ground"
        ]
        if hv_interface is None or lv_interface is None or len(ground_interfaces) != 1:
            continue

        selected_sources: Dict[str, Tuple[MutableMapping[str, Any], MutableMapping[str, Any]]] = {}
        for rail, voltage in rail_values.items():
            candidates = _matching_supply_sources(components, connections, voltage)
            if len(candidates) != 1:
                selected_sources = {}
                break
            selected_sources[rail] = candidates[0]
        if set(selected_sources) != {"HV", "LV"}:
            continue

        # Both rail sources must reference the same upstream return domain.
        upstream_sets: List[Set[str]] = []
        ground_edges_by_source: Dict[str, MutableMapping[str, Any]] = {}
        for source_component, _ in selected_sources.values():
            source_id = str(source_component.get("id") or "")
            incoming_returns = [
                edge for edge in connections
                if _edge_has_power_conductor(edge, "return")
                and _connection_endpoint_id(edge, source=False) == source_id
                and _connection_endpoint_id(edge, source=True) in components
            ]
            upstream = {_connection_endpoint_id(edge, source=True) for edge in incoming_returns}
            upstream_sets.append(upstream)
            for edge in incoming_returns:
                ground_edges_by_source.setdefault(_connection_endpoint_id(edge, source=True), edge)
        common_returns = set.intersection(*upstream_sets) if upstream_sets and all(upstream_sets) else set()
        if len(common_returns) != 1:
            continue
        ground_source_id = next(iter(common_returns))
        ground_source = components[ground_source_id]
        ground_seed = ground_edges_by_source[ground_source_id]

        existing_positive_interfaces = {
            str(edge.get("target_interface_id") or edge.get("to_interface_id") or "")
            for edge in connections
            if _connection_endpoint_id(edge, source=False) == component_id
            and _edge_has_power_conductor(edge, "positive")
        }
        for rail, target_interface in (("HV", hv_interface), ("LV", lv_interface)):
            target_interface_id = str(target_interface.get("id") or "")
            if target_interface_id in existing_positive_interfaces:
                continue
            voltage = rail_values[rail]
            source_component, source_seed = selected_sources[rail]
            edge_id = _unique_connection_id(
                f"{source_component.get('id')}_to_{component_id}_{rail.lower()}_supply",
                used_ids,
            )
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=source_component,
                target_component=component,
                ground=False,
                source_interface_id=str(source_seed.get("source_interface_id") or source_seed.get("from_interface_id") or ""),
                target_interface_id=target_interface_id,
                source_pin=str(source_seed.get("source_pin") or source_seed.get("from_pin") or "POSITIVE"),
                target_pin=rail,
                rule="REPAIR.LEVEL_SHIFTER_SUPPLY_RAIL",
                reason=(
                    f"Connected the explicitly declared {voltage:g} V {rail} rail to the graph's "
                    "single existing source for that voltage domain."
                ),
                confidence=0.99,
            )
            voltage_label = f"{int(voltage)}V" if voltage % 1 == 0 else f"{voltage:g}".replace(".", "V")
            edge["label"] = f"{voltage_label}_{rail}_SUPPLY"
            edge["net_id"] = str(source_seed.get("net_id") or edge.get("net_id") or "")
            target_interface["voltage_domain"] = voltage
            additions.append(edge)

        has_return = any(
            _connection_endpoint_id(edge, source=False) == component_id
            and _edge_has_power_conductor(edge, "return")
            for edge in connections + additions
        )
        if not has_return:
            ground_interface = ground_interfaces[0]
            edge_id = _unique_connection_id(
                f"{ground_source_id}_to_{component_id}_return",
                used_ids,
            )
            additions.append(_make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=ground_source,
                target_component=component,
                ground=True,
                source_interface_id=str(ground_seed.get("source_interface_id") or ground_seed.get("from_interface_id") or ""),
                target_interface_id=str(ground_interface.get("id") or ""),
                source_pin=str(ground_seed.get("source_pin") or ground_seed.get("from_pin") or "GND"),
                target_pin=str(ground_interface.get("pin") or "GND"),
                rule="REPAIR.LEVEL_SHIFTER_COMMON_RETURN",
                reason="Connected the level shifter GND terminal to the common upstream return shared by its HV and LV sources.",
                confidence=0.99,
            ))

    architecture["connections"] = connections + additions


def repair_missing_companion_power_returns(architecture: MutableMapping[str, Any]) -> None:
    """Add an omitted return beside an explicit single positive supply edge.

    Generated architectures frequently emit ``5V -> VCC`` for a module and
    omit the matching GND conductor even though both endpoint components expose
    explicit ground terminals. The missing conductor is deterministic only when
    one positive source already powers the target and both endpoints have a
    real ground interface. This repair never invents a new voltage source.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    used_ids = {str(connection.get("id") or "") for connection in connections}
    additions: List[MutableMapping[str, Any]] = []

    for target_id, target in components.items():
        requirements = target.get("power_requirements") or {}
        if not requirements.get("requires_return"):
            continue
        target_caps = set(target.get("capabilities") or infer_capabilities(target))
        # This repair is for low-voltage logic/sensor modules where the model
        # emitted one supply conductor but dropped its obvious companion GND.
        # Do not silently complete actuators, drivers, alarms, heaters, or other
        # loads whose missing return may be an intentional topology error.
        if target_caps & {"actuator", "driver", "audio_amplifier", "inductive_load"}:
            continue
        if not target_caps & {
            "sensor", "protocol_device", "controller", "protocol_host",
            "communication_controller", "rf_transceiver", "storage", "display",
        }:
            continue
        incident = [
            connection for connection in connections
            if target_id in {
                _connection_endpoint_id(connection, source=True),
                _connection_endpoint_id(connection, source=False),
            }
        ]
        if any(_edge_has_power_conductor(connection, "return") for connection in incident):
            continue
        positive_incoming = [
            connection for connection in incident
            if _edge_has_power_conductor(connection, "positive")
            and _connection_endpoint_id(connection, source=False) == target_id
        ]
        source_ids = {
            _connection_endpoint_id(connection, source=True)
            for connection in positive_incoming
            if _connection_endpoint_id(connection, source=True) in components
        }
        if len(source_ids) != 1:
            continue
        source_id = next(iter(source_ids))
        source = components[source_id]
        target_ground = [
            interface for interface in target.get("typed_interfaces") or []
            if interface.get("interface_kind") == "ground"
        ]
        source_ground = [
            interface for interface in source.get("typed_interfaces") or []
            if interface.get("interface_kind") == "ground"
        ]
        if not target_ground or not source_ground:
            continue
        edge_id = _unique_connection_id(f"{source_id}_to_{target_id}_return", used_ids)
        additions.append(_make_power_edge(
            architecture,
            edge_id=edge_id,
            source_component=source,
            target_component=target,
            ground=True,
            source_interface_id=str(source_ground[0].get("id") or ""),
            source_pin=str(source_ground[0].get("pin") or "GND"),
            target_pin=str(target_ground[0].get("pin") or "GND"),
            rule="REPAIR.MISSING_COMPANION_RETURN",
            reason=(
                "Added the explicit ground/return conductor paired with the existing "
                "single positive supply from the same upstream component."
            ),
            confidence=0.98,
        ))
    architecture["connections"] = connections + additions


def _operating_supply_positive_edge(connection: Mapping[str, Any]) -> bool:
    """Return whether an edge is a real operating-supply positive conductor."""
    if not _edge_has_power_conductor(connection, "positive"):
        return False
    if connection.get("composite_power_transport"):
        return False
    if _hbridge_single_conductor(connection) or _hbridge_output_bundle(connection):
        return False
    text = token(" ".join(str(connection.get(key) or "") for key in (
        "label", "interface", "description", "reason", "wire",
        "source_pin", "target_pin", "from_pin", "to_pin",
    )))
    if re.search(
        r"\b(?:h[ -]?bridge|motor output|motor conductors?|dynamic brake|brake output|"
        r"traction output|reversible output)\b",
        text,
    ):
        return False
    target_pin = re.sub(
        r"[^a-z0-9+.-]+", "",
        str(connection.get("target_pin") or connection.get("to_pin") or "").lower(),
    )
    if re.fullmatch(r"(?:m\d+[ab]|out[ab12]|[ab]o[12])(?:[./-].*)?", target_pin):
        return False
    return True


def _reachability_signature(
    components: Mapping[str, Mapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> Tuple[Any, ...]:
    """Return a stable, bounded signature for power/return reachability.

    The deterministic repair pipeline asks the same reachability questions many
    times per pass.  Older code rebuilt the complete adjacency graph and rescanned
    every typed interface for every component query, which became superlinear on
    40+ component / 180+ edge architectures.  The signature is intentionally
    limited to fields that can change reachability semantics.
    """
    component_signature = tuple(sorted(
        (
            str(component_id),
            tuple(sorted(
                (
                    str(interface.get("id") or ""),
                    token(interface.get("interface_kind") or interface.get("kind")),
                )
                for interface in component.get("typed_interfaces") or []
                if isinstance(interface, Mapping)
            )),
            bool(_real_operating_source(component)),
        )
        for component_id, component in components.items()
    ))
    edge_signature = tuple(sorted(
        (
            str(edge.get("id") or ""),
            _connection_endpoint_id(edge, source=True),
            _connection_endpoint_id(edge, source=False),
            str(edge.get("source_interface_id") or edge.get("from_interface_id") or ""),
            str(edge.get("target_interface_id") or edge.get("to_interface_id") or ""),
            tuple(sorted(str(value) for value in edge.get("power_conductors") or [])),
            token(edge.get("classification")),
            token(edge.get("connection_kind")),
            token(edge.get("signal_role")),
            tuple(sorted(str(value) for value in edge.get("signal_roles") or [])),
            str(edge.get("label") or ""),
            str(edge.get("interface") or ""),
            str(edge.get("description") or ""),
            str(edge.get("reason") or ""),
            str(edge.get("wire") or ""),
            str(edge.get("source_pin") or edge.get("from_pin") or ""),
            str(edge.get("target_pin") or edge.get("to_pin") or ""),
        )
        for edge in connections
        if isinstance(edge, Mapping)
    ))
    return component_signature, edge_signature


_REACHABILITY_CACHE_MAX = 12
_RETURN_ROOT_INDEX_CACHE: "OrderedDict[Tuple[Any, ...], Dict[str, Set[str]]]" = OrderedDict()
_POSITIVE_ROOT_INDEX_CACHE: "OrderedDict[Tuple[Any, ...], Dict[str, Set[str]]]" = OrderedDict()


def _bounded_cache_get_or_build(cache, key, builder):
    cached = cache.get(key)
    if cached is not None:
        cache.move_to_end(key)
        return cached
    value = builder()
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > _REACHABILITY_CACHE_MAX:
        cache.popitem(last=False)
    return value


def _interface_kind_lookup(components: Mapping[str, Mapping[str, Any]]) -> Dict[Tuple[str, str], str]:
    return {
        (str(component_id), str(interface.get("id") or "")): str(interface.get("interface_kind") or "")
        for component_id, component in components.items()
        for interface in component.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and interface.get("id")
    }


def _return_root_index(
    components: Mapping[str, Mapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> Dict[str, Set[str]]:
    signature = ("return",) + _reachability_signature(components, connections)

    def build() -> Dict[str, Set[str]]:
        interface_kinds = _interface_kind_lookup(components)
        graph: Dict[str, Set[str]] = {str(component_id): set() for component_id in components}
        for edge in connections:
            if not isinstance(edge, Mapping):
                continue
            source = _connection_endpoint_id(edge, source=True)
            target = _connection_endpoint_id(edge, source=False)
            if not source or not target:
                continue
            source_interface_id = str(edge.get("source_interface_id") or edge.get("from_interface_id") or "")
            target_interface_id = str(edge.get("target_interface_id") or edge.get("to_interface_id") or "")
            is_return = _edge_has_power_conductor(edge, "return") or (
                interface_kinds.get((source, source_interface_id)) == "ground"
                and interface_kinds.get((target, target_interface_id)) == "ground"
            )
            if not is_return:
                continue
            graph.setdefault(source, set()).add(target)
            graph.setdefault(target, set()).add(source)

        roots = {
            str(component_id)
            for component_id, component in components.items()
            if _real_operating_source(component)
        }
        index: Dict[str, Set[str]] = {}
        visited: Set[str] = set()
        for node in graph:
            if node in visited:
                continue
            component_nodes: Set[str] = set()
            pending = [node]
            visited.add(node)
            while pending:
                current = pending.pop()
                component_nodes.add(current)
                for neighbor in graph.get(current, set()):
                    if neighbor not in visited:
                        visited.add(neighbor)
                        pending.append(neighbor)
            component_roots = component_nodes & roots
            for component_node in component_nodes:
                index[component_node] = set(component_roots)
        return index

    return _bounded_cache_get_or_build(_RETURN_ROOT_INDEX_CACHE, signature, build)


def _positive_root_index(
    components: Mapping[str, Mapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> Dict[str, Set[str]]:
    signature = ("positive",) + _reachability_signature(components, connections)

    def build() -> Dict[str, Set[str]]:
        interface_kinds = _interface_kind_lookup(components)
        forward_graph: Dict[str, Set[str]] = {str(component_id): set() for component_id in components}

        def endpoint_kind(edge: Mapping[str, Any], *, source: bool) -> str:
            component_id = _connection_endpoint_id(edge, source=source)
            interface_id = str(
                edge.get("source_interface_id" if source else "target_interface_id")
                or edge.get("from_interface_id" if source else "to_interface_id")
                or ""
            )
            return token(interface_kinds.get((component_id, interface_id), ""))

        def positive_transport(edge: Mapping[str, Any]) -> bool:
            if _edge_has_power_conductor(edge, "positive"):
                return True
            if _hbridge_single_conductor(edge) or _hbridge_output_bundle(edge):
                return False
            source_kind = endpoint_kind(edge, source=True)
            target_kind = endpoint_kind(edge, source=False)
            if source_kind in {"power source", "power_source", "power", "power rail"} and target_kind in {"power input", "power_input", "power", "power rail"}:
                return True
            blob = token(" ".join(str(edge.get(key) or "") for key in (
                "label", "interface", "description", "reason", "wire",
                "source_pin", "target_pin", "from_pin", "to_pin",
                "classification", "connection_kind", "signal_role", "signal_roles",
            )))
            if re.search(r"\b(?:h[ -]?bridge|motor output|phase [abc]|reversible output|load output)\b", blob):
                return False
            return bool(re.search(
                r"\b(?:positive supply|supply positive|operating supply|battery positive|vbat|vin\+?|vcc|vdd|dc input|rail positive|source power)\b",
                blob,
            ))

        for edge in connections:
            if not isinstance(edge, Mapping) or not positive_transport(edge):
                continue
            source = _connection_endpoint_id(edge, source=True)
            target = _connection_endpoint_id(edge, source=False)
            if source and target:
                forward_graph.setdefault(source, set()).add(target)

        roots = {
            str(component_id)
            for component_id, component in components.items()
            if _real_operating_source(component)
        }
        index: Dict[str, Set[str]] = {str(component_id): set() for component_id in components}
        for root in roots:
            seen = {root}
            pending = [root]
            while pending:
                current = pending.pop()
                index.setdefault(current, set()).add(root)
                for downstream in forward_graph.get(current, set()):
                    if downstream not in seen:
                        seen.add(downstream)
                        pending.append(downstream)
        return index

    return _bounded_cache_get_or_build(_POSITIVE_ROOT_INDEX_CACHE, signature, build)


def _return_roots_for_node(
    node_id: str,
    components: Mapping[str, Mapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> Set[str]:
    return set(_return_root_index(components, connections).get(node_id, set()))


def repair_missing_operating_returns(architecture: MutableMapping[str, Any]) -> None:
    """Close routine return omissions without inventing a new power domain.

    This is the architecture compiler's blanket repair for generated modules
    that already have one or more explicit operating-supply positives but lost
    the companion common return.  It only acts when all usable positive sources
    resolve to one real energy-source reference and both endpoints expose a
    ground interface.  Floating motor outputs, CSI/USB composite bundles,
    passive contacts, external devices, and driver-supplied actuators are
    deliberately excluded.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    used_ids = {str(connection.get("id") or "") for connection in connections}
    additions: List[MutableMapping[str, Any]] = []

    category_rank = {
        "power_distribution": 0,
        "regulator": 1,
        "power_source": 2,
        "controller": 3,
    }

    for target_id, target in components.items():
        requirements = target.get("power_requirements") or {}
        if not requirements.get("requires_return"):
            continue
        caps = set(target.get("capabilities") or infer_capabilities(target))
        if caps & {
            "passive", "dry_contact", "external_interface", "self_powered",
            "actuator", "inductive_load", "driver", "audio_amplifier",
            "mechanical_structure", "assembly_support", "bench_tool",
        }:
            continue
        target_ground = [
            interface for interface in target.get("typed_interfaces") or []
            if isinstance(interface, Mapping) and interface.get("interface_kind") == "ground"
        ]
        if not target_ground:
            continue
        incident = [
            edge for edge in connections
            if target_id in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }
        ]
        # Only a return path that actually reaches a real operating source
        # satisfies this requirement. An incident child/peripheral return (for
        # example controller -> IMU GND) does not ground the controller itself,
        # and a return edge from an ungrounded intermediate node does not ground
        # the child. This reachability check prevents both false-current states.
        if _return_roots_for_node(target_id, components, connections):
            continue
        positive_incoming = [
            edge for edge in incident
            if _connection_endpoint_id(edge, source=False) == target_id
            and _operating_supply_positive_edge(edge)
        ]
        if not positive_incoming:
            continue

        candidates: List[Tuple[int, str, MutableMapping[str, Any], Mapping[str, Any], Set[str]]] = []
        for edge in positive_incoming:
            source_id = _connection_endpoint_id(edge, source=True)
            source = components.get(source_id)
            if not source:
                continue
            source_ground = next((
                interface for interface in source.get("typed_interfaces") or []
                if isinstance(interface, Mapping) and interface.get("interface_kind") == "ground"
            ), None)
            if not source_ground:
                continue
            roots = _return_roots_for_node(source_id, components, connections)
            if not roots:
                continue
            rank = category_rank.get(normalize_category(source), 9)
            candidates.append((rank, source_id, source, source_ground, roots))
        if not candidates:
            continue
        common_roots = set.intersection(*(item[4] for item in candidates))
        if len(common_roots) != 1:
            continue
        candidates.sort(key=lambda item: (item[0], item[1]))
        _, source_id, source, source_ground, _ = candidates[0]
        edge_id = _unique_connection_id(f"{source_id}_to_{target_id}_return", used_ids)
        additions.append(_make_power_edge(
            architecture,
            edge_id=edge_id,
            source_component=source,
            target_component=target,
            ground=True,
            source_interface_id=str(source_ground.get("id") or ""),
            source_pin=str(source_ground.get("pin") or source_ground.get("name") or "GND"),
            target_interface_id=str(target_ground[0].get("id") or ""),
            target_pin=str(target_ground[0].get("pin") or target_ground[0].get("name") or "GND"),
            rule="REPAIR.MISSING_OPERATING_RETURN",
            reason=(
                "Added the omitted common return beside explicit operating-supply "
                "connections whose upstream sources share one real energy reference."
            ),
            confidence=0.99,
        ))
    architecture["connections"] = connections + additions


def _positive_power_roots_for_node(
    node_id: str,
    components: Mapping[str, MutableMapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> Set[str]:
    """Return real operating-source roots reachable over positive conductors."""
    return set(_positive_root_index(components, connections).get(node_id, set()))



def repair_converter_input_returns_from_unique_source(architecture: MutableMapping[str, Any]) -> None:
    """Close a converter's omitted input return from its unique source root.

    A non-isolated buck/boost converter may expose both VIN-/VOUT- or several
    generic GND aliases.  The positive tree can still prove exactly one battery
    root even when no intermediate distribution node has a return edge yet.
    In that case the converter input negative belongs to the same source
    reference.  This repair is intentionally limited to converters with one
    proven upstream source and no declared isolation boundary.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}
    additions: List[MutableMapping[str, Any]] = []

    for target_id, target in components.items():
        identity = token(" ".join(str(target.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
        )))
        caps = set(target.get("capabilities") or infer_capabilities(target))
        if not (
            "power_conversion" in caps
            or re.search(r"\b(?:buck|boost|dc[ /-]?dc|converter|regulator)\b", identity)
        ):
            continue
        if re.search(r"\b(?:isolated|galvanic isolation|floating output)\b", identity):
            continue
        if _return_roots_for_node(target_id, components, connections + additions):
            continue
        if not any(
            _connection_endpoint_id(edge, source=False) == target_id
            and (
                _edge_has_power_conductor(edge, "positive")
                or re.search(
                    r"\b(?:vin\+?|input positive|operating supply|vbat|dc input)\b",
                    token(" ".join(str(edge.get(key) or "") for key in (
                        "label", "interface", "description", "source_pin", "target_pin",
                        "from_pin", "to_pin", "classification", "connection_kind",
                    ))),
                )
            )
            for edge in connections
        ):
            continue
        roots = _positive_power_roots_for_node(target_id, components, connections + additions)
        if len(roots) != 1:
            continue
        root_id = next(iter(roots))
        root = components.get(root_id)
        if not root:
            continue
        target_ground = _operating_input_ground(target)
        if target_ground is None:
            target_ground = _ensure_discrete_interface(
                target,
                pin="VIN-",
                name="Converter input return",
                direction="input",
                interface_role="source_input_return",
                interface_kind="ground",
                signal_roles=["GROUND"],
                current_role="return",
            )
            target_ground["voltage_domain"] = 0.0
        root_grounds = _ground_interfaces(root, output_preferred=True)
        if not root_grounds:
            root_ground = _ensure_discrete_interface(
                root,
                pin="SOURCE-",
                name="Operating source return",
                direction="output",
                interface_role="ground_reference",
                interface_kind="ground",
                signal_roles=["GROUND"],
                current_role="return",
            )
            root_ground["voltage_domain"] = 0.0
        else:
            root_ground = root_grounds[0]

        edge_id = _unique_connection_id(f"{root_id}_to_{target_id}_converter_input_return", used_ids)
        edge = _make_power_edge(
            architecture,
            edge_id=edge_id,
            source_component=root,
            target_component=target,
            ground=True,
            source_interface_id=str(root_ground.get("id") or ""),
            target_interface_id=str(target_ground.get("id") or ""),
            source_pin=str(root_ground.get("pin") or root_ground.get("name") or "SOURCE-"),
            target_pin=str(target_ground.get("pin") or target_ground.get("name") or "VIN-"),
            rule="REPAIR.CONVERTER_INPUT_RETURN_FROM_UNIQUE_SOURCE",
            reason=(
                "Completed the omitted converter input return to the only real source reached by "
                "its represented positive input. Verify conductor sizing, branch protection, connector "
                "assignment, and that the selected converter is non-isolated."
            ),
            confidence=0.99,
        )
        edge["compatibility_status"] = "compatible"
        edge["net_id"] = str(root_ground.get("net_id") or "common_return")
        additions.append(edge)

    architecture["connections"] = connections + additions


def repair_missing_safety_control_returns(architecture: MutableMapping[str, Any]) -> None:
    """Close the common return for powered watchdog/interlock electronics.

    A frequent rover-generation failure is a complete fused positive safety
    chain with an explicit GND terminal on the watchdog/interlock block, but no
    separate return edge.  That single omission becomes a structural blocker
    even though the intended source reference is unambiguous.  This repair is
    intentionally narrow: it only applies to active safety-control electronics
    with an incoming positive rail, an exposed ground interface, no represented
    return, and exactly one upstream real power source.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}
    additions: List[MutableMapping[str, Any]] = []

    def ground_interface(component: Mapping[str, Any]) -> Mapping[str, Any] | None:
        return next((
            interface for interface in component.get("typed_interfaces") or []
            if isinstance(interface, Mapping) and interface.get("interface_kind") == "ground"
        ), None)

    def identity(component: Mapping[str, Any]) -> str:
        return token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "role", "description", "type", "category",
        )))

    for target_id, target in components.items():
        caps = set(target.get("capabilities") or infer_capabilities(target))
        target_identity = identity(target)
        is_safety_electronics = bool(
            "safety_control" in caps
            or re.search(r"\b(?:watchdog|safety interlock|safety controller|e[ -]?stop controller|drive permission)\b", target_identity)
        )
        if not is_safety_electronics:
            continue
        # Pure electromechanical contactors/relays must use their explicit coil
        # topology, not a fabricated generic GND terminal.
        if re.search(r"\b(?:contactor|power relay|main relay)\b", target_identity) and "controller" not in target_identity:
            continue
        target_ground = ground_interface(target)
        if not target_ground:
            continue

        incident = [
            edge for edge in connections
            if target_id in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }
        ]
        if any(_edge_has_power_conductor(edge, "return") for edge in incident):
            continue
        if not any(
            _connection_endpoint_id(edge, source=False) == target_id
            and _edge_has_power_conductor(edge, "positive")
            for edge in incident
        ):
            continue

        roots = _positive_power_roots_for_node(target_id, components, connections)
        if len(roots) != 1:
            continue
        root_id = next(iter(roots))

        providers: List[Tuple[int, str, MutableMapping[str, Any], Mapping[str, Any]]] = []
        for provider_id, provider in components.items():
            if provider_id == target_id:
                continue
            provider_ground = ground_interface(provider)
            if not provider_ground:
                continue
            provider_roots = _return_roots_for_node(provider_id, components, connections)
            if root_id not in provider_roots:
                continue
            provider_caps = set(provider.get("capabilities") or infer_capabilities(provider))
            provider_identity = identity(provider)
            rank = (
                0 if "power_distribution" in provider_caps or re.search(r"\b(?:ground bus|negative bus|power distribution)\b", provider_identity)
                else 1 if "power_conversion" in provider_caps
                else 2 if provider_id == root_id
                else 3
            )
            providers.append((rank, provider_id, provider, provider_ground))
        if not providers:
            continue
        providers.sort(key=lambda item: (item[0], item[1]))
        _, provider_id, provider, provider_ground = providers[0]
        edge_id = _unique_connection_id(f"{provider_id}_to_{target_id}_safety_return", used_ids)
        additions.append(_make_power_edge(
            architecture,
            edge_id=edge_id,
            source_component=provider,
            target_component=target,
            ground=True,
            source_interface_id=str(provider_ground.get("id") or ""),
            source_pin=str(provider_ground.get("pin") or provider_ground.get("name") or "GND"),
            target_interface_id=str(target_ground.get("id") or ""),
            target_pin=str(target_ground.get("pin") or target_ground.get("name") or "GND"),
            rule="REPAIR.MISSING_SAFETY_CONTROL_RETURN",
            reason=(
                "Connected the powered safety-control electronics to the one "
                "unambiguous common source return. Final harness routing may use "
                "the selected negative bus without changing this topology."
            ),
            confidence=0.99,
        ))

    architecture["connections"] = connections + additions


def repair_unpowered_safety_relay_supply(architecture: MutableMapping[str, Any]) -> None:
    """Represent an explicit safety relay's operating supply upstream of contactor isolation.

    The repair applies only to a safety/watchdog relay that has no represented
    operating power, when the graph contains one fused positive path feeding a
    propulsion contactor and one battery return. It reuses those existing
    terminals and leaves the relay/contact ratings unverified.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    used_ids = {str(connection.get("id") or "") for connection in connections}
    additions: List[MutableMapping[str, Any]] = []

    relay_ids = []
    for component_id, component in components.items():
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "role", "description",
        )))
        if re.search(
            r"\b(?:safety relay|watchdog relay|emergency[ -]?stop relay|e[ -]?stop relay|"
            r"controlled[ -]?stop relay|contactor control relay)\b",
            identity,
        ):
            relay_ids.append(component_id)
    if not relay_ids:
        return

    fused_candidates: List[Tuple[MutableMapping[str, Any], MutableMapping[str, Any]]] = []
    for connection in connections:
        if not _edge_has_power_conductor(connection, "positive"):
            continue
        source_id = _connection_endpoint_id(connection, source=True)
        target_id = _connection_endpoint_id(connection, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue
        source_caps = set(source.get("capabilities") or infer_capabilities(source))
        target_identity = token(" ".join(str(target.get(key) or "") for key in (
            "id", "label", "name", "role", "description",
        )))
        if "overcurrent_protection" in source_caps and re.search(r"\bcontactor\b", target_identity):
            fused_candidates.append((source, connection))
    if len(fused_candidates) != 1:
        return
    fused_source, fused_edge = fused_candidates[0]

    battery_return_edges = []
    for connection in connections:
        if not _edge_has_power_conductor(connection, "return"):
            continue
        source_id = _connection_endpoint_id(connection, source=True)
        source = components.get(source_id)
        if not source:
            continue
        caps = set(source.get("capabilities") or infer_capabilities(source))
        if "provides_power" in caps and "energy_storage" in caps:
            battery_return_edges.append((source, connection))
    unique_battery_ids = {str(item[0].get("id") or "") for item in battery_return_edges}
    if len(unique_battery_ids) != 1:
        return
    battery_source, battery_return_edge = next(
        item for item in battery_return_edges
        if str(item[0].get("id") or "") in unique_battery_ids
    )

    for relay_id in relay_ids:
        relay = components[relay_id]
        # Legacy generation often calls the e-stop loop and contactor-control
        # contacts generic resource inputs. They are signal/safety contacts,
        # not the relay's own operating supply terminals. Reclassify them before
        # creating a dedicated positive input and return interface.
        for interface in relay.get("typed_interfaces") or []:
            interface_text = token(" ".join(str(interface.get(key) or "") for key in (
                "id", "name", "pin", "signal_role",
            )))
            if re.search(r"\b(?:estop|e stop|nc|safety loop)\b", interface_text):
                interface.update({
                    "interface_kind": "control",
                    "kind": "control",
                    "direction": "input",
                    "current_role": "none",
                    "signal_role": "SAFETY_LOOP",
                    "signal_roles": ["SAFETY_LOOP"],
                })
            elif re.search(r"\b(?:contactor coil|safety enable|relay output)\b", interface_text):
                interface.update({
                    "interface_kind": "control",
                    "kind": "control",
                    "direction": "output",
                    "current_role": "none",
                    "signal_role": "SAFETY_ENABLE",
                    "signal_roles": ["SAFETY_ENABLE"],
                })
        incident = [
            connection for connection in connections
            if relay_id in {
                _connection_endpoint_id(connection, source=True),
                _connection_endpoint_id(connection, source=False),
            }
        ]
        has_positive = any(_edge_has_power_conductor(connection, "positive") for connection in incident)
        has_return = any(_edge_has_power_conductor(connection, "return") for connection in incident)
        if has_positive and has_return:
            continue

        if not has_positive:
            edge_id = _unique_connection_id(f"{fused_source.get('id')}_to_{relay_id}_safety_supply", used_ids)
            additions.append(_make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=fused_source,
                target_component=relay,
                ground=False,
                source_interface_id=str(
                    fused_edge.get("source_interface_id")
                    or fused_edge.get("from_interface_id")
                    or ""
                ),
                source_pin=str(fused_edge.get("source_pin") or fused_edge.get("from_pin") or "FUSED_OUT"),
                target_pin="POWER_IN",
                rule="REPAIR.SAFETY_RELAY_FUSED_SUPPLY",
                reason=(
                    "Represented the safety relay operating supply from the unique fused rail "
                    "upstream of the propulsion contactor; exact relay terminal and branch rating remain unverified."
                ),
                confidence=0.82,
            ))
        if not has_return:
            edge_id = _unique_connection_id(f"{battery_source.get('id')}_to_{relay_id}_safety_return", used_ids)
            additions.append(_make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=battery_source,
                target_component=relay,
                ground=True,
                source_interface_id=str(
                    battery_return_edge.get("source_interface_id")
                    or battery_return_edge.get("from_interface_id")
                    or ""
                ),
                source_pin=str(battery_return_edge.get("source_pin") or battery_return_edge.get("from_pin") or "B-"),
                target_pin="POWER_RETURN",
                rule="REPAIR.SAFETY_RELAY_RETURN",
                reason=(
                    "Represented the safety relay return to the unique battery reference; "
                    "exact relay terminal mapping remains unverified."
                ),
                confidence=0.82,
            ))
    architecture["connections"] = connections + additions



def _uart_roles_for_interface(interface: Mapping[str, Any]) -> Set[str]:
    """Return the TX/RX roles declared by one normalized UART interface."""
    roles = set(interface.get("signal_roles") or [])
    roles.update(extract_signal_roles(
        interface.get("signal_role"), interface.get("name"), interface.get("pin"),
        interface.get("id"), protocol="uart",
    ))
    return roles & {"TX", "RX"}


def _uart_port_key(interface: Mapping[str, Any]) -> str:
    """Identify the UART peripheral represented by an interface when possible."""
    text = token(" ".join(str(interface.get(key) or "") for key in (
        "id", "name", "pin", "signal_role",
    )))
    match = re.search(r"\b(?:uart|usart|serial)\s*[_ -]?(\d+)\b", text, re.I)
    if match:
        return f"uart{match.group(1)}"
    # Remove direction words so ``UART TX`` and ``UART RX`` share a key.
    compact = re.sub(r"\b(?:tx|rx|transmit|receive|input|output)\b", " ", text, flags=re.I)
    compact = re.sub(r"\s+", " ", compact).strip()
    return compact if compact not in {"", "uart", "serial", "ttl serial"} else ""


def _uart_interfaces_by_role(component: Mapping[str, Any], role: str) -> List[Mapping[str, Any]]:
    return [
        interface
        for interface in component.get("typed_interfaces") or []
        if token(interface.get("protocol")) == "uart"
        and role in _uart_roles_for_interface(interface)
    ]


def _uart_interface_by_id(component: Mapping[str, Any], interface_id: str) -> Optional[Mapping[str, Any]]:
    return next((
        interface for interface in component.get("typed_interfaces") or []
        if str(interface.get("id") or "") == str(interface_id or "")
    ), None)


def _uart_counterpart_interface(
    component: Mapping[str, Any],
    current: Optional[Mapping[str, Any]],
    desired_role: str,
) -> Optional[Mapping[str, Any]]:
    """Select the opposite UART terminal on the same peripheral unambiguously."""
    candidates = _uart_interfaces_by_role(component, desired_role)
    if not candidates:
        return None
    if current:
        current_key = _uart_port_key(current)
        if current_key:
            same_port = [candidate for candidate in candidates if _uart_port_key(candidate) == current_key]
            if len(same_port) == 1:
                return same_port[0]
    return candidates[0] if len(candidates) == 1 else None


def _uart_edge_local_interface(
    component: Mapping[str, Any],
    edge: Mapping[str, Any],
    *,
    source: bool,
) -> Optional[Mapping[str, Any]]:
    interface_id = str(edge.get("source_interface_id" if source else "target_interface_id") or "")
    interface = _uart_interface_by_id(component, interface_id)
    if interface:
        return interface
    pin = edge.get("source_pin" if source else "target_pin")
    roles = set(extract_signal_roles(pin, protocol="uart")) & {"TX", "RX"}
    if len(roles) != 1:
        return None
    candidates = _uart_interfaces_by_role(component, next(iter(roles)))
    return candidates[0] if len(candidates) == 1 else None


def _uart_edge_local_roles(
    component: Mapping[str, Any],
    edge: Mapping[str, Any],
    *,
    source: bool,
) -> Set[str]:
    interface = _uart_edge_local_interface(component, edge, source=source)
    roles = _uart_roles_for_interface(interface or {})
    roles.update(extract_signal_roles(
        edge.get("source_pin" if source else "target_pin"),
        edge.get("from_pin" if source else "to_pin"),
        edge.get("source_signal_role" if source else "target_signal_role"),
        protocol="uart",
    ))
    return roles & {"TX", "RX"}


def _uart_interface_pin(interface: Mapping[str, Any], role: str) -> str:
    return str(
        interface.get("pin")
        or interface.get("terminal")
        or interface.get("name")
        or role
    )



def repair_obvious_simplex_uart_modes(architecture: MutableMapping[str, Any]) -> None:
    """Mark an explicitly one-way represented UART conductor as simplex.

    Many sensors stream measurements only from device TX to controller RX, and
    many packet-serial drivers accept commands only at an RX/input terminal.
    The physical device may expose an unused reverse pin, but the represented
    architecture is intentionally one-way.  This repair uses exact pin
    direction plus one-way intent text/category evidence; it never overrides an
    explicit full-duplex declaration.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    incident_counts: Dict[str, int] = {}
    for edge in connections:
        if token(edge.get("protocol")) != "uart":
            continue
        for component_id in {
            _connection_endpoint_id(edge, source=True),
            _connection_endpoint_id(edge, source=False),
        }:
            if component_id:
                incident_counts[component_id] = incident_counts.get(component_id, 0) + 1

    explicit_one_way = re.compile(
        r"\b(?:simplex|one[ -]?way|unidirectional|tx[ -]?only|transmit[ -]?only|"
        r"rx[ -]?only|receive[ -]?only|packet serial input|serial command input|"
        r"measurement stream|range input|sensor data output|telemetry output|"
        r"manual (?:control|override) input)\b",
        re.I,
    )
    explicit_two_way = re.compile(
        r"\b(?:full[ -]?duplex|bidirectional|two[ -]?way|request[ /-]?response|"
        r"command and telemetry|telemetry return|rx and tx|tx and rx|crsf|crossfire|expresslrs|elrs)\b",
        re.I,
    )

    for edge in connections:
        if token(edge.get("protocol")) != "uart":
            continue
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        source_component = components.get(source_id)
        target_component = components.get(target_id)
        if not source_component or not target_component:
            continue
        source_roles = _uart_edge_local_roles(source_component, edge, source=True)
        target_roles = _uart_edge_local_roles(target_component, edge, source=False)
        if source_roles != {"TX"} or target_roles != {"RX"}:
            continue

        explicit_fields = token(" ".join(str(value or "") for value in (
            source_component.get("uart_mode"), source_component.get("duplex"),
            source_component.get("communication_mode"), target_component.get("uart_mode"),
            target_component.get("duplex"), target_component.get("communication_mode"),
        )))
        descriptive_text = token(" ".join(str(value or "") for value in (
            edge.get("label"), edge.get("interface"), edge.get("description"),
            source_component.get("label"), source_component.get("role"),
            source_component.get("description"), " ".join(source_component.get("assumptions") or []),
            target_component.get("label"), target_component.get("role"),
            target_component.get("description"), " ".join(target_component.get("assumptions") or []),
        )))
        if explicit_two_way.search(explicit_fields) or explicit_two_way.search(descriptive_text):
            continue

        source_category = token(source_component.get("normalized_category") or source_component.get("type"))
        target_category = token(target_component.get("normalized_category") or target_component.get("type"))
        source_interfaces = [
            interface for interface in source_component.get("typed_interfaces") or []
            if token(interface.get("protocol")) == "uart"
        ]
        target_interfaces = [
            interface for interface in target_component.get("typed_interfaces") or []
            if token(interface.get("protocol")) == "uart"
        ]
        source_declares_pair = {"TX", "RX"}.issubset({
            role for interface in source_interfaces for role in _uart_roles_for_interface(interface)
        }) and len(source_interfaces) >= 2
        target_declares_pair = {"TX", "RX"}.issubset({
            role for interface in target_interfaces for role in _uart_roles_for_interface(interface)
        }) and len(target_interfaces) >= 2
        if source_declares_pair or target_declares_pair:
            continue

        one_way_evidence = bool(explicit_one_way.search(descriptive_text))
        if not one_way_evidence:
            # A sole exact TX->RX edge is a safe simplex inference for a
            # measurement-producing sensor/receiver or a command-consuming
            # driver/actuator.  Multiple edges remain untouched.
            one_way_evidence = (
                incident_counts.get(source_id, 0) == 1
                and incident_counts.get(target_id, 0) >= 1
                and (
                    source_category in {"sensor", "communication"}
                    or target_category in {"driver", "actuator"}
                )
            )
        if not one_way_evidence:
            continue

        original = edge.get("link_mode")
        edge["link_mode"] = "simplex_tx"
        edge.setdefault("assumptions", [])
        assumption = (
            "Only the represented device-TX to host-RX UART direction is used; "
            "add the reverse conductor only if configuration or telemetry requires it."
        )
        if assumption not in edge["assumptions"]:
            edge["assumptions"].append(assumption)
        record = repair_record(
            "REPAIR.OBVIOUS_SIMPLEX_UART",
            "connection", str(edge.get("id") or ""), "link_mode",
            original, "simplex_tx", 0.94, True,
        )
        _append_repair(architecture, edge, record)


def repair_uart_crossed_pairs(architecture: MutableMapping[str, Any]) -> None:
    """Canonicalize unambiguous UART links and complete missing duplex conductors.

    The repair is intentionally bounded.  It runs only when an existing UART
    edge already joins two components and both endpoints explicitly expose one
    TX and one RX interface (or a same-peripheral counterpart can be selected
    unambiguously).  It therefore repairs common LLM omissions without guessing
    a host, UART port, or pin assignment.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    uart_edges = [edge for edge in connections if token(edge.get("protocol")) == "uart"]
    if not uart_edges:
        return

    used_ids = {str(edge.get("id") or "") for edge in connections}

    # First correct like-direction edges when exact counterpart interfaces prove
    # the intended crossing.  This is safer than allowing TX->TX/RX->RX to reach
    # the final design gate and ask the user to repair a deterministic mistake.
    for edge in uart_edges:
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        source_component = components.get(source_id)
        target_component = components.get(target_id)
        if not source_component or not target_component:
            continue
        source_interface = _uart_edge_local_interface(source_component, edge, source=True)
        target_interface = _uart_edge_local_interface(target_component, edge, source=False)
        source_roles = _uart_edge_local_roles(source_component, edge, source=True)
        target_roles = _uart_edge_local_roles(target_component, edge, source=False)

        if source_roles == {"TX"} and target_roles == {"TX"}:
            replacement = _uart_counterpart_interface(target_component, target_interface, "RX")
            if replacement:
                original = {
                    "target_interface_id": edge.get("target_interface_id"),
                    "target_pin": edge.get("target_pin"),
                }
                edge["target_interface_id"] = edge["to_interface_id"] = str(replacement.get("id") or "")
                edge["target_pin"] = edge["to_pin"] = _uart_interface_pin(replacement, "RX")
                edge["target_signal_role"] = edge["to_signal_role"] = "RX"
                edge["signal_roles"] = ["TX", "RX"]
                record = repair_record(
                    "REPAIR.UART_CROSS_TARGET",
                    "connection", str(edge.get("id") or ""), "target_uart_terminal",
                    original,
                    {
                        "target_interface_id": edge.get("target_interface_id"),
                        "target_pin": edge.get("target_pin"),
                    },
                    0.99, True,
                )
                _append_repair(architecture, edge, record)
        elif source_roles == {"RX"} and target_roles == {"RX"}:
            # A physical edge is undirected, but the canonical source should be
            # the transmitting endpoint.  Swap endpoints and use the target's
            # exact TX counterpart when available.
            replacement = _uart_counterpart_interface(target_component, target_interface, "TX")
            if replacement:
                original = {
                    "source_component_id": source_id,
                    "source_interface_id": edge.get("source_interface_id"),
                    "target_component_id": target_id,
                    "target_interface_id": edge.get("target_interface_id"),
                }
                old_source_interface = source_interface
                old_source_pin = edge.get("source_pin") or edge.get("from_pin")
                edge["source_component_id"] = edge["from"] = target_id
                edge["source_interface_id"] = edge["from_interface_id"] = str(replacement.get("id") or "")
                edge["source_pin"] = edge["from_pin"] = _uart_interface_pin(replacement, "TX")
                edge["source_signal_role"] = edge["from_signal_role"] = "TX"
                edge["target_component_id"] = edge["to"] = source_id
                edge["target_interface_id"] = edge["to_interface_id"] = str((old_source_interface or {}).get("id") or "")
                edge["target_pin"] = edge["to_pin"] = str(old_source_pin or _uart_interface_pin(old_source_interface or {}, "RX"))
                edge["target_signal_role"] = edge["to_signal_role"] = "RX"
                edge["signal_roles"] = ["TX", "RX"]
                record = repair_record(
                    "REPAIR.UART_SWAP_RX_RX",
                    "connection", str(edge.get("id") or ""), "uart_endpoints",
                    original,
                    {
                        "source_component_id": edge.get("source_component_id"),
                        "source_interface_id": edge.get("source_interface_id"),
                        "target_component_id": edge.get("target_component_id"),
                        "target_interface_id": edge.get("target_interface_id"),
                    },
                    0.97, True,
                )
                _append_repair(architecture, edge, record)

    # Group by directly connected component pair after the crossing cleanup.
    pair_edges: Dict[Tuple[str, str], List[MutableMapping[str, Any]]] = {}
    for edge in uart_edges:
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        if not source_id or not target_id or source_id == target_id:
            continue
        pair_edges.setdefault(tuple(sorted((source_id, target_id))), []).append(edge)

    additions: List[MutableMapping[str, Any]] = []
    non_full_modes = {
        "simplex", "simplex tx", "simplex_tx", "simplex rx", "simplex_rx",
        "single wire", "single_wire", "one wire", "half duplex", "half_duplex",
        "tx only", "rx only", "transmit only", "receive only",
    }
    for pair, edges in pair_edges.items():
        left = components.get(pair[0])
        right = components.get(pair[1])
        if not left or not right:
            continue
        modes = {
            token(value)
            for value in (
                left.get("uart_mode"), left.get("link_mode"),
                right.get("uart_mode"), right.get("link_mode"),
                *(edge.get("link_mode") for edge in edges),
            )
            if value not in (None, "")
        }
        if modes & non_full_modes:
            continue

        # A bundled TX/RX edge already represents both conductors; do not split
        # it unless the model supplies exact per-direction interfaces.
        if any(
            _uart_edge_local_roles(left if _connection_endpoint_id(edge, source=True) == pair[0] else right, edge, source=True) == {"TX", "RX"}
            and _uart_edge_local_roles(right if _connection_endpoint_id(edge, source=False) == pair[1] else left, edge, source=False) == {"TX", "RX"}
            for edge in edges
        ):
            continue

        # Use one existing crossed conductor as the evidence anchor, then add
        # only its exact opposite direction.
        for edge in list(edges):
            source_id = _connection_endpoint_id(edge, source=True)
            target_id = _connection_endpoint_id(edge, source=False)
            source_component = components.get(source_id)
            target_component = components.get(target_id)
            if not source_component or not target_component:
                continue
            source_interface = _uart_edge_local_interface(source_component, edge, source=True)
            target_interface = _uart_edge_local_interface(target_component, edge, source=False)
            source_roles = _uart_edge_local_roles(source_component, edge, source=True)
            target_roles = _uart_edge_local_roles(target_component, edge, source=False)
            if source_roles != {"TX"} or target_roles != {"RX"}:
                continue
            missing_source = _uart_counterpart_interface(target_component, target_interface, "TX")
            missing_target = _uart_counterpart_interface(source_component, source_interface, "RX")
            if not missing_source or not missing_target:
                continue

            already_present = False
            for candidate in edges + additions:
                if (
                    _connection_endpoint_id(candidate, source=True) == target_id
                    and _connection_endpoint_id(candidate, source=False) == source_id
                    and _uart_edge_local_roles(target_component, candidate, source=True) == {"TX"}
                    and _uart_edge_local_roles(source_component, candidate, source=False) == {"RX"}
                ):
                    already_present = True
                    break
            if already_present:
                continue

            base_bus = str(edge.get("bus_id") or edge.get("net_id") or f"uart_{slug(pair[0])}_{slug(pair[1])}")
            edge_id = _unique_connection_id(
                f"{target_id}_tx_to_{source_id}_rx",
                used_ids,
            )
            new_edge: MutableMapping[str, Any] = {
                "id": edge_id,
                "from": target_id,
                "to": source_id,
                "source_component_id": target_id,
                "target_component_id": source_id,
                "from_interface_id": str(missing_source.get("id") or ""),
                "to_interface_id": str(missing_target.get("id") or ""),
                "source_interface_id": str(missing_source.get("id") or ""),
                "target_interface_id": str(missing_target.get("id") or ""),
                "from_pin": _uart_interface_pin(missing_source, "TX"),
                "to_pin": _uart_interface_pin(missing_target, "RX"),
                "source_pin": _uart_interface_pin(missing_source, "TX"),
                "target_pin": _uart_interface_pin(missing_target, "RX"),
                "source_signal_role": "TX",
                "target_signal_role": "RX",
                "signal_roles": ["TX", "RX"],
                "label": f"{target_component.get('label') or target_id} TX to {source_component.get('label') or source_id} RX",
                "description": "Deterministically completed the opposite conductor of an explicitly full-duplex UART pair.",
                "wire_kind": "data",
                "connection_kind": "data",
                "classification": "data",
                "kind": "data",
                "protocol": "uart",
                "link_mode": "full_duplex",
                "direction": "source_to_target",
                "bus_id": base_bus,
                "net_id": f"{slug(base_bus, 'uart')}_{slug(target_id)}_tx",
                "compatibility_status": "unverified",
                "confidence": 0.96,
                "assumptions": [],
                "repair_provenance": [],
            }
            additions.append(new_edge)
            record = repair_record(
                "REPAIR.COMPLETE_UART_PAIR",
                "connection", edge_id, "connections", None,
                {
                    "source_component_id": target_id,
                    "source_interface_id": new_edge["source_interface_id"],
                    "target_component_id": source_id,
                    "target_interface_id": new_edge["target_interface_id"],
                },
                0.96, True,
            )
            _append_repair(architecture, new_edge, record)
            break

    if additions:
        architecture["connections"] = connections + additions


def repair_input_only_receiver_uart_mode(architecture: MutableMapping[str, Any]) -> None:
    """Mark a declared manual-control input link as simplex when only RX data is required.

    This does not relax generic CRSF/UART validation. It applies only when the
    receiver's structured role explicitly says it is an input/override source,
    no telemetry/full-duplex requirement is declared, and its sole UART edge is
    physically receiver-TX to controller-RX.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    for component_id, component in components.items():
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "role", "description",
        )))
        if not re.search(r"\b(?:receiver|remote receiver|rc receiver|elrs receiver)\b", identity):
            continue
        if not re.search(r"\b(?:manual (?:control|override) input|override input|command input)\b", identity):
            continue
        if re.search(r"\b(?:telemetry|bidirectional|two[ -]?way|full[ -]?duplex)\b", identity):
            continue
        uart_edges = [
            connection for connection in connections
            if component_id in {
                _connection_endpoint_id(connection, source=True),
                _connection_endpoint_id(connection, source=False),
            }
            and token(connection.get("protocol")) in {"uart", "crsf", "crsf uart"}
        ]
        if len(uart_edges) != 1:
            continue
        edge = uart_edges[0]
        if _connection_endpoint_id(edge, source=True) != component_id:
            continue
        source_pin = token(edge.get("source_pin") or edge.get("from_pin"))
        target_pin = token(edge.get("target_pin") or edge.get("to_pin"))
        if not re.search(r"\btx\b", source_pin) or not re.search(r"\brx\b", target_pin):
            continue
        original = edge.get("link_mode")
        edge["link_mode"] = "simplex_tx"
        component["uart_mode"] = "simplex_tx"
        record = repair_record(
            "REPAIR.INPUT_ONLY_UART_MODE",
            "connection",
            str(edge.get("id") or ""),
            "link_mode",
            original,
            "simplex_tx",
            0.96,
            True,
        )
        _append_repair(architecture, edge, record)




def repair_encoder_auxiliary_supply_semantics(architecture: MutableMapping[str, Any]) -> None:
    """Keep encoder electronics in their low-voltage auxiliary domain.

    Generated rover graphs often aggregate a 24 V motor and its encoder into one
    component, then emit a combined ``5V,GND -> ..._V,G`` harness.  The generic
    component voltage belongs to the motor winding, not the encoder terminals.
    Bind the split conductors to explicit encoder-supply interfaces so the
    voltage validator does not compare a 5 V encoder rail with the 24 V motor
    winding domain.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    for edge in architecture.get("connections") or []:
        if not isinstance(edge, MutableMapping):
            continue
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue
        target_caps = set(target.get("capabilities") or infer_capabilities(target))
        if not (target_caps & {"actuator", "inductive_load"}):
            continue
        text = token(" ".join(str(edge.get(key) or "") for key in (
            "id", "label", "interface", "description", "reason", "wire",
            "source_pin", "target_pin", "from_pin", "to_pin",
        )))
        if "encoder" not in text and not re.search(r"\benc(?:oder)?[_ /-]?(?:v|vcc|g|gnd)\b", text):
            continue

        explicit_return = _edge_has_power_conductor(edge, "return")
        explicit_positive = _edge_has_power_conductor(edge, "positive")
        is_return = explicit_return or (not explicit_positive and bool(re.search(
            r"\b(?:gnd|ground|return|enc[_ /-]?(?:g|gnd))\b", text,
        )))
        is_positive = explicit_positive or (not explicit_return and bool(re.search(
            r"\b(?:5v|3v3|vcc|encoder supply|enc[_ /-]?(?:v|vcc))\b", text,
        )))
        if not (is_positive or is_return):
            continue

        if is_return and not is_positive:
            interface = _ensure_discrete_interface(
                target,
                pin=str(edge.get("target_pin") or edge.get("to_pin") or "ENC_GND"),
                name="Encoder electronics return",
                direction="input",
                interface_role="ground_reference",
                interface_kind="ground",
                signal_roles=["GROUND", "ENCODER_RETURN"],
                current_role="return",
            )
            interface["voltage_domain"] = 0.0
            edge.update({
                "source_pin": str(edge.get("source_pin") or edge.get("from_pin") or "GND"),
                "from_pin": str(edge.get("source_pin") or edge.get("from_pin") or "GND"),
                "target_pin": "ENC_GND_LF_LR_RF_RR",
                "to_pin": "ENC_GND_LF_LR_RF_RR",
                "target_interface_id": interface["id"],
                "to_interface_id": interface["id"],
                "classification": "ground",
                "connection_kind": "ground",
                "kind": "resource",
                "primary_kind": "resource",
                "wire_kind": "power",
                "power_conductors": ["return"],
                "signal_role": "GROUND",
                "signal_roles": ["GROUND", "ENCODER_RETURN"],
            })
            continue

        interface = _ensure_discrete_interface(
            target,
            pin=str(edge.get("target_pin") or edge.get("to_pin") or "ENC_V"),
            name="Encoder electronics supply",
            direction="input",
            interface_role="source_input",
            interface_kind="power_input",
            signal_roles=["POSITIVE", "ENCODER_SUPPLY"],
            current_role="sink",
        )
        # The generated graph explicitly selected a low-voltage encoder harness
        # but left the exact encoder datasheet unresolved.  Preserve that as a
        # bounded 3.3/5 V verification domain instead of inheriting 24 V from
        # the motor winding.
        interface["voltage_domain"] = {
            "min_v": 3.3,
            "nominal_v": None,
            "max_v": 5.0,
            "rail": "encoder_auxiliary_unverified",
        }
        interface["verification_status"] = "unverified"
        uncertainty = list(interface.get("uncertainty") or [])
        note = "Confirm selected encoder supply voltage and output logic level before build."
        if note not in uncertainty:
            uncertainty.append(note)
        interface["uncertainty"] = uncertainty
        source_supply = next((
            candidate for candidate in source.get("typed_interfaces") or []
            if isinstance(candidate, Mapping)
            and token(candidate.get("pin") or candidate.get("name")) in {"5v", "vcc", "vout", "5v output"}
            and candidate.get("interface_kind") in {"power_source", "power_input"}
        ), None)
        if source_supply is not None:
            edge["source_interface_id"] = str(source_supply.get("id") or "")
            edge["from_interface_id"] = str(source_supply.get("id") or "")
            edge["source_pin"] = str(source_supply.get("pin") or source_supply.get("name") or "5V")
            edge["from_pin"] = edge["source_pin"]
        edge.update({
            "target_pin": "ENC_V_LF_LR_RF_RR",
            "to_pin": "ENC_V_LF_LR_RF_RR",
            "target_interface_id": interface["id"],
            "to_interface_id": interface["id"],
            "classification": "positive_power",
            "connection_kind": "positive_power",
            "kind": "resource",
            "primary_kind": "resource",
            "wire_kind": "power",
            "power_conductors": ["positive"],
            "signal_role": "POSITIVE",
            "signal_roles": ["POSITIVE", "ENCODER_SUPPLY"],
            "compatibility_status": "unverified",
        })
        record = repair_record(
            "REPAIR.ENCODER_AUXILIARY_POWER_DOMAIN",
            "connection",
            str(edge.get("id") or ""),
            "target_interface_id",
            None,
            interface["id"],
            0.98,
            True,
        )
        _append_repair(architecture, edge, record)


def repair_motor_driver_serial_command_semantics(architecture: MutableMapping[str, Any]) -> None:
    """Model one-wire motor-driver command inputs as simplex control links.

    Sabertooth-style S1 inputs and equivalent single-conductor command ports are
    not full-duplex UART devices.  Generated component-level voltage prose can
    also misclassify S1 as an operating-power input.  Correct only a physical
    motor driver reached through a level translator or controller TX path.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    edges = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]

    # A transparent translator is an inline signal device, not an actuator or
    # inductive load merely because its role mentions motor commands.
    for component in components.values():
        caps = set(component.get("capabilities") or infer_capabilities(component))
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "role", "description", "part_id",
        )))
        if "level_shifter" in caps or re.search(r"\b(?:level shifter|level translator|logic translator)\b", identity):
            caps.difference_update({"actuator", "inductive_load", "driver"})
            caps.update({"level_shifter", "protocol_device"})
            component["capabilities"] = sorted(caps)
            component["normalized_category"] = "communication"
            component["type"] = "Communication"
            component["category"] = "Communication"
            component["uart_mode"] = "transparent"

    for edge in edges:
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue
        target_caps = set(target.get("capabilities") or infer_capabilities(target))
        target_identity = token(" ".join(str(target.get(key) or "") for key in (
            "id", "label", "name", "role", "description", "part_id",
        )))
        source_caps = set(source.get("capabilities") or infer_capabilities(source))
        edge_text = token(" ".join(str(edge.get(key) or "") for key in (
            "label", "interface", "description", "reason", "wire",
            "source_pin", "target_pin", "from_pin", "to_pin",
        )))
        target_pin = str(edge.get("target_pin") or edge.get("to_pin") or "")
        command_input = bool(
            "driver" in target_caps
            and re.search(r"\b(?:motor driver|sabertooth|h bridge)\b", target_identity)
            and (
                re.fullmatch(r"S[12]", target_pin.strip(), flags=re.IGNORECASE)
                or re.search(r"\b(?:serial command|motor command|simplex|one wire|s1 input)\b", edge_text)
            )
            and ("level_shifter" in source_caps or "controller" in source_caps)
        )
        if not command_input:
            continue

        target_interface = _ensure_discrete_interface(
            target,
            pin=target_pin or "S1",
            name="Simplex motor command input",
            direction="input",
            interface_role="control_input",
            interface_kind="control",
            signal_roles=["RX", "CONTROL"],
            current_role="none",
        )
        target_interface.update({
            "protocol": "uart",
            "logic_level": target_interface.get("logic_level") or "",
            "required_companion_interfaces": [],
        })
        edge.update({
            "target_interface_id": target_interface["id"],
            "to_interface_id": target_interface["id"],
            "classification": "control",
            "connection_kind": "control",
            "kind": "control",
            "primary_kind": "control",
            "wire_kind": "signal",
            "protocol": "uart",
            "link_mode": "simplex_tx",
            "direction": "output",
            "target_signal_role": "RX",
            "signal_roles": ["TX", "RX", "CONTROL"],
            "power_conductors": [],
        })
        target["uart_mode"] = "simplex_rx"
        target["link_mode"] = "simplex_rx"
        record = repair_record(
            "REPAIR.MOTOR_DRIVER_SIMPLEX_COMMAND",
            "connection",
            str(edge.get("id") or ""),
            "link_mode",
            None,
            "simplex_tx",
            0.99,
            True,
        )
        _append_repair(architecture, edge, record)

    # Mark the controller-to-translator fanout as the source side of the same
    # one-way command transport.  It is not a missing full-duplex UART pair.
    driver_command_sources = {
        _connection_endpoint_id(edge, source=True)
        for edge in edges
        if token(edge.get("link_mode")) == "simplex tx"
        and _connection_endpoint_id(edge, source=False) in components
        and "driver" in set(components[_connection_endpoint_id(edge, source=False)].get("capabilities") or [])
    }
    for edge in edges:
        target_id = _connection_endpoint_id(edge, source=False)
        target = components.get(target_id)
        if not target or "level_shifter" not in set(target.get("capabilities") or infer_capabilities(target)):
            continue
        if target_id not in driver_command_sources:
            continue
        text = token(" ".join(str(edge.get(key) or "") for key in (
            "label", "interface", "description", "source_pin", "target_pin", "from_pin", "to_pin",
        )))
        if not re.search(r"\b(?:motor uart|serial|command|tx)\b", text):
            continue
        edge.update({
            "classification": "control",
            "connection_kind": "control",
            "kind": "control",
            "primary_kind": "control",
            "wire_kind": "signal",
            "protocol": "uart",
            "link_mode": "simplex_tx",
            "direction": "output",
            "power_conductors": [],
        })



def repair_estop_coil_return_loop(architecture: MutableMapping[str, Any]) -> None:
    """Complete an explicit low-side E-stop contactor-coil return loop.

    When the graph states that an NC E-stop contact interrupts ``COIL-`` and
    exposes the companion ``COM_COIL`` terminal, the only missing conductor is
    the common return from the real battery reference.  Add that conductor
    without changing the selected high-side coil feed or contactor topology.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}
    additions: List[MutableMapping[str, Any]] = []

    ground_sources: List[Tuple[str, MutableMapping[str, Any], Mapping[str, Any]]] = []
    for component_id, component in components.items():
        if not _real_operating_source(component):
            continue
        ground = next((
            interface for interface in component.get("typed_interfaces") or []
            if isinstance(interface, Mapping) and interface.get("interface_kind") == "ground"
        ), None)
        if ground is not None:
            ground_sources.append((component_id, component, ground))
    if len(ground_sources) != 1:
        return
    source_id, source, source_ground = ground_sources[0]

    for estop_id, estop in components.items():
        caps = set(estop.get("capabilities") or infer_capabilities(estop))
        identity = token(" ".join(str(estop.get(key) or "") for key in (
            "id", "label", "name", "role", "description", "part_id",
        )))
        if "dry_contact" not in caps and not re.search(r"\b(?:e stop|estop|emergency stop)\b", identity):
            continue
        com_interface = next((
            interface for interface in estop.get("typed_interfaces") or []
            if isinstance(interface, MutableMapping)
            and re.search(r"\bcom(?:mon)?(?: coil)?\b", token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "id"))))
        ), None)
        nc_interface = next((
            interface for interface in estop.get("typed_interfaces") or []
            if isinstance(interface, MutableMapping)
            and re.search(r"\bnc(?: coil)?\b", token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "id"))))
        ), None)
        if com_interface is None or nc_interface is None:
            continue
        coil_edges = []
        for edge in connections:
            if _connection_endpoint_id(edge, source=True) != estop_id:
                continue
            if str(edge.get("source_interface_id") or edge.get("from_interface_id") or "") != str(nc_interface.get("id") or ""):
                continue
            coil_text = token(" ".join(
                str(edge.get(key) or "")
                for key in ("target_pin", "to_pin", "label", "interface", "description")
            ))
            if re.search(r"\bcoil(?: minus| return)?\b|coil-", coil_text):
                coil_edges.append(edge)
        if not coil_edges:
            continue
        already_grounded = any(
            _connection_endpoint_id(edge, source=False) == estop_id
            and str(edge.get("target_interface_id") or edge.get("to_interface_id") or "") == str(com_interface.get("id") or "")
            and _edge_has_power_conductor(edge, "return")
            for edge in connections + additions
        )
        if already_grounded:
            continue
        com_interface.update({
            "interface_kind": "ground",
            "kind": "resource",
            "family": "power",
            "interface_role": "ground_reference",
            "direction": "input",
            "current_role": "return",
            "signal_role": "GROUND",
            "signal_roles": ["GROUND", "SAFETY_LOOP_RETURN"],
            "voltage_domain": 0.0,
        })
        edge_id = _unique_connection_id(f"{source_id}_to_{estop_id}_coil_common_return", used_ids)
        new_edge = _make_power_edge(
            architecture,
            edge_id=edge_id,
            source_component=source,
            target_component=estop,
            ground=True,
            source_interface_id=str(source_ground.get("id") or ""),
            target_interface_id=str(com_interface.get("id") or ""),
            source_pin=str(source_ground.get("pin") or source_ground.get("name") or "GND"),
            target_pin=str(com_interface.get("pin") or "COM_COIL"),
            rule="REPAIR.ESTOP_COIL_COMMON_RETURN",
            reason="Completed the explicit low-side E-stop NC contactor-coil return loop to the battery reference.",
            confidence=0.99,
        )
        new_edge.update({
            "label": "ESTOP_COIL_COMMON_RETURN",
            "compatibility_status": "compatible",
            "signal_roles": ["GROUND", "SAFETY_LOOP_RETURN"],
        })
        additions.append(new_edge)
        for coil_edge in coil_edges:
            coil_edge["compatibility_status"] = "compatible"
            coil_edge["classification"] = "ground"
            coil_edge["connection_kind"] = "ground"
            coil_edge["power_conductors"] = ["return"]
    architecture["connections"] = connections + additions


def repair_connection_compatibility_metadata(architecture: MutableMapping[str, Any]) -> None:
    """Clear stale incompatibility flags after exact endpoint repair.

    Legacy compatibility status is computed before deterministic endpoint
    repair.  Re-evaluate only patterns whose physical semantics are explicit;
    unresolved datasheet-dependent motor command levels remain unverified.
    """
    for edge in architecture.get("connections") or []:
        if not isinstance(edge, MutableMapping):
            continue
        text = token(" ".join(str(edge.get(key) or "") for key in (
            "id", "label", "interface", "description", "reason", "wire",
            "source_pin", "target_pin", "from_pin", "to_pin",
        )))
        protocol = token(edge.get("protocol"))
        classification = token(edge.get("classification") or edge.get("connection_kind"))
        if protocol == "i2c" and re.search(r"\b(?:sda|scl)\b", text):
            edge["compatibility_status"] = "compatible"
        elif classification == "control" and re.search(r"\bxshut\b", text):
            edge["compatibility_status"] = "compatible"
        elif protocol == "uart" and token(edge.get("link_mode")) in {"simplex tx", "simplex_tx"}:
            edge["compatibility_status"] = "unverified"
        elif re.search(r"\b(?:estop status|e stop status|nc dry contact input)\b", text):
            edge["compatibility_status"] = "compatible"
        elif _edge_has_power_conductor(edge, "return") and re.search(
            r"\b(?:status contact common|estop coil|e stop coil|coil common return)\b", text
        ):
            edge["compatibility_status"] = "compatible"


def _ensure_discrete_interface(
    component: MutableMapping[str, Any],
    *,
    pin: str,
    name: str,
    direction: str,
    interface_role: str,
    interface_kind: str,
    signal_roles: Sequence[str],
    current_role: str = "none",
) -> MutableMapping[str, Any]:
    """Return a component-owned typed interface for one explicit terminal.

    Relay/contactor generations often declare only broad interfaces such as
    ``24 V coil`` and then connect the concrete ``COIL+``/``COIL-`` terminals.
    The explicit terminal is stronger evidence than the broad generated label,
    so create (or refine) one exact component-owned interface without inventing
    a device rating or part-specific pinout.
    """
    pin_key = token(pin).replace(" ", "")
    interfaces = component.setdefault("typed_interfaces", [])
    is_power = interface_kind in {"ground", "power_input", "power_source"}
    is_analog = interface_kind == "analog"
    is_rf = interface_kind == "rf"
    interface_family = "power" if is_power else "analog" if is_analog else "rf" if is_rf else "control"
    interface_type = "resource" if is_power else "analog" if is_analog else "rf" if is_rf else "control"
    for interface in interfaces:
        if not isinstance(interface, MutableMapping):
            continue
        values = {
            token(interface.get("pin")).replace(" ", ""),
            token(interface.get("name")).replace(" ", ""),
        }
        if pin_key and pin_key in values:
            interface.update({
                "pin": pin,
                "name": name,
                "kind": interface_type,
                "family": interface_family,
                "interface_kind": interface_kind,
                "interface_role": interface_role,
                "direction": direction,
                "current_role": current_role,
                "signal_role": signal_roles[0] if signal_roles else "",
                "signal_roles": list(signal_roles),
                "source_of_truth": "explicit_pin",
                "verification_status": interface.get("verification_status") or "unverified",
            })
            return interface

    component_id = str(component.get("id") or "component")
    interface_id = slug(f"{component_id}_{interface_role}_{pin}", f"{component_id}_interface")
    existing_ids = {str(item.get("id") or "") for item in interfaces if isinstance(item, Mapping)}
    base_id = interface_id
    suffix = 2
    while interface_id in existing_ids:
        interface_id = f"{base_id}_{suffix}"
        suffix += 1
    interface: MutableMapping[str, Any] = {
        "id": interface_id,
        "component_id": component_id,
        "name": name,
        "pin": pin,
        "family": interface_family,
        "kind": interface_type,
        "interface_kind": interface_kind,
        "interface_role": interface_role,
        "direction": direction,
        "current_role": current_role,
        "signal_role": signal_roles[0] if signal_roles else "",
        "signal_roles": list(signal_roles),
        "source_of_truth": "explicit_pin",
        "verification_status": "unverified",
        "confidence": 0.98,
        "assumptions": [],
        "uncertainty": [],
    }
    interfaces.append(interface)
    return interface


def repair_contactor_coil_control_paths(architecture: MutableMapping[str, Any]) -> None:
    """Normalize explicit safety-output-to-contactor-coil connections.

    A contactor coil is an electrically powered control input, not the
    contactor's traction ``LINE`` input and not a generic load-driver channel.
    Generated graphs frequently preserve the correct human-readable pins
    (``SAFE_OUT`` -> ``COIL+`` and ground -> ``COIL-``) while attaching those
    conductors to broad or unrelated typed interface IDs.  This repair trusts
    only those explicit terminal names and reclassifies the local edge; it does
    not assume the output topology, coil current, suppression, or ratings.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]

    def identity(component: Mapping[str, Any]) -> str:
        return token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "role", "description",
        )))

    def is_contactor(component: Mapping[str, Any]) -> bool:
        return bool(re.search(r"\b(?:contactor|traction relay|main power relay|propulsion relay)\b", identity(component)))

    def is_control_source(component: Mapping[str, Any], pin_value: str) -> bool:
        pin_text = token(pin_value).replace("_", " ")
        return bool(
            re.search(r"\b(?:safe out|safety out|coil out|contactor out|relay out|enable out|drive permission|wd ok)\b", pin_text)
            or re.search(r"\b(?:safety|watchdog|supervisor|controller|relay driver|mosfet switch)\b", identity(component))
        )

    def coil_positive(pin_value: str, edge_text: str) -> bool:
        compact = re.sub(r"[^A-Z0-9+]", "", str(pin_value or "").upper())
        return compact in {"COIL+", "COILPOS", "COILPOSITIVE"} or (
            compact == "A1" and "coil" in token(edge_text)
        )

    def coil_return(pin_value: str, edge_text: str) -> bool:
        compact = re.sub(r"[^A-Z0-9-]", "", str(pin_value or "").upper())
        return compact in {"COIL-", "COILNEG", "COILNEGATIVE"} or (
            compact == "A2" and "coil" in token(edge_text)
        )

    def is_ground_source(component: Mapping[str, Any], pin_value: str, edge_text: str) -> bool:
        source_text = token(" ".join([pin_value, edge_text, identity(component)]))
        return bool(re.search(r"\b(?:gnd|ground|return|0v|vss|battery negative|common negative)\b", source_text))

    for connection in connections:
        source_id = _connection_endpoint_id(connection, source=True)
        target_id = _connection_endpoint_id(connection, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue
        source_pin = str(connection.get("source_pin") or connection.get("from_pin") or "")
        target_pin = str(connection.get("target_pin") or connection.get("to_pin") or "")
        edge_text = " ".join(str(connection.get(key) or "") for key in (
            "id", "label", "interface", "description", "wire", "net_id", "bus_id",
        ))

        # A1/A2 are conventional coil terminals, but either terminal may be
        # switched by a safety relay or transistor.  Prefer an explicit safety
        # output/control source over the terminal-name heuristic so a valid
        # low-side coil-control path is not rewritten as ground.
        if (
            is_contactor(target)
            and (coil_positive(target_pin, edge_text) or coil_return(target_pin, edge_text))
            and is_control_source(source, source_pin)
        ):
            source_interface = _ensure_discrete_interface(
                source,
                pin=source_pin or "SAFE_OUT",
                name="Safety contactor control output",
                direction="output",
                interface_role="control_output",
                interface_kind="control",
                signal_roles=["CONTROL", "SAFETY_ENABLE"],
            )
            target_interface = _ensure_discrete_interface(
                target,
                pin=target_pin or "COIL+",
                name="Contactor coil control input",
                direction="input",
                interface_role="control_input",
                interface_kind="control",
                signal_roles=["CONTROL", "SAFETY_ENABLE"],
                current_role="sink",
            )
            previous = {
                "source_interface_id": connection.get("source_interface_id") or connection.get("from_interface_id"),
                "target_interface_id": connection.get("target_interface_id") or connection.get("to_interface_id"),
                "classification": connection.get("classification"),
            }
            connection.update({
                "source_interface_id": source_interface["id"],
                "from_interface_id": source_interface["id"],
                "target_interface_id": target_interface["id"],
                "to_interface_id": target_interface["id"],
                "classification": "control",
                "connection_kind": "control",
                "kind": "control",
                "primary_kind": "control",
                "wire_kind": "signal",
                "direction": "output",
                "signal_role": "CONTROL",
                "signal_roles": ["CONTROL", "SAFETY_ENABLE"],
                "protocol": connection.get("protocol") or "discrete_control",
            })
            record = repair_record(
                "REPAIR.CONTACTOR_COIL_CONTROL",
                "connection",
                str(connection.get("id") or ""),
                "typed_endpoints",
                previous,
                {
                    "source_interface_id": source_interface["id"],
                    "target_interface_id": target_interface["id"],
                    "classification": "control",
                },
                0.99,
                True,
            )
            _append_repair(architecture, connection, record)
            continue

        # Explicit ground/return to the contactor coil must terminate on a
        # dedicated coil-return interface rather than LINE+/main contacts.
        if is_contactor(target) and coil_return(target_pin, edge_text) and is_ground_source(source, source_pin, edge_text):
            target_interface = _ensure_discrete_interface(
                target,
                pin=target_pin or "COIL-",
                name="Contactor coil return",
                direction="input",
                interface_role="ground_reference",
                interface_kind="ground",
                signal_roles=["GROUND"],
                current_role="return",
            )
            previous = connection.get("target_interface_id") or connection.get("to_interface_id")
            connection["target_interface_id"] = target_interface["id"]
            connection["to_interface_id"] = target_interface["id"]
            connection.update({
                "classification": "ground",
                "connection_kind": "ground",
                "kind": "resource",
                "primary_kind": "resource",
                "wire_kind": "power",
                "signal_role": "GROUND",
                "signal_roles": ["GROUND"],
            })
            record = repair_record(
                "REPAIR.CONTACTOR_COIL_RETURN",
                "connection",
                str(connection.get("id") or ""),
                "target_interface_id",
                previous,
                target_interface["id"],
                0.99,
                True,
            )
            _append_repair(architecture, connection, record)
            continue

        # Normal high-side representation: independent safety output drives
        # contactor COIL+.  Do not apply to a plain fused supply feeding COIL+;
        # that may be a valid low-side switching topology.




def _component_identity(component: Mapping[str, Any]) -> str:
    return token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "type", "category", "role", "description",
    )))


def _connection_identity(connection: Mapping[str, Any]) -> str:
    return token(" ".join(str(connection.get(key) or "") for key in (
        "id", "label", "short_label", "interface", "wire", "description",
        "reason", "protocol", "from_pin", "to_pin", "source_pin", "target_pin",
    )))


def _explicit_over_air_relationship(
    connection: Mapping[str, Any],
    source: Mapping[str, Any],
    target: Mapping[str, Any],
) -> bool:
    """Recognize radiated RF without confusing onboard coax/connector paths.

    MMCX/U.FL/SMA/pigtail connections are conductive 50-ohm interconnects.
    Pilot-radio, goggles, base-station, or remote-peer relationships are
    over-air only when the relationship itself says wireless/air/LOS, or when
    an external RF peer is joined antenna-to-antenna with no physical connector
    language.
    """
    if connection.get("conductive") is False or connection.get("wirelessLink") or connection.get("nonConductiveRelationship"):
        return True
    # Auto-generated connection ids often contain a wireless MCU component id
    # (for example ``manual_controls_no_to_wireless_mcu_input``).  That is not
    # evidence that the relationship itself is radiated.  Preserve explicit
    # conductive protocol/control contracts before looking for RF wording.
    protocol = token(connection.get("protocol"))
    classification = token(connection.get("classification") or connection.get("connection_kind"))
    if protocol in {
        "dry contact", "usb", "uart", "i2c", "spi", "can", "analog",
        "gpio", "control", "pwm", "ground", "power",
    } or classification in {
        "control", "ground", "power", "analog", "usb", "uart", "i2c",
        "spi", "can", "ac power", "dc power",
    }:
        return False
    text = _connection_identity(connection)
    if re.search(r"\b(?:wireless|over air|over the air|line of sight|los link|radiated)\b", text):
        return True
    connector = bool(re.search(r"\b(?:mmcx|sma|u fl|ufl|ipex|coax|pigtail|bulkhead|50 ohm|center conductor|shield)\b", text))
    if connector:
        return False
    if re.search(r"\b(?:air link|radio link|rf link)\b", text):
        return True
    endpoint_text = " ".join((_component_identity(source), _component_identity(target)))
    external_peer = bool(re.search(r"\b(?:external|pilot radio|transmitter radio|goggles|ground receiver|base station|remote peer)\b", endpoint_text))
    antenna_to_antenna = bool(re.search(r"\b(?:antenna|rf)\b", token(str(connection.get("from_pin") or connection.get("source_pin") or "")))) and bool(
        re.search(r"\b(?:antenna|rf)\b", token(str(connection.get("to_pin") or connection.get("target_pin") or "")))
    )
    return external_peer and antenna_to_antenna


def _frequency_label(*values: Any) -> str:
    text = " ".join(str(value or "") for value in values)
    match = re.search(r"\b(2\.4|5\.8)\s*ghz\b", text, flags=re.IGNORECASE)
    return f"{match.group(1)}GHz" if match else "RF"


def _ensure_radiated_rf_interface(
    component: MutableMapping[str, Any],
    *,
    frequency: str,
    direction: str,
) -> MutableMapping[str, Any]:
    interfaces = component.setdefault("typed_interfaces", [])
    for interface in interfaces:
        roles = {token(value) for value in interface.get("signal_roles") or []}
        interface_kind = token(interface.get("interface_kind") or interface.get("kind"))
        protocol = token(interface.get("protocol"))
        if (
            token(interface.get("signal_role")) == "air link"
            or "air link" in roles
            or (interface.get("conductive") is False and (interface_kind == "rf" or protocol == "rf"))
        ):
            # Canonicalize legacy/model-authored over-air interfaces before a
            # connection binds to them.  Older payloads often declare only an
            # interface id and role; endpoint binding must never assume that a
            # physical pin/port alias is already present.
            component_id = str(component.get("id") or "component")
            interface.setdefault("component_id", component_id)
            interface.setdefault("owner_component_id", component_id)
            interface.setdefault("pin", f"{frequency} AIR")
            interface.setdefault("name", f"{frequency} radiated RF interface")
            interface.setdefault("interface_kind", "rf")
            interface.setdefault("kind", "rf")
            interface.setdefault("protocol", "rf")
            interface.setdefault("direction", direction)
            interface.setdefault("signal_role", "air_link")
            interface.setdefault("signal_roles", ["RF", "AIR_LINK"])
            interface["conductive"] = False
            return interface
    component_id = str(component.get("id") or "component")
    suffix = slug(frequency, "rf")
    used = {str(item.get("id") or "") for item in interfaces}
    base_id = f"{component_id}_rf_radiated_{suffix}"
    interface_id = base_id
    ordinal = 2
    while interface_id in used:
        interface_id = f"{base_id}_{ordinal}"
        ordinal += 1
    interface = {
        "id": interface_id,
        "component_id": component_id,
        "name": f"{frequency} radiated RF interface",
        "pin": f"{frequency} AIR",
        "interface_kind": "rf",
        "kind": "rf",
        "protocol": "rf",
        "direction": direction,
        "required": True,
        "optional": False,
        "required_for_operation": True,
        "bus_id": "",
        "net_id": "",
        "voltage_domain": "",
        "logic_level": "",
        "current_role": "none",
        "signal_role": "air_link",
        "signal_roles": ["RF", "AIR_LINK"],
        "multiplicity": 1,
        "required_companion_interfaces": [],
        "confidence": 0.99,
        "source_of_truth": "deterministic_radiated_rf_semantics",
        "verification_status": "unverified",
        "conductive": False,
        "metadata": {"radiated": True, "conductive": False, "frequency": frequency},
    }
    interfaces.append(interface)
    label = interface["name"]
    if label not in component.setdefault("interfaces", []):
        component["interfaces"].append(label)
    return interface


def repair_over_air_rf_relationships(architecture: MutableMapping[str, Any]) -> None:
    """Separate onboard conductive RF interconnects from radiated links."""
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping)
    }
    connections = [item for item in architecture.get("connections") or [] if isinstance(item, MutableMapping)]

    # Map a VTX/radio module to the explicitly attached onboard antenna through
    # a physical connector/coax relationship. This allows a remote goggles link
    # that incorrectly starts at MMCX to be retargeted to the antenna's
    # radiated interface while preserving the physical VTX-to-antenna net.
    attached_antenna: Dict[str, str] = {}
    for connection in connections:
        source_id = str(connection.get("from") or connection.get("source_component_id") or "")
        target_id = str(connection.get("to") or connection.get("target_component_id") or "")
        source = components.get(source_id, {})
        target = components.get(target_id, {})
        if _explicit_over_air_relationship(connection, source, target):
            continue
        text = _connection_identity(connection)
        if not re.search(r"\b(?:mmcx|sma|u fl|ufl|ipex|coax|pigtail|50 ohm)\b", text):
            continue
        source_is_antenna = "antenna" in _component_identity(source)
        target_is_antenna = "antenna" in _component_identity(target)
        if source_is_antenna and not target_is_antenna:
            attached_antenna[target_id] = source_id
        elif target_is_antenna and not source_is_antenna:
            attached_antenna[source_id] = target_id

    for connection in connections:
        source_id = str(connection.get("from") or connection.get("source_component_id") or "")
        target_id = str(connection.get("to") or connection.get("target_component_id") or "")
        source = components.get(source_id, {})
        target = components.get(target_id, {})
        if not _explicit_over_air_relationship(connection, source, target):
            continue

        original = {
            "from": source_id,
            "to": target_id,
            "from_interface_id": connection.get("from_interface_id") or connection.get("source_interface_id"),
            "to_interface_id": connection.get("to_interface_id") or connection.get("target_interface_id"),
            "classification": connection.get("classification"),
            "conductive": connection.get("conductive"),
        }
        frequency = _frequency_label(connection.get("label"), connection.get("interface"), connection.get("wire"), connection.get("description"))

        antenna_id = attached_antenna.get(source_id)
        if antenna_id and antenna_id in components:
            source_id = antenna_id
            source = components[antenna_id]
            connection["from"] = antenna_id
            connection["source_component_id"] = antenna_id

        source_interface = _ensure_radiated_rf_interface(source, frequency=frequency, direction="output")
        target_interface = _ensure_radiated_rf_interface(target, frequency=frequency, direction="input")
        connection.update({
            "from_interface_id": source_interface["id"],
            "source_interface_id": source_interface["id"],
            "from_pin": source_interface["pin"],
            "source_pin": source_interface["pin"],
            "to_interface_id": target_interface["id"],
            "target_interface_id": target_interface["id"],
            "to_pin": target_interface["pin"],
            "target_pin": target_interface["pin"],
            "classification": "rf_wireless",
            "connection_kind": "rf",
            "kind": "data",
            "wire_kind": "data",
            "wire_class": "rf_wireless",
            "protocol": "rf",
            "link_mode": "wireless",
            "signal_role": "air_link",
            "signal_roles": ["RF", "AIR_LINK"],
            "conductive": False,
            "wirelessLink": True,
            "nonConductiveRelationship": True,
            "power_conductors": [],
            "bus_id": f"wireless_link_{slug(connection.get('id'), 'rf')}",
            "net_id": f"wireless_link_{slug(connection.get('id'), 'rf')}",
        })
        record = repair_record(
            "REPAIR.RADIATED_RF_RELATIONSHIP",
            "connection",
            str(connection.get("id") or ""),
            "rf_semantics",
            original,
            {
                "from": connection.get("from"),
                "to": connection.get("to"),
                "classification": "rf_wireless",
                "conductive": False,
            },
            0.99,
            True,
        )
        _append_repair(architecture, connection, record)


def _voltage_domain_numbers(value: Any) -> Tuple[Optional[float], Optional[float]]:
    if isinstance(value, (int, float)):
        number = float(value)
        return number, number
    if isinstance(value, Mapping):
        lows = [value.get(key) for key in ("min_v", "minimum_v", "nominal_v", "voltage_v") if isinstance(value.get(key), (int, float))]
        highs = [value.get(key) for key in ("max_v", "maximum_v", "nominal_v", "voltage_v") if isinstance(value.get(key), (int, float))]
        return (min(map(float, lows)) if lows else None, max(map(float, highs)) if highs else None)
    text = str(value or "").replace("–", "-").replace("—", "-")
    cell = re.search(r"\b(\d+)\s*s\s*(?:-|to)\s*(\d+)\s*s\b", text, flags=re.IGNORECASE)
    if cell:
        return 3.0 * int(cell.group(1)), round(4.2 * int(cell.group(2)), 3)
    compact_cell = re.search(r"\b(\d+)\s*(?:-|to)\s*(\d+)\s*s\b", text, flags=re.IGNORECASE)
    if compact_cell:
        return 3.0 * int(compact_cell.group(1)), round(4.2 * int(compact_cell.group(2)), 3)
    single_cell = re.search(r"\b(\d+)\s*s\b", text, flags=re.IGNORECASE)
    if single_cell:
        count = int(single_cell.group(1))
        return 3.0 * count, round(4.2 * count, 3)
    rng = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*v", text, flags=re.IGNORECASE)
    if rng:
        a, b = float(rng.group(1)), float(rng.group(2))
        return min(a, b), max(a, b)
    vals = [float(item) for item in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*v\b", text, flags=re.IGNORECASE)]
    return (vals[0], vals[0]) if len(vals) == 1 else (None, None)


def _best_raw_power_domain(*values: Any) -> Any:
    """Choose the strongest explicit raw-input domain from connected evidence."""
    candidates = []
    for value in values:
        low, high = _voltage_domain_numbers(value)
        if low is None or high is None:
            continue
        candidates.append((round(float(high), 6), round(float(low), 6), isinstance(value, Mapping), value))
    if not candidates:
        return None
    high, low, _, original = max(candidates, key=lambda item: (item[0], -item[1], item[2]))
    if isinstance(original, Mapping):
        return copy.deepcopy(original)
    if abs(high - low) < 1e-9:
        return low
    return {"min_v": low, "max_v": high}


def _domains_conflict(left: Any, right: Any) -> bool:
    lmin, lmax = _voltage_domain_numbers(left)
    rmin, rmax = _voltage_domain_numbers(right)
    if None in (lmin, lmax, rmin, rmax):
        return False
    return lmax < rmin - 0.15 or rmax < lmin - 0.15


def repair_connected_power_input_voltage_metadata(architecture: MutableMapping[str, Any]) -> None:
    """Align a power-input interface with its proven connected source domain.

    This is intentionally limited to positive power edges whose target pin is
    explicitly BAT/VBAT/VIN/raw/harness. It corrects metadata contradictions
    such as an F405 BAT+ input typed as 5 V while the same canonical edge is a
    compatible raw 3-6S VBAT path. Regulated 5 V/9 V outputs remain untouched.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping)
    }
    interface_owner: Dict[str, Tuple[MutableMapping[str, Any], MutableMapping[str, Any]]] = {}
    for component in components.values():
        for interface in component.get("typed_interfaces") or []:
            if isinstance(interface, MutableMapping) and interface.get("id"):
                interface_owner[str(interface["id"])] = (component, interface)

    for connection in architecture.get("connections") or []:
        if not isinstance(connection, MutableMapping):
            continue
        if token(connection.get("classification") or connection.get("connection_kind")) not in {"positive power", "positive_power", "power"}:
            continue
        target_pin = token(" ".join(str(connection.get(key) or "") for key in (
            "to_pin", "target_pin", "label", "interface", "description",
        )))
        if not re.search(r"\b(?:bat|vbat|vin|raw|battery input|esc harness|harness power)\b", target_pin):
            continue
        source_interface_id = str(connection.get("source_interface_id") or connection.get("from_interface_id") or "")
        target_interface_id = str(connection.get("target_interface_id") or connection.get("to_interface_id") or "")
        source_pair = interface_owner.get(source_interface_id)
        target_pair = interface_owner.get(target_interface_id)
        if not source_pair or not target_pair:
            continue
        source_component, source_interface = source_pair
        target_component, target_interface = target_pair
        source_kind = token(source_interface.get("interface_kind") or source_interface.get("kind"))
        source_direction = token(source_interface.get("direction"))
        source_role = token(source_interface.get("interface_role") or source_interface.get("current_role"))
        explicit_output_domain = source_interface.get("voltage_domain")
        if (
            explicit_output_domain not in (None, "")
            and source_direction == "output"
            and (
                source_kind in {"power source", "power_source"}
                or source_role in {"source", "regulated output", "regulated_output", "power output", "power_output"}
            )
        ):
            # A converter's explicit VOUT domain is stronger than broad
            # component text such as "9-36 V input, 5 V output". The previous
            # max-domain heuristic incorrectly copied the converter input
            # range onto every downstream VIN terminal.
            source_domain = copy.deepcopy(explicit_output_domain)
        else:
            source_domain = _best_raw_power_domain(
                source_interface.get("voltage_domain"),
                connection.get("voltage_domain"),
                source_component.get("voltage"),
                source_component.get("input_voltage"),
                source_component.get("output_voltage"),
                connection.get("interface"),
                connection.get("label"),
                connection.get("description"),
                connection.get("reason"),
            )
        target_domain = target_interface.get("voltage_domain")
        if source_domain in (None, "") or not _domains_conflict(source_domain, target_domain):
            continue
        target_kind = token(target_interface.get("interface_kind") or target_interface.get("kind"))
        target_direction = token(target_interface.get("direction"))
        target_role = token(target_interface.get("interface_role"))
        if target_kind not in {"power input", "power_input", "resource"} and target_role != "source input":
            continue
        if target_direction not in {"input", "bidirectional"}:
            continue

        original_domain = copy.deepcopy(target_domain)
        target_interface["voltage_domain"] = copy.deepcopy(source_domain)
        target_interface["verification_status"] = "unverified"
        target_interface.setdefault("assumptions", []).append(
            f"Input voltage domain inherited from canonical positive-power connection {connection.get('id')}; verify the target BAT/VBAT/harness rating and pinout."
        )

        # The model often emits a second aggregate ESC-harness input interface
        # with the same stale voltage. Correct only inbound raw-power siblings;
        # never modify regulated outputs.
        for sibling in target_component.get("typed_interfaces") or []:
            if not isinstance(sibling, MutableMapping) or sibling is target_interface:
                continue
            sibling_text = token(" ".join(str(sibling.get(key) or "") for key in ("name", "pin", "id", "interface_role")))
            if not re.search(r"\b(?:esc harness|battery harness|vbat|bat|raw input)\b", sibling_text):
                continue
            if token(sibling.get("direction")) not in {"input", "bidirectional"}:
                continue
            if token(sibling.get("interface_role")) in {"regulated output", "regulated_output", "load output", "load_output"}:
                continue
            if _domains_conflict(source_domain, sibling.get("voltage_domain")):
                sibling["voltage_domain"] = copy.deepcopy(source_domain)
                sibling["verification_status"] = "unverified"

        record = repair_record(
            "REPAIR.CONNECTED_POWER_INPUT_DOMAIN",
            "interface",
            target_interface_id,
            "voltage_domain",
            original_domain,
            copy.deepcopy(source_domain),
            0.99,
            False,
        )
        _append_repair(architecture, connection, record)

    # Ground interfaces must never carry a positive signal role. This repairs
    # a second form of the same FC metadata contradiction without changing any
    # physical connection.
    for component in components.values():
        for interface in component.get("typed_interfaces") or []:
            if not isinstance(interface, MutableMapping):
                continue
            kind = token(interface.get("interface_kind") or interface.get("kind"))
            role = token(interface.get("interface_role"))
            if kind != "ground" and role != "ground reference":
                continue
            roles = list(interface.get("signal_roles") or [])
            cleaned = [value for value in roles if token(value) not in {"positive", "positive supply"}]
            if cleaned != roles:
                interface["signal_roles"] = cleaned or ["GROUND"]
                interface["signal_role"] = "GROUND"
                interface["current_role"] = "return"
                interface["voltage_domain"] = 0.0
                record = repair_record(
                    "REPAIR.GROUND_ROLE_SANITIZATION",
                    "interface",
                    str(interface.get("id") or ""),
                    "signal_roles",
                    roles,
                    interface["signal_roles"],
                    1.0,
                    False,
                )
                _append_repair(architecture, None, record)


def _power_domain_range(
    component: Mapping[str, Any],
    interface: Mapping[str, Any],
    *,
    source: bool,
) -> Tuple[Optional[float], Optional[float]]:
    """Return the strongest declared voltage range for one power terminal."""
    values: List[Any] = [
        interface.get("voltage_domain"),
        interface.get("voltage"),
        interface.get("name"),
        interface.get("pin"),
    ]
    normalized_power = ((component.get("normalized_specs") or {}).get("power") or {})
    if source:
        values.extend([
            component.get("output_voltage"),
            component.get("output_voltage_v"),
            normalized_power.get("output_voltage"),
        ])
    else:
        values.extend([
            component.get("input_voltage"),
            component.get("input_voltage_v"),
            normalized_power.get("input_voltage"),
        ])
    for value in values:
        if isinstance(value, list):
            ranges = [_voltage_domain_numbers(item) for item in value]
            ranges = [item for item in ranges if None not in item]
            if len(ranges) == 1:
                return ranges[0]
            continue
        low, high = _voltage_domain_numbers(value)
        if low is not None and high is not None:
            return float(low), float(high)

    text = str(component.get("voltage") or "")
    if "power_conversion" in set(component.get("capabilities") or infer_capabilities(component)):
        pattern = (
            r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*v\s*(?:input|in|vin)\b"
            if not source else
            r"(\d+(?:\.\d+)?)\s*v(?:\s+\d+(?:\.\d+)?\s*a)?\s*(?:output|out|vout)\b"
        )
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            if not source:
                first, second = float(match.group(1)), float(match.group(2))
                return min(first, second), max(first, second)
            value = float(match.group(1))
            return value, value
    return _voltage_domain_numbers(text)


def _ranges_overlap(
    left: Tuple[Optional[float], Optional[float]],
    right: Tuple[Optional[float], Optional[float]],
) -> bool:
    if None in (*left, *right):
        return False
    return float(left[1]) + 0.15 >= float(right[0]) and float(right[1]) + 0.15 >= float(left[0])


def _power_interface_rank(interface: Mapping[str, Any], *, source: bool) -> Tuple[int, int, str]:
    text = token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "label", "interface_role")))
    if source:
        semantic = 0 if re.search(r"\b(?:vout|out|output|load|branch|rail)\b", text) else 1
    else:
        semantic = 0 if re.search(r"\b(?:vin|input|dc in|vcc|vdd|vbat|bat)\b", text) else 1
    physical = 0 if interface.get("pin") or interface.get("physical_terminal") else 1
    return semantic, physical, str(interface.get("id") or "")


def _power_interfaces(component: Mapping[str, Any], *, source: bool) -> List[Mapping[str, Any]]:
    wanted = "power_source" if source else "power_input"
    interfaces = [item for item in component.get("typed_interfaces") or [] if isinstance(item, Mapping)]
    output = [
        interface for interface in interfaces
        if token(interface.get("interface_kind") or interface.get("kind")) in {wanted, wanted.replace("_", " ")}
    ]
    if not output:
        # Models often emit a generic `power` kind while preserving direction
        # and terminal names. Recover only semantically unambiguous VIN/VOUT
        # endpoints; never treat a controller's VCC input as a source.
        for interface in interfaces:
            kind = token(interface.get("interface_kind") or interface.get("kind"))
            direction = token(interface.get("direction") or interface.get("interface_role") or interface.get("current_role"))
            text = token(" ".join(str(interface.get(key) or "") for key in ("id", "name", "pin", "label", "interface_role")))
            if kind not in {"power", "power rail", "dc power", "electrical", ""}:
                continue
            if source:
                semantic = bool(re.search(r"\b(?:vout|output|load out|rail out|dc out)\b", text))
                directional = direction in {"out", "output", "source", "provider"}
            else:
                semantic = bool(re.search(r"\b(?:vin|input|dc in|vcc|vdd|vbat|bat in|supply in)\b", text))
                directional = direction in {"in", "input", "sink", "consumer"}
            if semantic or directional:
                output.append(interface)
    return sorted(output, key=lambda item: _power_interface_rank(item, source=source))


def _ground_interfaces(component: Mapping[str, Any], *, output_preferred: bool = False) -> List[Mapping[str, Any]]:
    grounds = [
        interface for interface in component.get("typed_interfaces") or []
        if isinstance(interface, Mapping)
        and token(interface.get("interface_kind") or interface.get("kind")) == "ground"
    ]

    def rank(interface: Mapping[str, Any]) -> Tuple[int, int, str]:
        text = token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "label", "interface_role")))
        output_match = bool(re.search(r"\b(?:vout|out|output|load)\b", text))
        generic = bool(re.search(r"\b(?:gnd|ground|return|vss|0v)\b", text))
        return (
            0 if output_preferred and output_match else 1 if generic else 2,
            0 if interface.get("pin") or interface.get("physical_terminal") else 1,
            str(interface.get("id") or ""),
        )

    return sorted(grounds, key=rank)



def _positive_endpoint_candidate(
    component: Mapping[str, Any],
    *,
    source: bool,
    current_interface_id: str,
) -> Optional[Mapping[str, Any]]:
    """Return one unambiguous positive-power terminal for an edge endpoint.

    Generated graphs occasionally bind a positive supply edge to BAT-/GND on
    the source side or to VOUT on the target side.  The connection semantics
    are stronger than that stale endpoint id.  Rebind only when the component
    exposes one clearly ranked positive source/output or input terminal.
    """
    candidates: List[Mapping[str, Any]] = []
    for interface in _power_interfaces(component, source=source):
        interface_id = str(interface.get("id") or "")
        if interface_id and interface_id == current_interface_id:
            continue
        kind = token(interface.get("interface_kind") or interface.get("kind"))
        direction = token(interface.get("direction"))
        role = token(interface.get("interface_role") or interface.get("current_role"))
        endpoint_text = token(" ".join(str(interface.get(key) or "") for key in (
            "id", "name", "pin", "label", "interface_role",
        )))
        if kind == "ground" or re.search(r"\b(?:gnd|ground|return|vss|0v|bat-|b-)\b", endpoint_text):
            continue
        if source:
            if direction in {"input", "in", "sink", "consumer"}:
                continue
            if role in {"source input", "power input", "load input"}:
                continue
        else:
            if direction in {"output", "out", "source", "provider"}:
                continue
            if role in {"regulated output", "load output", "power output"}:
                continue
        candidates.append(interface)

    if not candidates:
        return None
    candidates = sorted(candidates, key=lambda item: _power_interface_rank(item, source=source))
    if len(candidates) == 1:
        return candidates[0]

    # Accept the top candidate only when its semantic/physical rank is strictly
    # better than the runner-up.  Otherwise the pinout is genuinely ambiguous.
    first_rank = _power_interface_rank(candidates[0], source=source)[:2]
    second_rank = _power_interface_rank(candidates[1], source=source)[:2]
    return candidates[0] if first_rank < second_rank else None


def _positive_endpoint_is_invalid(
    component: Mapping[str, Any],
    interface: Optional[Mapping[str, Any]],
    *,
    source: bool,
) -> bool:
    if not interface:
        return False
    kind = token(interface.get("interface_kind") or interface.get("kind"))
    direction = token(interface.get("direction"))
    role = token(interface.get("interface_role") or interface.get("current_role"))
    endpoint_text = token(" ".join(str(interface.get(key) or "") for key in (
        "id", "name", "pin", "label", "interface_role",
    )))
    low, high = _voltage_domain_numbers(interface.get("voltage_domain"))
    exact_zero = low is not None and high is not None and abs(float(low)) < 1e-9 and abs(float(high)) < 1e-9
    ground_semantics = bool(
        kind == "ground"
        or exact_zero
        or re.search(r"\b(?:gnd|ground|return|vss|0v|bat-|b-)\b", endpoint_text)
    )
    if ground_semantics:
        return True
    if source:
        return direction in {"input", "in", "sink", "consumer"} or role in {
            "source input", "power input", "load input",
        }
    return direction in {"output", "out", "source", "provider"} or role in {
        "regulated output", "load output", "power output",
    }


def repair_positive_power_endpoint_bindings(architecture: MutableMapping[str, Any]) -> None:
    """Correct stale BAT-/GND and converter-output bindings on positive edges.

    This pass does not invent a voltage or a terminal.  It only replaces an
    impossible positive-power endpoint when the owning component has one
    unambiguous positive source/output or input terminal.  It fixes failures
    such as a battery BAT- interface being compared with a regulator VOUT and
    reported as a 0 V-to-12 V incompatibility.
    """
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping)
    }
    interface_owner: Dict[str, Tuple[MutableMapping[str, Any], MutableMapping[str, Any]]] = {}
    for component in components.values():
        for interface in component.get("typed_interfaces") or []:
            if isinstance(interface, MutableMapping) and interface.get("id"):
                interface_owner[str(interface.get("id"))] = (component, interface)

    for connection in architecture.get("connections") or []:
        if not isinstance(connection, MutableMapping):
            continue
        classification = token(connection.get("classification") or connection.get("connection_kind"))
        conductors = set(connection.get("power_conductors") or [])
        if classification not in {"positive power", "positive_power", "power"} and "positive" not in conductors:
            continue

        for source in (True, False):
            component_field = "source_component_id" if source else "target_component_id"
            legacy_component_field = "from" if source else "to"
            interface_field = "source_interface_id" if source else "target_interface_id"
            legacy_interface_field = "from_interface_id" if source else "to_interface_id"
            pin_field = "source_pin" if source else "target_pin"
            legacy_pin_field = "from_pin" if source else "to_pin"

            component_id = str(connection.get(component_field) or connection.get(legacy_component_field) or "")
            component = components.get(component_id)
            if not component:
                continue
            current_id = str(connection.get(interface_field) or connection.get(legacy_interface_field) or "")
            current_pair = interface_owner.get(current_id)
            current_interface = current_pair[1] if current_pair and current_pair[0] is component else None
            if not _positive_endpoint_is_invalid(component, current_interface, source=source):
                continue

            replacement = _positive_endpoint_candidate(
                component,
                source=source,
                current_interface_id=current_id,
            )
            if not replacement:
                continue
            replacement_id = str(replacement.get("id") or "")
            replacement_pin = str(replacement.get("pin") or replacement.get("name") or "")
            original = {
                "interface_id": current_id,
                "pin": connection.get(pin_field) or connection.get(legacy_pin_field),
            }
            connection[interface_field] = replacement_id
            connection[legacy_interface_field] = replacement_id
            if replacement_pin:
                connection[pin_field] = replacement_pin
                connection[legacy_pin_field] = replacement_pin
            connection["classification"] = "positive_power"
            connection["connection_kind"] = "positive_power"
            connection["wire_kind"] = "power"
            connection["power_conductors"] = ["positive"]
            connection["compatibility_status"] = "unverified"
            repaired = {"interface_id": replacement_id, "pin": replacement_pin}
            _append_repair(architecture, connection, repair_record(
                "REPAIR.POSITIVE_POWER_ENDPOINT_BINDING",
                "connection",
                str(connection.get("id") or "positive_power_edge"),
                "source_endpoint" if source else "target_endpoint",
                original,
                repaired,
                0.995,
                True,
            ))

def _operating_input_ground(component: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """Select the return terminal associated with the component's live input.

    Non-isolated converters commonly expose both VIN- and VOUT-.  Requiring
    exactly one ground interface caused those converters to be skipped while
    every downstream load was repaired.  Prefer VIN-/GND_IN/BAT- for the
    converter itself, then a generic GND, and only then an output return.
    """
    grounds = _ground_interfaces(component)
    if not grounds:
        return None

    def score(interface: Mapping[str, Any]) -> Tuple[int, int, str]:
        text = token(" ".join(str(interface.get(key) or "") for key in (
            "id", "name", "pin", "label", "interface_role",
        )))
        input_return = bool(re.search(
            r"\b(?:vin|input|source|bat|battery|dc in|supply in)[ _+-]*(?:-|neg|negative|return|gnd)?\b",
            text,
        )) or bool(re.search(r"\b(?:vin-|vin neg|gnd in|input return|bat-|b-)\b", text))
        output_return = bool(re.search(r"\b(?:vout-|out neg|gnd out|output return|load return)\b", text))
        generic = bool(re.search(r"\b(?:gnd|ground|return|vss|0v)\b", text))
        return (0 if input_return else 2 if generic and not output_return else 4,
                0 if interface.get("pin") or interface.get("physical_terminal") else 1,
                str(interface.get("id") or ""))

    return sorted(grounds, key=score)[0]


def _has_positive_input(connections: Sequence[Mapping[str, Any]], target_id: str) -> bool:
    return any(
        _connection_endpoint_id(edge, source=False) == target_id
        and _edge_has_power_conductor(edge, "positive")
        and not _hbridge_single_conductor(edge)
        and not _hbridge_output_bundle(edge)
        for edge in connections
    )


def _has_return_connection(connections: Sequence[Mapping[str, Any]], target_id: str) -> bool:
    # Return reachability is directional at the load boundary.  A host-side USB
    # or CSI bundle incident on a component must not count as that host's own
    # operating return merely because the edge contains a return conductor.
    return any(
        _connection_endpoint_id(edge, source=False) == target_id
        and _edge_has_power_conductor(edge, "return")
        for edge in connections
    )


def _real_power_source(component: Mapping[str, Any]) -> bool:
    # Compatibility alias retained for the provider-ranking code.  The shared
    # predicate deliberately excludes dock/charger lifecycle nodes.
    return _real_operating_source(component)


def _provider_is_energized(
    component_id: str,
    component: Mapping[str, Any],
    components: Mapping[str, MutableMapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> bool:
    if _real_power_source(component):
        return True
    positive_roots = _positive_power_roots_for_node(component_id, components, connections)
    if not positive_roots:
        return False
    caps = set(component.get("capabilities") or infer_capabilities(component))
    requirements = component.get("power_requirements") or {}
    if "power_conversion" in caps or requirements.get("requires_return"):
        return bool(_return_roots_for_node(component_id, components, connections))
    return True


def _provider_rank(component: Mapping[str, Any], target: Mapping[str, Any]) -> int:
    category = normalize_category(component)
    caps = set(component.get("capabilities") or infer_capabilities(component))
    target_caps = set(target.get("capabilities") or infer_capabilities(target))
    target_is_converter = "power_conversion" in target_caps

    # Converter inputs should normally originate from the raw battery,
    # protection, or distribution path.  Do not silently cascade one regulated
    # output into another wide-range converter merely because the numerical
    # ranges happen to overlap while a real source is available.
    if target_is_converter:
        if category == "power_distribution" or caps & {"overcurrent_protection", "power_switching"}:
            return 0
        if _real_power_source(component):
            return 1
        if "power_conversion" in caps:
            return 4
    else:
        if "power_conversion" in caps:
            return 0
        if category in {"power_distribution", "regulator"} or "power distribution" in token(component.get("type")):
            return 1
        if caps & {"overcurrent_protection", "power_switching"}:
            return 2
        if _real_power_source(component):
            return 3
    if "controller" in caps:
        return 5
    return 6


def _return_provider(
    provider_id: str,
    provider: MutableMapping[str, Any],
    components: Mapping[str, MutableMapping[str, Any]],
    connections: Sequence[Mapping[str, Any]],
) -> Optional[Tuple[MutableMapping[str, Any], Mapping[str, Any]]]:
    grounds = _ground_interfaces(provider, output_preferred=True)
    if grounds and (_real_power_source(provider) or _return_roots_for_node(provider_id, components, connections)):
        return provider, grounds[0]

    roots = _positive_power_roots_for_node(provider_id, components, connections)
    if _real_power_source(provider):
        roots.add(provider_id)
    if len(roots) != 1:
        return None
    root = components.get(next(iter(roots)))
    if not root:
        return None
    root_grounds = _ground_interfaces(root, output_preferred=True)
    return (root, root_grounds[0]) if root_grounds else None


def repair_standard_usb_host_power(architecture: MutableMapping[str, Any]) -> None:
    """Represent ordinary USB host/device VBUS and return conductors.

    Generated system architectures often include the correct Jetson/computer to
    camera or LiDAR USB relationship but describe it only as ``USB data``. A
    standard host/device cable carries VBUS and GND unless it is explicitly
    data-only, no-VBUS, or self-powered. This repair preserves the data link,
    orients the physical relationship host -> device, and marks the power
    conductors without claiming that current capacity or connector revision has
    been verified.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }

    def endpoint_interface(component: Mapping[str, Any], edge: Mapping[str, Any], source: bool) -> Mapping[str, Any]:
        wanted = str(
            edge.get("source_interface_id" if source else "target_interface_id")
            or edge.get("from_interface_id" if source else "to_interface_id")
            or ""
        )
        return next((
            interface for interface in component.get("typed_interfaces") or []
            if isinstance(interface, Mapping) and str(interface.get("id") or "") == wanted
        ), {})

    def host_score(component: Mapping[str, Any], interface: Mapping[str, Any]) -> int:
        caps = set(component.get("capabilities") or infer_capabilities(component))
        text = token(" ".join(str(value or "") for value in (
            component.get("id"), component.get("label"), component.get("name"),
            component.get("type"), component.get("role"), interface.get("name"),
            interface.get("pin"), interface.get("interface_role"),
        )))
        score = 0
        if "protocol_host" in caps:
            score += 8
        if caps & {"controller", "compute", "single_board_computer"}:
            score += 4
        if re.search(r"\b(?:usb host|host port|jetson|raspberry pi|single board computer|companion computer|industrial pc)\b", text):
            score += 6
        if re.search(r"\b(?:camera|lidar|sensor|peripheral|usb device)\b", text):
            score -= 4
        return score

    def device_score(component: Mapping[str, Any], interface: Mapping[str, Any]) -> int:
        caps = set(component.get("capabilities") or infer_capabilities(component))
        text = token(" ".join(str(value or "") for value in (
            component.get("id"), component.get("label"), component.get("name"),
            component.get("type"), component.get("role"), interface.get("name"),
            interface.get("pin"), interface.get("interface_role"),
        )))
        score = 0
        if "protocol_device" in caps:
            score += 6
        if caps & {"sensor", "camera"}:
            score += 4
        if re.search(r"\b(?:usb device|camera|lidar|sensor|peripheral)\b", text):
            score += 6
        if re.search(r"\b(?:usb host|host port|jetson|single board computer|companion computer)\b", text):
            score -= 5
        return score

    for edge in architecture.get("connections") or []:
        if not isinstance(edge, MutableMapping):
            continue
        edge_text = token(" ".join(str(edge.get(key) or "") for key in (
            "protocol", "label", "interface", "description", "from_pin", "to_pin", "wire",
        )))
        if token(edge.get("protocol")) != "usb" and not re.search(r"\busb\b", edge_text):
            continue
        if re.search(r"\b(?:data[ -]?only|no[ -]?vbus|self[ -]?powered usb|usb isolator without power)\b", edge_text):
            continue

        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        source_component = components.get(source_id)
        target_component = components.get(target_id)
        if not source_component or not target_component:
            continue
        source_interface = endpoint_interface(source_component, edge, True)
        target_interface = endpoint_interface(target_component, edge, False)
        source_host = host_score(source_component, source_interface)
        target_host = host_score(target_component, target_interface)
        source_device = device_score(source_component, source_interface)
        target_device = device_score(target_component, target_interface)

        if source_host > target_host and target_device > source_device:
            host_id, device_id = source_id, target_id
        elif target_host > source_host and source_device > target_device:
            host_id, device_id = target_id, source_id
        else:
            # Ambiguous USB peer/OTG links remain data-only until the host role
            # is explicit; do not invent a power direction.
            continue
        device = components[device_id]
        device_self_powered = bool(
            device.get("self_powered")
            or "self_powered" in set(device.get("capabilities") or [])
        )

        if host_id != source_id:
            for left, right in (
                ("from", "to"), ("source_component_id", "target_component_id"),
                ("from_interface_id", "to_interface_id"), ("source_interface_id", "target_interface_id"),
                ("from_pin", "to_pin"), ("source_pin", "target_pin"),
            ):
                edge[left], edge[right] = edge.get(right), edge.get(left)
            source_id, target_id = host_id, device_id

        # A USB relationship is one standardized cable/bundle, not a vague
        # protocol tag.  Preserve a single logical connection while recording
        # the mandatory conductor contract so the validator can prove both
        # endpoints have D+/D- and a shared cable reference.  VBUS is included
        # only for a bus-powered device; a self-powered peripheral still needs
        # D+/D- and cable ground but must not be treated as powered by the host.
        existing_roles = {str(role).upper() for role in edge.get("signal_roles") or []}
        required_roles = {"D+", "D-", "GROUND"}
        if not device_self_powered:
            required_roles.add("VBUS")
        before_roles = sorted(existing_roles)
        edge["signal_roles"] = sorted(existing_roles | required_roles)

        raw_members = edge.get("member_wires")
        if isinstance(raw_members, str):
            member_wires = [part.strip() for part in re.split(r"[,;/]", raw_members) if part.strip()]
        elif isinstance(raw_members, (list, tuple, set)):
            member_wires = [str(part) for part in raw_members if str(part).strip()]
        else:
            member_wires = []
        canonical_members = ["USB_D+", "USB_D-", "USB_GND"]
        if not device_self_powered:
            canonical_members.append("USB_VBUS")
        seen_members = {token(item) for item in member_wires}
        for member in canonical_members:
            if token(member) not in seen_members:
                member_wires.append(member)
                seen_members.add(token(member))
        edge["member_wires"] = member_wires
        edge["protocol"] = "usb"
        edge["classification"] = "data"
        edge["wire_kind"] = "data"
        edge["composite_usb_bundle"] = True
        edge["usb_bundle_verification_status"] = "unverified"

        conductors = set(edge.get("power_conductors") or [])
        before = sorted(conductors)
        if device_self_powered:
            # Cable ground is represented in the USB signal bundle, but it is
            # not the device's operating-power return.
            conductors.discard("positive")
        else:
            conductors.update({"positive", "return"})
            edge["composite_power_transport"] = "usb_host_power"
            edge["usb_power_verification_status"] = "unverified"
        edge["power_conductors"] = sorted(conductors)
        assumption = (
            "Standard USB host/device D+/D-/GND bundle is represented; the peripheral is self-powered, so verify cable ground, connector revision, and power-role isolation."
            if device_self_powered else
            "Standard USB host/device D+/D-/VBUS/GND bundle is represented; verify host port current, cable, connector revision, and any alternate self-powered mode."
        )
        assumptions = edge.setdefault("assumptions", [])
        if assumption not in assumptions:
            assumptions.append(assumption)
        if before != edge["power_conductors"] or before_roles != edge["signal_roles"]:
            record = repair_record(
                "REPAIR.STANDARD_USB_BUNDLE_CONTRACT",
                "connection",
                str(edge.get("id") or "usb_link"),
                "usb_conductor_contract",
                {"signal_roles": before_roles, "power_conductors": before},
                {"signal_roles": edge["signal_roles"], "power_conductors": edge["power_conductors"]},
                0.98,
                True,
            )
            _append_repair(architecture, edge, record)


def repair_unique_compatible_power_tree(architecture: MutableMapping[str, Any]) -> None:
    """Close omitted positive/return fanout when one compatible rail is provable.

    The model often returns all required batteries, converters, controllers,
    and sensors but omits routine harness conductors.  This pass does not invent
    a voltage, part, or alternate topology: it adds an edge only when the target
    exposes one explicit input domain and exactly one best-ranked energized
    provider exposes an overlapping output domain.  Every inferred edge remains
    unverified and carries repair provenance for human review.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        connection for connection in architecture.get("connections") or []
        if isinstance(connection, MutableMapping)
    ]
    used_ids = {str(connection.get("id") or "") for connection in connections}

    # A few passes are enough for source -> distribution/converter -> load.
    for _ in range(4):
        changed = False
        for target_id, target in sorted(components.items()):
            # A real battery/source can legitimately expose charge or sense
            # inputs in addition to its operating output. Do not back-feed that
            # source from a downstream regulated rail while completing the live
            # operating power tree.
            if _real_power_source(target):
                continue
            target_inputs = _power_interfaces(target, source=False)
            if not target_inputs or _has_positive_input(connections, target_id):
                continue
            target_interface = target_inputs[0]
            target_range = _power_domain_range(target, target_interface, source=False)
            if None in target_range:
                continue

            candidates: List[Tuple[int, str, MutableMapping[str, Any], Mapping[str, Any]]] = []
            for provider_id, provider in components.items():
                if provider_id == target_id or not _provider_is_energized(provider_id, provider, components, connections):
                    continue
                matching_outputs = [
                    interface for interface in _power_interfaces(provider, source=True)
                    if _ranges_overlap(
                        _power_domain_range(provider, interface, source=True),
                        target_range,
                    )
                ]
                if not matching_outputs:
                    continue
                candidates.append((
                    _provider_rank(provider, target),
                    provider_id,
                    provider,
                    matching_outputs[0],
                ))
            if not candidates:
                continue
            best_rank = min(item[0] for item in candidates)
            best = [item for item in candidates if item[0] == best_rank]
            # Multiple equal-quality providers represent a real architecture
            # choice; keep that ambiguity visible instead of guessing.
            if len({item[1] for item in best}) != 1:
                continue
            _, provider_id, provider, provider_interface = best[0]
            target_ground = _operating_input_ground(target)
            return_provider = _return_provider(provider_id, provider, components, connections)
            requirements = target.get("power_requirements") or {}
            if requirements.get("requires_return") and (target_ground is None or return_provider is None):
                continue

            positive_id = _unique_connection_id(f"{provider_id}_to_{target_id}_inferred_supply", used_ids)
            positive = _make_power_edge(
                architecture,
                edge_id=positive_id,
                source_component=provider,
                target_component=target,
                ground=False,
                source_interface_id=str(provider_interface.get("id") or ""),
                target_interface_id=str(target_interface.get("id") or ""),
                source_pin=str(provider_interface.get("pin") or provider_interface.get("name") or "VOUT"),
                target_pin=str(target_interface.get("pin") or target_interface.get("name") or "VIN"),
                rule="REPAIR.UNIQUE_COMPATIBLE_POWER_SUPPLY",
                reason=(
                    "Completed the omitted positive-supply conductor using the only best-ranked "
                    "energized rail whose declared voltage overlaps this input. Verify current, "
                    "connector, protection, and thermal margins before procurement."
                ),
                confidence=0.96,
            )
            source_range = _power_domain_range(provider, provider_interface, source=True)
            if source_range[0] is not None and source_range[1] is not None:
                voltage = source_range[0] if abs(float(source_range[1]) - float(source_range[0])) <= 0.15 else None
                if voltage is not None:
                    rail = f"{voltage:g}V".replace(".", "V")
                    positive["label"] = f"{rail}_OPERATING_SUPPLY"
                    positive["net_id"] = f"rail_{rail.lower()}"
            positive["compatibility_status"] = "compatible"
            connections.append(positive)

            if target_ground is not None and return_provider is not None and not _has_return_connection(connections, target_id):
                ground_component, ground_interface = return_provider
                return_id = _unique_connection_id(f"{ground_component.get('id')}_to_{target_id}_inferred_return", used_ids)
                return_edge = _make_power_edge(
                    architecture,
                    edge_id=return_id,
                    source_component=ground_component,
                    target_component=target,
                    ground=True,
                    source_interface_id=str(ground_interface.get("id") or ""),
                    target_interface_id=str(target_ground.get("id") or ""),
                    source_pin=str(ground_interface.get("pin") or ground_interface.get("name") or "GND"),
                    target_pin=str(target_ground.get("pin") or target_ground.get("name") or "GND"),
                    rule="REPAIR.UNIQUE_COMPATIBLE_POWER_RETURN",
                    reason=(
                        "Completed the omitted return conductor to the same single source reference "
                        "that energizes the selected positive rail."
                    ),
                    confidence=0.98,
                )
                return_edge["compatibility_status"] = "compatible"
                connections.append(return_edge)
            changed = True
        if not changed:
            break
    architecture["connections"] = connections


def repair_unique_root_common_returns(architecture: MutableMapping[str, Any]) -> None:
    """Close an omitted common return when one upstream source is provable.

    Generated rover architectures often contain a complete positive tree such
    as battery -> regulator -> controller/sensor while dropping the parallel
    common return.  Earlier repair passes required every intermediate provider
    to already have a proven return, so one missing converter GND could prevent
    the compiler from grounding every downstream module.  This pass uses the
    already represented positive path as the authority: when it reaches exactly
    one real source, the target exposes exactly one GND endpoint, and no
    isolation is declared, adding the matching source-reference conductor is a
    bounded topology completion rather than an invented hardware choice.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}
    additions: List[MutableMapping[str, Any]] = []

    for target_id, target in components.items():
        caps = set(target.get("capabilities") or infer_capabilities(target))
        if _real_operating_source(target) or caps & {
            "passive", "dry_contact", "charging_only", "battery_charger",
            "self_powered", "external_interface", "mechanical_structure",
            "assembly_support", "bench_tool",
        }:
            continue
        requirements = target.get("power_requirements") or {}
        if not (requirements.get("requires_return") or "requires_return" in caps):
            continue
        identity = token(" ".join(str(target.get(key) or "") for key in (
            "id", "label", "name", "role", "description", "type", "category",
        )))
        if re.search(r"\b(?:galvanically isolated|isolated dc|isolated converter|floating output)\b", identity):
            continue
        if _return_roots_for_node(target_id, components, connections + additions):
            continue
        roots = _positive_power_roots_for_node(target_id, components, connections + additions)
        if len(roots) != 1:
            continue
        root_id = next(iter(roots))
        root = components.get(root_id)
        if not root:
            continue
        target_ground = _operating_input_ground(target)
        root_grounds = _ground_interfaces(root, output_preferred=True)
        if target_ground is None or not root_grounds:
            continue
        root_ground = root_grounds[0]
        edge_id = _unique_connection_id(f"{root_id}_to_{target_id}_common_return", used_ids)
        edge = _make_power_edge(
            architecture,
            edge_id=edge_id,
            source_component=root,
            target_component=target,
            ground=True,
            source_interface_id=str(root_ground.get("id") or ""),
            target_interface_id=str(target_ground.get("id") or ""),
            source_pin=str(root_ground.get("pin") or root_ground.get("name") or "GND"),
            target_pin=str(target_ground.get("pin") or target_ground.get("name") or "GND"),
            rule="REPAIR.UNIQUE_ROOT_COMMON_RETURN",
            reason=(
                "Completed the omitted common return to the only real source reached by the "
                "component's represented positive-supply path. Verify conductor gauge, branch "
                "protection, connector assignment, and any isolation requirement before release."
            ),
            confidence=0.97,
        )
        edge["compatibility_status"] = "compatible"
        edge["net_id"] = str(root_ground.get("net_id") or "common_return")
        additions.append(edge)

    architecture["connections"] = connections + additions


_SMART_INTEGRATED_ACTUATOR_RE = re.compile(
    r"\b(?:myactuator|rmd[- _]?[a-z0-9]+|dynamixel|smart\s+(?:can|serial)?\s*servo|"
    r"can\s+servo|integrated\s+(?:drive|driver)\s+(?:motor|actuator)|servo\s+motor\s+with\s+drive)\b",
    re.IGNORECASE,
)


def _append_component_pin(component: MutableMapping[str, Any], pin: str) -> None:
    pins = component.setdefault("pins", [])
    if not isinstance(pins, list):
        pins = [pins]
        component["pins"] = pins
    normalized = {token(item.get("pin") if isinstance(item, Mapping) else item).replace(" ", "") for item in pins}
    if token(pin).replace(" ", "") not in normalized:
        pins.append(pin)


def _generic_control_edge(
    *,
    edge_id: str,
    source_component: Mapping[str, Any],
    target_component: Mapping[str, Any],
    source_interface: Mapping[str, Any],
    target_interface: Mapping[str, Any],
    source_pin: str,
    target_pin: str,
    protocol: str,
    signal_role: str,
    label: str,
    reason: str,
    compatibility_status: str = "compatible",
) -> MutableMapping[str, Any]:
    source_id = str(source_component.get("id") or "")
    target_id = str(target_component.get("id") or "")
    return {
        "id": edge_id,
        "from": source_id,
        "to": target_id,
        "source_component_id": source_id,
        "target_component_id": target_id,
        "source_interface_id": str(source_interface.get("id") or ""),
        "target_interface_id": str(target_interface.get("id") or ""),
        "from_interface_id": str(source_interface.get("id") or ""),
        "to_interface_id": str(target_interface.get("id") or ""),
        "source_pin": source_pin,
        "target_pin": target_pin,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "classification": "control",
        "connection_kind": "control",
        "kind": "control",
        "primary_kind": "control",
        "wire_kind": "data",
        "protocol": protocol,
        "signal_role": signal_role,
        "signal_roles": [signal_role],
        "label": label,
        "display_label": label,
        "net_id": label,
        "bus_id": "can_bus" if protocol == "can" else "",
        "compatibility_status": compatibility_status,
        "verification_status": "requires_confirmation",
        "reason": reason,
        "assumptions": [
            "Verify exact terminal numbering, logic levels, contact rating, and harness pinout from selected documentation."
        ],
        "repair_provenance": [],
    }



def _architecture_context_text(architecture: Mapping[str, Any]) -> str:
    """Return one normalized blob containing product and requirement context.

    The architecture schema has evolved across saved projects, so source
    obligations must inspect every stable requirement-bearing field instead of
    assuming the original user prompt survived under one exact key.
    """
    values: List[str] = []
    for key in (
        "title", "name", "summary", "description", "intent", "project_type",
        "assumptions", "requirements", "functional_requirements",
        "mission_requirements", "constraints", "design_constraints",
        "architecture_prompt", "user_prompt", "original_prompt",
    ):
        value = architecture.get(key)
        if value not in (None, "", [], {}):
            values.append(str(value))
    for collection_key in ("components", "materials"):
        for item in architecture.get(collection_key) or []:
            if not isinstance(item, Mapping):
                continue
            values.append(" ".join(str(item.get(field) or "") for field in (
                "id", "label", "name", "exact_part", "type", "category",
                "role", "description", "why", "notes", "voltage",
            )))
    return token(" ".join(values))


def _voltage_candidates_from_value(value: Any) -> Set[float]:
    values: Set[float] = set()
    if isinstance(value, Mapping):
        for key in ("nominal_v", "min_v", "max_v", "value", "voltage"):
            raw = value.get(key)
            if raw not in (None, ""):
                try:
                    values.add(float(raw))
                except (TypeError, ValueError):
                    values.update(_declared_voltage_values(raw))
        values.update(_declared_voltage_values(value.get("rail"), value.get("label")))
    else:
        values.update(_declared_voltage_values(value))
    return {number for number in values if 0.5 <= number <= 1000.0}


def _infer_operating_source_voltage(architecture: Mapping[str, Any]) -> Optional[float]:
    """Infer only the primary bus voltage, never a catalog source selection.

    High-power/root components receive more weight than downstream logic loads,
    preventing a fleet of 3.3 V sensors from making a 24 V mobile platform look
    like a 3.3 V system. Nominal input values outrank tolerance endpoints.
    """
    scores: Dict[float, int] = {}

    def add(value: float, score: int) -> None:
        if 0.5 <= float(value) <= 1000.0:
            rounded = round(float(value), 2)
            scores[rounded] = scores.get(rounded, 0) + score

    for component in architecture.get("components") or []:
        if not isinstance(component, Mapping) or not _required_live_component(component):
            continue
        if _real_operating_source(component) or _charging_lifecycle_only(component):
            continue
        caps = _effective_capabilities(component)
        if caps & {"passive", "dry_contact", "assembly_support", "bench_tool", "mechanical_structure"}:
            continue
        weight = 1
        if caps & {"actuator", "inductive_load", "driver", "power_switching", "overcurrent_protection"}:
            weight = 8
        elif caps & {"power_distribution", "power_conversion"}:
            weight = 6
        elif caps & {"controller", "protocol_host", "computer"}:
            weight = 3

        identity_values = _declared_voltage_values(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "exact_part", "voltage", "role", "description",
        )))
        for value in identity_values:
            add(value, weight * 2)
        for value in _voltage_candidates_from_value(component.get("power_requirements")):
            add(value, weight)

        for interface in component.get("typed_interfaces") or []:
            if not isinstance(interface, Mapping):
                continue
            if token(interface.get("interface_kind")) not in {"power input", "power_input", "power"}:
                continue
            domain = interface.get("voltage_domain")
            if isinstance(domain, Mapping) and domain.get("nominal_v") not in (None, ""):
                try:
                    add(float(domain.get("nominal_v")), weight * 4)
                except (TypeError, ValueError):
                    pass
            else:
                for value in _voltage_candidates_from_value(domain):
                    add(value, weight)
            for value in _voltage_candidates_from_value(interface.get("voltage")):
                add(value, weight * 2)
            for value in _declared_voltage_values(interface.get("name"), interface.get("pin"), interface.get("label")):
                add(value, weight)

    if not scores:
        for value in _declared_voltage_values(_architecture_context_text(architecture)):
            add(value, 1)
    if not scores:
        return None
    # Prefer the most strongly evidenced domain; on a tie, the higher domain is
    # normally the primary bus while lower values are converted logic rails.
    return sorted(scores.items(), key=lambda item: (-item[1], -item[0]))[0][0]


def _source_root_candidates(
    components: Mapping[str, MutableMapping[str, Any]],
    connections: Sequence[MutableMapping[str, Any]],
    source_id: str,
) -> List[MutableMapping[str, Any]]:
    ranked: List[Tuple[int, int, str, MutableMapping[str, Any]]] = []
    smart_actuator_ids = {
        component_id
        for component_id, item in components.items()
        if _required_live_component(item)
        and re.search(
            r"\b(?:integrated (?:can|serial) (?:servo|motor)|smart (?:servo|motor|actuator)|"
            r"can (?:servo|motor|actuator)|dynamixel|rmd(?:-x)?|myactuator)\b",
            token(" ".join(str(item.get(key) or "") for key in (
                "id", "label", "name", "exact_part", "type", "category", "role", "description",
            ))),
        )
    }
    for component_id, component in components.items():
        if component_id == source_id or not _required_live_component(component):
            continue
        if _charging_lifecycle_only(component):
            continue
        caps = _effective_capabilities(component)
        # A series fuse, breaker, contactor power pole, or distribution block
        # may be electrically passive yet is exactly the correct first root of
        # the operating tree. Exclude generic passives/dry contacts, but retain
        # explicit protection and power-routing elements.
        excluded = caps & {"dry_contact", "self_powered", "external_interface", "assembly_support", "bench_tool", "mechanical_structure"}
        if excluded:
            continue
        if "passive" in caps and not caps & {"overcurrent_protection", "power_switching", "power_distribution"}:
            continue
        if any(
            _connection_endpoint_id(edge, source=False) == component_id
            and _edge_has_power_conductor(edge, "positive")
            for edge in connections
        ):
            continue
        if "driver" in caps and smart_actuator_ids:
            connected_actuator_loads = {
                peer_id
                for edge in connections
                for peer_id in [
                    _connection_endpoint_id(edge, source=False)
                    if _connection_endpoint_id(edge, source=True) == component_id
                    else _connection_endpoint_id(edge, source=True)
                    if _connection_endpoint_id(edge, source=False) == component_id
                    else ""
                ]
                if peer_id in components and "actuator" in _effective_capabilities(components[peer_id])
            }
            if not connected_actuator_loads:
                continue
        outgoing = sum(
            1 for edge in connections
            if _connection_endpoint_id(edge, source=True) == component_id
            and _edge_has_power_conductor(edge, "positive")
        )
        if caps & {"overcurrent_protection"}:
            rank = 0
        elif caps & {"power_switching", "power_distribution"}:
            rank = 1
        elif caps & {"power_conversion", "driver"}:
            rank = 2
        elif caps & {"controller", "protocol_host", "actuator", "inductive_load"}:
            rank = 3
        else:
            rank = 4
        ranked.append((rank, -outgoing, component_id, component))
    if not ranked:
        return []
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    best_rank = ranked[0][0]
    # Multiple same-rank roots are valid independent protected branches. Limit
    # fanout so a malformed graph cannot connect a source directly to hundreds
    # of leaf sensors before its intended distribution topology is reviewed.
    return [item[3] for item in ranked if item[0] == best_rank][:8]


def _connect_operating_source_to_roots(
    architecture: MutableMapping[str, Any],
    source: MutableMapping[str, Any],
) -> None:
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        item for item in architecture.get("connections") or []
        if isinstance(item, MutableMapping)
    ]
    source_id = str(source.get("id") or "")
    roots = _source_root_candidates(components, connections, source_id)
    if not roots:
        return
    used_ids = {str(item.get("id") or "") for item in connections}
    source_positive = next((
        interface for interface in source.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and token(interface.get("interface_kind")) in {"power source", "power_source"}
    ), None)
    source_ground = _operating_input_ground(source) or next((
        interface for interface in source.get("typed_interfaces") or []
        if isinstance(interface, Mapping) and token(interface.get("interface_kind")) == "ground"
    ), None)
    if source_positive is None or source_ground is None:
        return

    for target in roots:
        target_id = str(target.get("id") or "")
        target_positive = next(iter(_power_interfaces(target, source=False)), None)
        if target_positive is None:
            target_positive = _ensure_discrete_interface(
                target,
                pin="VIN",
                name="Operating supply input",
                direction="input",
                interface_role="source_input",
                interface_kind="power_input",
                signal_roles=["POSITIVE"],
                current_role="sink",
            )
        target_caps = _effective_capabilities(target)
        target_requirements = target.get("power_requirements") or {}
        target_requires_return = bool(
            target_requirements.get("requires_return")
            or "requires_return" in target_caps
            or _operating_input_ground(target) is not None
        )
        # Series protection and distribution elements commonly switch only the
        # positive conductor. Do not fabricate a parallel GND terminal merely
        # because they are the first top-level root. Powered coils/controllers
        # still declare requires_return and receive a real return path.
        if target_caps & {"overcurrent_protection"} and not target_requirements.get("requires_return"):
            target_requires_return = False
        target_ground = _operating_input_ground(target) if target_requires_return else None
        if target_requires_return and target_ground is None:
            target_ground = _ensure_discrete_interface(
                target,
                pin="GND",
                name="Operating supply return",
                direction="input",
                interface_role="ground_reference",
                interface_kind="ground",
                signal_roles=["GROUND"],
                current_role="return",
            )
            target_ground["voltage_domain"] = 0.0
        if not _has_positive_input(connections, target_id):
            edge_id = _unique_connection_id(f"{source_id}_to_{target_id}_operating_positive", used_ids)
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=source,
                target_component=target,
                ground=False,
                source_interface_id=str(source_positive.get("id") or ""),
                target_interface_id=str(target_positive.get("id") or ""),
                source_pin=str(source_positive.get("pin") or source_positive.get("name") or "SOURCE+"),
                target_pin=str(target_positive.get("pin") or target_positive.get("name") or "VIN"),
                rule="REPAIR.PROVISIONAL_OPERATING_SOURCE_ROOT",
                reason="Bound the provisional operating source to an otherwise orphaned top-level power root.",
                confidence=0.86,
            )
            edge.update({
                "label": "PROVISIONAL_OPERATING_BUS_POSITIVE",
                "compatibility_status": "unverified",
                "verification_status": "requires_confirmation",
            })
            connections.append(edge)
        if target_requires_return and target_ground is not None and not _has_return_connection(connections, target_id):
            edge_id = _unique_connection_id(f"{source_id}_to_{target_id}_operating_return", used_ids)
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=source,
                target_component=target,
                ground=True,
                source_interface_id=str(source_ground.get("id") or ""),
                target_interface_id=str(target_ground.get("id") or ""),
                source_pin=str(source_ground.get("pin") or source_ground.get("name") or "SOURCE-"),
                target_pin=str(target_ground.get("pin") or target_ground.get("name") or "GND"),
                rule="REPAIR.PROVISIONAL_OPERATING_SOURCE_ROOT",
                reason="Bound the top-level power root to the provisional operating-source reference.",
                confidence=0.9,
            )
            edge.update({
                "label": "PROVISIONAL_OPERATING_BUS_RETURN",
                "compatibility_status": "unverified",
                "verification_status": "requires_confirmation",
            })
            connections.append(edge)
    architecture["connections"] = connections


def repair_required_operating_sources_from_materials(architecture: MutableMapping[str, Any]) -> None:
    """Guarantee one explicit operating-source obligation in every live graph.

    Exact selected sources are promoted from the BOM first. If generation loses
    both the component and BOM row, Maverick creates a *provisional obligation*,
    not a fabricated catalog part. This converts ``POWER.NO_SOURCE`` from an
    unresolvable graph dead end into a concrete selection/verification task and
    gives downstream topology a real positive/reference root to compile from.
    """
    components: List[MutableMapping[str, Any]] = [
        item for item in architecture.setdefault("components", [])
        if isinstance(item, MutableMapping)
    ]
    # Only a selected/live source can satisfy the operating graph. Model output
    # sometimes preserves a valid battery row while marking the corresponding
    # component optional, rejected, or non-live. The previous source detector
    # stopped at that dormant record, while the validator correctly excluded it
    # and emitted POWER.NO_SOURCE. Reactivate one non-rejected source when the
    # architecture still requires operating energy; otherwise continue to the
    # provisional-source path below.
    existing_sources = [
        item for item in components
        if item.get("live") is not False
        and item.get("optional") is not True
        and item.get("required") is not False
        and _real_operating_source(item)
    ]
    if existing_sources:
        # A valid battery/source record is not sufficient when generation
        # omitted the first branch conductors.  With exactly one operating
        # source, bind it to the highest-priority orphan roots (protection,
        # distribution, conversion, or driver inputs) before downstream fanout
        # repair runs.  The helper is idempotent and refuses ambiguous source
        # selection, so this closes routine harness omissions without inventing
        # an alternate topology.
        if len(existing_sources) == 1:
            _connect_operating_source_to_roots(architecture, existing_sources[0])
        return

    dormant_sources = [
        item for item in components
        if _real_operating_source(item)
        and token(item.get("selected_status") or item.get("selection_status"))
        not in {"rejected", "rejected incompatible alternative", "not selected", "external"}
    ]
    live_consumers_present = any(
        _required_live_component(item)
        and not _charging_lifecycle_only(item)
        and bool(_effective_capabilities(item) & {
            "consumes_power", "requires_positive_supply", "requires_return",
            "controller", "driver", "actuator", "sensor", "protocol_device",
        })
        and not bool(_effective_capabilities(item) & {
            "passive", "dry_contact", "self_powered", "external_interface",
        })
        for item in components
    )
    if live_consumers_present and len(dormant_sources) == 1:
        source = dormant_sources[0]
        original = {
            "live": source.get("live"),
            "optional": source.get("optional"),
            "required": source.get("required"),
            "selected_status": source.get("selected_status"),
        }
        source["live"] = True
        source["optional"] = False
        source["required"] = True
        if token(source.get("selected_status")) in {"", "optional", "unselected", "provisional"}:
            source["selected_status"] = "provisional"
        source.setdefault("normalization_notes", []).append(
            "Reactivated as the only canonical operating-energy source; verify selection, rating, protection, and connector before release."
        )
        _append_repair(architecture, None, repair_record(
            "REPAIR.REACTIVATE_DORMANT_OPERATING_SOURCE",
            "component",
            str(source.get("id") or "operating_source"),
            "selection_state",
            original,
            {
                "live": True,
                "optional": False,
                "required": True,
                "selected_status": source.get("selected_status"),
            },
            0.98,
            True,
        ))
        _connect_operating_source_to_roots(architecture, source)
        return
    represented = {
        str(item.get(key) or "")
        for item in components
        for key in ("id", "part_id", "bom_part_id", "source_material_id", "_source_material_id")
        if item.get(key)
    }
    candidates: List[Mapping[str, Any]] = []
    for material in architecture.get("materials") or []:
        if not isinstance(material, Mapping) or material.get("required") is False:
            continue
        if token(material.get("selected_status")) in {"optional", "rejected", "not selected"}:
            continue
        material_id = str(material.get("id") or "")
        if material_id and material_id in represented:
            continue
        identity = token(" ".join(str(material.get(key) or "") for key in (
            "id", "name", "exact_part", "category", "type", "why", "notes", "voltage",
        )))
        if re.search(
            r"\b(?:battery(?: pack)?|cell pack|fuel cell|supercapacitor(?: bank)?|"
            r"generator|alternator|solar panel|photovoltaic array|dc source|regulated source|"
            r"wall adapter|ac adapter|dc adapter|transformer|isolated (?:ac|dc|logic )?supply|"
            r"external (?:ac|dc|logic )?supply|power bank|ups)\b",
            identity,
        ) and not re.search(r"\b(?:charger|charging dock|charge contact|holder only|battery holder)\b", identity):
            candidates.append(material)

    material: Mapping[str, Any] | None = candidates[0] if len(candidates) == 1 else None
    context = _architecture_context_text(architecture)
    inferred_voltage = _infer_operating_source_voltage(architecture)
    if material is None and not candidates:
        explicitly_mobile = bool(re.search(
            r"\b(?:robot|rover|vehicle|drone|mobile|portable|handheld|wearable|untethered|"
            r"autonomous platform|traction|charging dock|return to (?:a )?dock)\b",
            context,
        ))
        explicitly_stored = bool(re.search(
            r"\b(?:battery(?: pack)?|cell pack|fuel cell|supercapacitor bank|energy storage)\b",
            context,
        ))
        live_consumers = [
            item for item in components
            if _required_live_component(item)
            and not _charging_lifecycle_only(item)
            and _effective_capabilities(item) & {
                "consumes_power", "requires_positive_supply", "requires_return",
                "controller", "driver", "actuator", "sensor", "protocol_device",
            }
            and not _effective_capabilities(item) & {"passive", "dry_contact", "self_powered", "external_interface"}
        ]
        if explicitly_stored or live_consumers:
            source_name = (
                "Provisional onboard operating energy source"
                if explicitly_mobile or explicitly_stored
                else "Provisional operating energy source"
            )
            material = {
                "id": "provisional_operating_energy_source",
                "name": source_name,
                "exact_part": "",
                "type": "Power Source",
                "category": "Power Source",
                "voltage": f"{inferred_voltage:g} V" if inferred_voltage is not None else "",
                "required": True,
                "selected_status": "provisional",
                "provisional_selection": True,
                "source_of_truth": "canonical_missing_source_obligation",
                "why": (
                    "The live architecture contains powered loads but generation omitted an operating source. "
                    "Select and rate the actual source before release."
                ),
            }
            materials = architecture.setdefault("materials", [])
            if not any(
                isinstance(item, Mapping) and str(item.get("id") or "") == str(material.get("id"))
                for item in materials
            ):
                materials.append(dict(material))
    if material is None:
        return

    material_voltages = sorted(_voltage_candidates_from_value(material.get("voltage")))
    if not material_voltages:
        material_voltages = sorted(_declared_voltage_values(
            material.get("name"), material.get("exact_part"), material.get("notes")
        ))
    if material_voltages:
        # A selected source/BOM row is stronger evidence than downstream-load
        # inference. Prefer its declared nominal; otherwise use the first value.
        inferred_voltage = material_voltages[0]

    component = _material_component(material)
    component_id = str(component.get("id") or slug(material.get("id"), "operating_source"))
    used_ids = {str(item.get("id") or "") for item in components}
    base_id = component_id
    suffix = 2
    while component_id in used_ids:
        component_id = f"{base_id}_{suffix}"
        suffix += 1
    component.update({
        "id": component_id,
        "type": "Power Source",
        "category": "Power Source",
        "normalized_category": "power_source",
        "part_id": str(material.get("id") or component_id),
        "bom_part_id": str(material.get("id") or component_id),
        "source_material_id": str(material.get("id") or component_id),
        "graph_represents_material": True,
        "capabilities": ["provides_power", "energy_storage"],
        "power_requirements": {"requires_positive_supply": False, "requires_return": False},
        "verification_status": "requires_confirmation",
        "provisional_selection": not bool(material.get("exact_part")),
        "source_obligation": {
            "status": "unselected" if not material.get("exact_part") else "selected_unverified",
            "nominal_voltage_v": inferred_voltage,
            "must_verify": ["chemistry_or_source_type", "capacity", "continuous_current", "peak_current", "protection", "connector", "return_reference"],
        },
    })
    _append_component_pin(component, "SOURCE+")
    _append_component_pin(component, "SOURCE-")
    positive = _ensure_discrete_interface(
        component,
        pin="SOURCE+",
        name="Operating source positive",
        direction="output",
        interface_role="regulated_output",
        interface_kind="power_source",
        signal_roles=["POSITIVE"],
        current_role="source",
    )
    ground = _ensure_discrete_interface(
        component,
        pin="SOURCE-",
        name="Operating source return",
        direction="passive",
        interface_role="ground_reference",
        interface_kind="ground",
        signal_roles=["GROUND"],
        current_role="return",
    )
    if inferred_voltage is not None:
        positive["voltage_domain"] = {
            "min_v": round(inferred_voltage * 0.9, 3),
            "nominal_v": inferred_voltage,
            "max_v": round(inferred_voltage * 1.1, 3),
            "rail": "provisional_operating_bus",
        }
        component["voltage"] = f"{inferred_voltage:g} V provisional"
    ground["voltage_domain"] = 0.0
    component.setdefault("normalization_repairs", []).append({
        "action": "promoted_required_operating_source",
        "material_id": str(material.get("id") or ""),
        "component_id": component_id,
        "provisional": not bool(material.get("exact_part")),
    })
    components.append(component)
    architecture["components"] = components
    _connect_operating_source_to_roots(architecture, component)

    requirement_id = "select_and_verify_operating_energy_source"
    if not any(
        isinstance(item, Mapping) and str(item.get("id") or "") == requirement_id
        for item in architecture.get("validation_requirements") or []
    ):
        architecture.setdefault("validation_requirements", []).append({
            "id": requirement_id,
            "requirement": "Select and verify the real operating energy source and its complete positive/return distribution contract.",
            "status": "needs_component_selection" if not material.get("exact_part") else "needs_datasheet",
            "reason": "Maverick restored the missing canonical source obligation without inventing a verified supplier part.",
            "related_component_ids": [component_id],
            "related_material_ids": [str(material.get("id") or "")],
        })
    _append_repair(architecture, None, repair_record(
        "REPAIR.REQUIRED_OPERATING_SOURCE_PROMOTION",
        "component",
        component_id,
        "source_material_id",
        None,
        str(material.get("id") or ""),
        0.98 if material.get("exact_part") else 0.86,
        True,
    ))

def _preferred_controller_for_contact(
    components: Mapping[str, MutableMapping[str, Any]],
    contact: Mapping[str, Any],
) -> Optional[MutableMapping[str, Any]]:
    ranked: List[Tuple[int, str, MutableMapping[str, Any]]] = []
    contact_identity = token(" ".join(str(contact.get(key) or "") for key in (
        "id", "label", "name", "role", "description",
    )))
    for component_id, candidate in components.items():
        if candidate is contact or candidate.get("optional") is True or candidate.get("live") is False:
            continue
        caps = _effective_capabilities(candidate)
        identity = token(" ".join(str(candidate.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
        )))
        controller = "controller" in caps or bool(re.search(
            r"\b(?:safety controller|microcontroller|mcu|stm32|esp32|arduino|processor|control unit)\b",
            identity,
        ))
        if not controller or "driver" in caps:
            continue
        score = 0
        if re.search(r"\b(?:safety|watchdog|real time|real-time)\b", identity):
            score += 30
        if re.search(r"\b(?:stm32|mcu|microcontroller)\b", identity):
            score += 15
        if re.search(r"\b(?:emergency|e[ -]?stop|bumper|safety)\b", contact_identity) and re.search(r"\bsafety\b", identity):
            score += 20
        if _ground_interfaces(candidate):
            score += 5
        ranked.append((-score, component_id, candidate))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1]))
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        return None
    return ranked[0][2]


def repair_orphan_passive_contact_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Complete an entirely omitted dry-contact harness when one host exists.

    Previous repair logic could add COM only after the model had already drawn
    the NO/NC conductor.  A contact with zero incident edges therefore remained
    permanently blocked even though the canonical controller was unambiguous.
    This pass creates the two-conductor provisional contract atomically and
    leaves supplier pinout and safety-rating confirmation as verification work.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        item for item in architecture.get("connections") or []
        if isinstance(item, MutableMapping)
    ]
    used_ids = {str(item.get("id") or "") for item in connections}
    additions: List[MutableMapping[str, Any]] = []

    for contact_id, contact in components.items():
        caps = _effective_capabilities(contact)
        # Active watchdog/interlock electronics may mention an E-stop in their
        # description, but they are not the passive contact itself.  Treating
        # them as an orphan dry contact fabricates a COM-to-controller return
        # and prevents the later safety-control repair from connecting the
        # component's real GND terminal to the operating-source reference.
        if is_safety_control_component(contact):
            continue
        identity = token(" ".join(str(contact.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description", "pins",
        )))
        passive_contact = bool(
            {"dry_contact", "passive"}.issubset(caps)
            or re.search(
                r"\b(?:emergency[ -]?stop|e[ -]?stop|bumper switch|limit switch|reed switch|dry contact|"
                r"rain sensor contact|rain switch|manual controls?|manual buttons?|local controls?|push ?buttons?|momentary buttons?)\b",
                identity,
            )
        )
        if not passive_contact:
            continue
        incident = [
            edge for edge in connections + additions
            if contact_id in {
                _connection_endpoint_id(edge, source=True),
                _connection_endpoint_id(edge, source=False),
            }
        ]
        incident_text = token(" ".join(" ".join(str(edge.get(key) or "") for key in (
            "source_pin", "target_pin", "from_pin", "to_pin", "label", "description", "signal_role",
        )) for edge in incident))
        has_switched = bool(re.search(r"\b(?:nc|no|normally closed|normally open)\b", incident_text))
        has_common = bool(re.search(r"\b(?:com|common|contact return|logic ground|gnd)\b", incident_text))
        if has_switched and has_common:
            continue
        # Prefer the one controller already adjacent to the contact. This is
        # stronger evidence than global ranking and prevents an otherwise
        # repairable rain/manual input from staying blocked merely because the
        # architecture contains another controller-like module.
        incident_controller_peers: List[MutableMapping[str, Any]] = []
        for edge in incident:
            source_id = _connection_endpoint_id(edge, source=True)
            target_id = _connection_endpoint_id(edge, source=False)
            peer_id = target_id if source_id == contact_id else source_id
            peer = components.get(peer_id)
            if not peer:
                continue
            peer_caps = _effective_capabilities(peer)
            peer_identity = _ac_contract_identity(peer)
            if (
                "controller" in peer_caps
                or re.search(r"\b(?:microcontroller|mcu|stm32|esp32|arduino|processor|control unit)\b", peer_identity)
            ) and "driver" not in peer_caps:
                incident_controller_peers.append(peer)
        unique_incident_controllers = {
            str(item.get("id") or ""): item for item in incident_controller_peers if item.get("id")
        }
        controller = (
            next(iter(unique_incident_controllers.values()))
            if len(unique_incident_controllers) == 1
            else _preferred_controller_for_contact(components, contact)
        )
        if controller is None:
            continue
        controller_id = str(controller.get("id") or "")
        role = "NC" if re.search(r"\b(?:emergency|e[ -]?stop|safety|bumper)\b", identity) else "NO"
        switched_pin = role
        common_pin = "COM"
        _append_component_pin(contact, switched_pin)
        _append_component_pin(contact, common_pin)
        switched_if = _ensure_discrete_interface(
            contact,
            pin=switched_pin,
            name=f"Passive {role} terminal",
            direction="passive",
            interface_role="contact_terminal",
            interface_kind="control",
            signal_roles=[role, "CONTACT_SENSE"],
        )
        switched_if.update({"protocol": "dry_contact", "verification_status": "requires_confirmation"})
        common_if = _ensure_discrete_interface(
            contact,
            pin=common_pin,
            name="Passive common terminal",
            direction="passive",
            interface_role="contact_common",
            interface_kind="control",
            signal_roles=["COM", "CONTACT_COMMON"],
        )
        common_if.update({"protocol": "dry_contact", "verification_status": "requires_confirmation"})
        input_pin = f"{slug(contact_id, 'contact').upper()}_IN"
        controller_input = _ensure_discrete_interface(
            controller,
            pin=input_pin,
            name=f"{contact.get('label') or contact_id} discrete input",
            direction="input",
            interface_role="control_input",
            interface_kind="control",
            signal_roles=["CONTACT_SENSE", role],
        )
        controller_input.update({"protocol": "dry_contact", "verification_status": "requires_confirmation"})
        grounds = _ground_interfaces(controller)
        if grounds:
            controller_ground = grounds[0]
        else:
            _append_component_pin(controller, "GND")
            controller_ground = _ensure_discrete_interface(
                controller,
                pin="GND",
                name="Controller reference",
                direction="passive",
                interface_role="ground_reference",
                interface_kind="ground",
                signal_roles=["GROUND"],
                current_role="return",
            )
            controller_ground["voltage_domain"] = 0.0
        if not has_switched:
            edge_id = _unique_connection_id(f"{contact_id}_{role.lower()}_to_{controller_id}_input", used_ids)
            additions.append(_generic_control_edge(
                edge_id=edge_id,
                source_component=contact,
                target_component=controller,
                source_interface=switched_if,
                target_interface=controller_input,
                source_pin=switched_pin,
                target_pin=input_pin,
                protocol="dry_contact",
                signal_role=role,
                label=f"{slug(contact_id).upper()}_{role}_SENSE",
                reason=(
                    "Canonical provisional dry-contact sense conductor. The selected NC/NO topology must be confirmed "
                    "against the supplier terminal diagram and safety requirements before build release."
                ),
                compatibility_status="unverified",
            ))
        if not has_common:
            edge_id = _unique_connection_id(f"{contact_id}_com_to_{controller_id}_reference", used_ids)
            return_edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=contact,
                target_component=controller,
                ground=True,
                source_interface_id=str(common_if.get("id") or ""),
                target_interface_id=str(controller_ground.get("id") or ""),
                source_pin=common_pin,
                target_pin=str(controller_ground.get("pin") or "GND"),
                rule="REPAIR.ORPHAN_PASSIVE_CONTACT_CONTRACT",
                reason=(
                    "Canonical provisional contact-common/reference conductor completing the two-wire dry-contact circuit. "
                    "This does not claim that a GPIO-only implementation satisfies a rated safety function."
                ),
                confidence=0.9,
            )
            return_edge.update({
                "protocol": "dry_contact",
                "signal_role": "COM",
                "signal_roles": ["COM", "CONTACT_COMMON", "GROUND"],
                "verification_status": "requires_confirmation",
                "compatibility_status": "compatible",
                "label": "GND_LOGIC",
                "net_id": "gnd_logic",
            })
            additions.append(return_edge)
        contact.setdefault("verification_obligations", []).append({
            "id": f"verify_{slug(contact_id)}_contact_contract",
            "status": "open",
            "method": "document_review_and_continuity_test",
            "acceptance_criteria": (
                "Confirm NO/NC/COM terminal numbering, input bias and active polarity, contact rating, diagnostic coverage, "
                "and whether a safety-rated relay or dual-channel loop is required."
            ),
        })
        _append_repair(architecture, None, repair_record(
            "REPAIR.ORPHAN_PASSIVE_CONTACT_CONTRACT",
            "component",
            contact_id,
            "connections",
            None,
            [edge.get("id") for edge in additions if contact_id in {
                _connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)
            }],
            0.9,
            True,
        ))
    if additions:
        architecture["connections"] = connections + additions


def _smart_actuator(component: Mapping[str, Any]) -> bool:
    caps = _effective_capabilities(component)
    identity = token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "exact_part", "type", "category", "role", "description",
        "interfaces", "pins", "operating_protocol", "active_protocols",
    )))
    return bool("actuator" in caps and _SMART_INTEGRATED_ACTUATOR_RE.search(identity))


def _can_controller_candidates(components: Mapping[str, MutableMapping[str, Any]]) -> List[MutableMapping[str, Any]]:
    ranked: List[Tuple[int, str, MutableMapping[str, Any]]] = []
    for component_id, component in components.items():
        caps = _effective_capabilities(component)
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description", "pins", "interfaces",
        )))
        if not ("controller" in caps or re.search(r"\b(?:stm32|esp32|mcu|microcontroller|controller)\b", identity)):
            continue
        if "driver" in caps or component.get("live") is False or component.get("optional") is True:
            continue
        score = 0
        if re.search(r"\b(?:can|fdcan|bxcan|twai)\b", identity):
            score += 30
        if re.search(r"\b(?:safety|real time|real-time)\b", identity):
            score += 10
        if re.search(r"\b(?:stm32|esp32|mcu|microcontroller)\b", identity):
            score += 10
        ranked.append((-score, component_id, component))
    return [item[2] for item in sorted(ranked, key=lambda item: (item[0], item[1]))]


def _ensure_can_interface(
    component: MutableMapping[str, Any],
    *,
    pin: str,
    direction: str,
    role: str,
    bus_side: bool,
) -> MutableMapping[str, Any]:
    _append_component_pin(component, pin)
    interface = _ensure_discrete_interface(
        component,
        pin=pin,
        name=pin,
        direction=direction,
        interface_role="bus" if bus_side else "control",
        interface_kind="data",
        signal_roles=[role],
    )
    interface.update({
        "protocol": "can",
        "signal_role": role,
        "signal_roles": [role],
        "verification_status": "requires_confirmation",
    })
    return interface


def repair_smart_integrated_actuator_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Close the canonical power and CAN contract for integrated smart motors.

    A CAN/serial servo already contains its power stage.  Pairing it with an
    unrelated H-bridge or Sabertooth creates two incompatible motor topologies.
    This repair keeps the exact smart actuator, connects it as an integrated
    drive, and retires only external motor drivers that have no compatible load
    and are not explicitly required by a user requirement.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    smart_actuators = [item for item in components.values() if _smart_actuator(item)]
    if not smart_actuators:
        return
    connections: List[MutableMapping[str, Any]] = [
        item for item in architecture.get("connections") or []
        if isinstance(item, MutableMapping)
    ]
    used_ids = {str(item.get("id") or "") for item in connections}
    sources = [item for item in components.values() if _real_operating_source(item)]
    controllers = _can_controller_candidates(components)
    controller = controllers[0] if controllers else None

    # Create one explicit CAN transceiver only when a controller and a smart
    # CAN actuator make that omitted physical stage unambiguous.
    transceivers = [
        item for item in components.values()
        if "physical_transceiver" in _effective_capabilities(item)
        and re.search(r"\bcan\b", token(" ".join(str(item.get(key) or "") for key in (
            "id", "label", "name", "role", "description", "protocol", "pins", "interfaces",
        ))))
    ]
    transceiver: Optional[MutableMapping[str, Any]] = transceivers[0] if len(transceivers) == 1 else None
    if transceiver is None and controller is not None and not transceivers:
        transceiver_id = "provisional_can_transceiver"
        suffix = 2
        while transceiver_id in components:
            transceiver_id = f"provisional_can_transceiver_{suffix}"
            suffix += 1
        transceiver = {
            "id": transceiver_id,
            "label": "Provisional physical CAN transceiver",
            "name": "CAN transceiver family selection required",
            "type": "Communication",
            "category": "Communication",
            "normalized_category": "communication_can_transceiver",
            "role": "Converts controller CAN logic TX/RX to the differential CANH/CANL physical bus.",
            "capabilities": [
                "physical_transceiver", "protocol_device", "consumes_power",
                "requires_positive_supply", "requires_return",
            ],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            "pins": [],
            "typed_interfaces": [],
            "active_protocols": ["can"],
            "operating_protocol": "can",
            "verification_status": "requires_confirmation",
            "provisional_selection": True,
            "assumptions": [
                "Select a transceiver compatible with the controller I/O voltage, bus voltage, bitrate, EMC environment, and required fault protection."
            ],
        }
        architecture.setdefault("components", []).append(transceiver)
        components[transceiver_id] = transceiver
        _append_component_pin(transceiver, "VCC")
        _append_component_pin(transceiver, "GND")
        transceiver_vcc = _ensure_discrete_interface(
            transceiver,
            pin="VCC",
            name="CAN transceiver logic supply",
            direction="input",
            interface_role="source_input",
            interface_kind="power_input",
            signal_roles=["POSITIVE"],
            current_role="sink",
        )
        transceiver_vcc["voltage_domain"] = {"min_v": 3.0, "max_v": 5.5}
        transceiver_gnd = _ensure_discrete_interface(
            transceiver,
            pin="GND",
            name="CAN transceiver return",
            direction="passive",
            interface_role="ground_reference",
            interface_kind="ground",
            signal_roles=["GROUND"],
            current_role="return",
        )
        transceiver_gnd["voltage_domain"] = 0.0

    for actuator in smart_actuators:
        actuator_id = str(actuator.get("id") or "")
        actuator["self_contained_powered_module"] = True
        actuator["integrated_driver"] = True
        actuator["external_driver_required"] = False
        caps: List[Any] = list(actuator.get("capabilities") or [])
        existing_cap_tokens = {
            token(value.get("name") or value.get("kind") or value.get("id"))
            if isinstance(value, Mapping) else token(value)
            for value in caps
        }
        for value in (
            "actuator", "protocol_device", "integrated_driver",
            "self_contained_powered_module", "consumes_power",
            "requires_positive_supply", "requires_return",
        ):
            if token(value) not in existing_cap_tokens:
                caps.append(value)
                existing_cap_tokens.add(token(value))
        actuator["capabilities"] = caps
        actuator["power_requirements"] = {
            **dict(actuator.get("power_requirements") or {}),
            "requires_positive_supply": True,
            "requires_return": True,
        }
        actuator["operating_protocol"] = "can"
        actuator["active_protocols"] = list(dict.fromkeys([*list(actuator.get("active_protocols") or []), "can"]))
        _append_component_pin(actuator, "POWER+")
        _append_component_pin(actuator, "GND")
        actuator_positive = _ensure_discrete_interface(
            actuator,
            pin="POWER+",
            name="Integrated actuator power input",
            direction="input",
            interface_role="source_input",
            interface_kind="power_input",
            signal_roles=["POSITIVE"],
            current_role="sink",
        )
        voltage_values = [
            float(value)
            for value in re.findall(
                r"\b([0-9]+(?:\.[0-9]+)?)\s*v\b",
                token(" ".join(str(actuator.get(key) or "") for key in (
                    "label", "name", "exact_part", "voltage", "role", "description",
                ))),
            )
        ]
        if voltage_values:
            nominal = voltage_values[0]
            actuator_positive["voltage_domain"] = {
                "min_v": round(nominal * 0.75, 3),
                "nominal_v": nominal,
                "max_v": round(nominal * 1.25, 3),
                "source": "nominal_label_with_unverified_operating_tolerance",
            }
        actuator_ground = _ensure_discrete_interface(
            actuator,
            pin="GND",
            name="Integrated actuator return",
            direction="passive",
            interface_role="ground_reference",
            interface_kind="ground",
            signal_roles=["GROUND"],
            current_role="return",
        )
        actuator_ground["voltage_domain"] = 0.0
        actuator_canh = _ensure_can_interface(actuator, pin="CAN_H", direction="bidirectional", role="CANH", bus_side=True)
        actuator_canl = _ensure_can_interface(actuator, pin="CAN_L", direction="bidirectional", role="CANL", bus_side=True)

        has_positive = _has_positive_input(connections, actuator_id)
        has_return = _has_return_connection(connections, actuator_id)
        compatible_sources: List[Tuple[int, MutableMapping[str, Any], Mapping[str, Any]]] = []
        for source in sources:
            source_interfaces = _power_interfaces(source, source=True)
            for source_if in source_interfaces:
                source_range = _power_domain_range(source, source_if, source=True)
                target_range = _power_domain_range(actuator, actuator_positive, source=False)
                compatible = _ranges_overlap(source_range, target_range) if None not in (*source_range, *target_range) else True
                if compatible:
                    exact = 1 if None in (*source_range, *target_range) else 0
                    compatible_sources.append((exact, source, source_if))
        compatible_sources.sort(key=lambda item: (item[0], str(item[1].get("id") or "")))
        selected_source = compatible_sources[0] if compatible_sources else None
        if selected_source and not has_positive:
            _, source, source_if = selected_source
            edge_id = _unique_connection_id(f"{source.get('id')}_to_{actuator_id}_smart_actuator_power", used_ids)
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=source,
                target_component=actuator,
                ground=False,
                source_interface_id=str(source_if.get("id") or ""),
                target_interface_id=str(actuator_positive.get("id") or ""),
                source_pin=str(source_if.get("pin") or source_if.get("name") or "BAT+"),
                target_pin="POWER+",
                rule="REPAIR.SMART_ACTUATOR_INTEGRATED_POWER",
                reason="Connected the integrated smart actuator directly to the only compatible operating source; no external H-bridge output is required.",
                confidence=0.96,
            )
            edge["compatibility_status"] = "unverified"
            connections.append(edge)
        if selected_source and not has_return:
            _, source, _ = selected_source
            source_grounds = _ground_interfaces(source, output_preferred=True)
            if source_grounds:
                source_ground = source_grounds[0]
                edge_id = _unique_connection_id(f"{source.get('id')}_to_{actuator_id}_smart_actuator_return", used_ids)
                edge = _make_power_edge(
                    architecture,
                    edge_id=edge_id,
                    source_component=source,
                    target_component=actuator,
                    ground=True,
                    source_interface_id=str(source_ground.get("id") or ""),
                    target_interface_id=str(actuator_ground.get("id") or ""),
                    source_pin=str(source_ground.get("pin") or source_ground.get("name") or "BAT-"),
                    target_pin="GND",
                    rule="REPAIR.SMART_ACTUATOR_INTEGRATED_RETURN",
                    reason="Completed the integrated actuator return to the same operating-source reference used by its positive branch.",
                    confidence=0.98,
                )
                edge["compatibility_status"] = "compatible"
                connections.append(edge)

        if controller is not None and transceiver is not None:
            controller_tx = _ensure_can_interface(controller, pin="CAN_TX", direction="output", role="TXCAN", bus_side=False)
            controller_rx = _ensure_can_interface(controller, pin="CAN_RX", direction="input", role="RXCAN", bus_side=False)
            transceiver_txd = _ensure_can_interface(transceiver, pin="TXD", direction="input", role="TXCAN", bus_side=False)
            transceiver_rxd = _ensure_can_interface(transceiver, pin="RXD", direction="output", role="RXCAN", bus_side=False)
            transceiver_canh = _ensure_can_interface(transceiver, pin="CAN_H", direction="bidirectional", role="CANH", bus_side=True)
            transceiver_canl = _ensure_can_interface(transceiver, pin="CAN_L", direction="bidirectional", role="CANL", bus_side=True)
            pairs = [
                (controller, transceiver, controller_tx, transceiver_txd, "CAN_TX", "TXD", "TXCAN", f"{controller.get('id')}_to_{transceiver.get('id')}_can_tx"),
                (transceiver, controller, transceiver_rxd, controller_rx, "RXD", "CAN_RX", "RXCAN", f"{transceiver.get('id')}_to_{controller.get('id')}_can_rx"),
                (transceiver, actuator, transceiver_canh, actuator_canh, "CAN_H", "CAN_H", "CANH", f"{transceiver.get('id')}_to_{actuator_id}_can_h"),
                (transceiver, actuator, transceiver_canl, actuator_canl, "CAN_L", "CAN_L", "CANL", f"{transceiver.get('id')}_to_{actuator_id}_can_l"),
            ]
            for source_component, target_component, source_if, target_if, source_pin, target_pin, role, base_id in pairs:
                if any(
                    _connection_endpoint_id(edge, source=True) == str(source_component.get("id") or "")
                    and _connection_endpoint_id(edge, source=False) == str(target_component.get("id") or "")
                    and role in set(edge.get("signal_roles") or [])
                    for edge in connections
                ):
                    continue
                edge_id = _unique_connection_id(base_id, used_ids)
                connections.append(_generic_control_edge(
                    edge_id=edge_id,
                    source_component=source_component,
                    target_component=target_component,
                    source_interface=source_if,
                    target_interface=target_if,
                    source_pin=source_pin,
                    target_pin=target_pin,
                    protocol="can",
                    signal_role=role,
                    label=role,
                    reason="Canonical integrated smart-actuator CAN transport path.",
                ))
        _append_repair(architecture, None, repair_record(
            "REPAIR.SMART_INTEGRATED_ACTUATOR_CONTRACT",
            "component",
            actuator_id,
            "integration_contract",
            None,
            "direct_power_plus_physical_can_bus",
            0.96,
            True,
        ))

    # An unconnected external motor driver is a contradictory alternate
    # selection when every selected actuator is an integrated smart drive.
    # Retire it from the live graph instead of demanding an impossible output
    # connection. Preserve it as a rejected alternative for traceability.
    smart_ids = {str(item.get("id") or "") for item in smart_actuators}
    for component_id, component in components.items():
        caps = _effective_capabilities(component)
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "exact_part", "type", "category", "role", "description",
        )))
        if "driver" not in caps or not re.search(r"\b(?:sabertooth|h[ -]?bridge|motor driver|dual motor controller)\b", identity):
            continue
        incident = [edge for edge in connections if component_id in {
            _connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)
        }]
        connected_loads = {
            peer_id
            for edge in incident
            for peer_id in [
                _connection_endpoint_id(edge, source=False)
                if _connection_endpoint_id(edge, source=True) == component_id
                else _connection_endpoint_id(edge, source=True)
            ]
            if peer_id in components and "actuator" in _effective_capabilities(components[peer_id])
        }
        requirement_ids = list(component.get("requirement_ids") or [])
        if connected_loads or requirement_ids:
            continue
        component["live"] = False
        component["optional"] = True
        component["selected_status"] = "rejected_incompatible_alternative"
        component["superseded_by_component_ids"] = sorted(smart_ids)
        component.setdefault("normalization_notes", []).append(
            "Retired from the live graph because the selected actuators contain integrated CAN drives and require no external H-bridge output."
        )
        _append_repair(architecture, None, repair_record(
            "REPAIR.RETIRE_CONTRADICTORY_EXTERNAL_DRIVER",
            "component",
            component_id,
            "live",
            True,
            False,
            0.95,
            True,
        ))

    architecture["connections"] = connections



def _swap_connection_endpoints(connection: MutableMapping[str, Any]) -> None:
    """Reverse one relationship while preserving all canonical endpoint aliases."""
    pairs = (
        ("from", "to"),
        ("source_component_id", "target_component_id"),
        ("source_interface_id", "target_interface_id"),
        ("from_interface_id", "to_interface_id"),
        ("source_pin", "target_pin"),
        ("from_pin", "to_pin"),
        ("source_interface_hint", "target_interface_hint"),
        ("source_interface_explicit", "target_interface_explicit"),
    )
    for left, right in pairs:
        left_value = connection.get(left)
        right_value = connection.get(right)
        connection[left] = right_value
        connection[right] = left_value
    direction = token(connection.get("direction"))
    if direction in {"source to target", "source_to_target", "output"}:
        connection["direction"] = "source_to_target"
    elif direction in {"target to source", "target_to_source", "input"}:
        connection["direction"] = "source_to_target"


def _component_power_provider_score(component: Mapping[str, Any], connection: Mapping[str, Any]) -> int:
    caps = _effective_capabilities(component)
    identity = token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "exact_part", "type", "category", "role", "description",
    )))
    score = 0
    if _real_operating_source(component):
        score += 100
    if "provides_power" in caps:
        score += 55
    if caps & {"power_conversion", "power_distribution"}:
        score += 45
    if re.search(r"\b(?:regulator|converter|buck|boost|distribution|power module|supply output)\b", identity):
        score += 35
    edge_text = token(" ".join(str(connection.get(key) or "") for key in (
        "id", "label", "interface", "description", "protocol", "source_pin", "target_pin",
    )))
    if re.search(r"\b(?:usb|vbus)\b", edge_text) and caps & {"protocol_host", "controller", "compute"}:
        score += 20
    return score


def _component_power_consumer_score(component: Mapping[str, Any]) -> int:
    caps = _effective_capabilities(component)
    requirements = component.get("power_requirements") or {}
    score = 0
    if requirements.get("requires_positive_supply") or "requires_positive_supply" in caps:
        score += 50
    if "consumes_power" in caps:
        score += 30
    if caps & {"sensor", "controller", "driver", "protocol_device", "actuator"}:
        score += 10
    return score


def _connection_voltage_values(connection: Mapping[str, Any]) -> Set[float]:
    values = _declared_voltage_values(
        connection.get("voltage"), connection.get("nominal_voltage"),
        connection.get("voltage_domain"), connection.get("rail_voltage"),
        connection.get("label"), connection.get("interface"),
        connection.get("net_id"), connection.get("bus_id"),
        connection.get("source_pin"), connection.get("target_pin"),
    )
    blob = token(" ".join(str(connection.get(key) or "") for key in (
        "id", "label", "interface", "description", "net_id", "bus_id",
        "source_pin", "target_pin", "from_pin", "to_pin",
    )))
    for major, minor in re.findall(r"(?<![a-z0-9])([0-9]+)v([0-9]+)(?![a-z0-9])", blob):
        try:
            values.add(float(f"{major}.{minor}"))
        except ValueError:
            pass
    return values


def _component_voltage_values(component: Mapping[str, Any]) -> Set[float]:
    values = _declared_voltage_values(
        component.get("voltage"), component.get("nominal_voltage"),
        component.get("input_voltage"), component.get("output_voltage"),
        component.get("key_ratings"), component.get("power_requirements"),
    )
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, Mapping):
            continue
        values.update(_declared_voltage_values(
            interface.get("voltage"), interface.get("voltage_domain"),
            interface.get("nominal_voltage"), interface.get("name"), interface.get("pin"),
        ))
    return values


def _power_voltage_contract_conflicts(
    connection: Mapping[str, Any],
    source: Mapping[str, Any],
    target: Mapping[str, Any],
) -> bool:
    edge_values = _connection_voltage_values(connection)
    source_values = _component_voltage_values(source)
    target_values = _component_voltage_values(target)
    expected = edge_values or target_values
    if not expected or not source_values:
        return False
    return all(abs(source_v - expected_v) > max(0.35, expected_v * 0.08) for source_v in source_values for expected_v in expected)


def _protocol_role(component: Mapping[str, Any], protocol: str) -> str:
    caps = _effective_capabilities(component)
    identity = token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "exact_part", "type", "category", "role", "description",
    )))
    host = bool(
        "protocol_host" in caps
        or caps & {"controller", "compute", "single_board_computer"}
        or re.search(r"\b(?:host|controller|computer|processor|mcu|stm32|esp32|jetson|raspberry|plc|fpga)\b", identity)
    )
    device = bool(
        "protocol_device" in caps
        or caps & {"sensor", "camera", "actuator"}
        or re.search(r"\b(?:device|peripheral|sensor|camera|lidar|imu|encoder|modem|receiver|storage)\b", identity)
    )
    if protocol in {"can", "rs485", "ethernet"}:
        return "peer"
    if host and not device:
        return "host"
    if device and not host:
        return "device"
    if host:
        return "host"
    if device:
        return "device"
    return "peer"


def _protocol_direction(protocol: str, *, source: bool, pin_hint: str, role: str) -> str:
    pin = token(pin_hint)
    if protocol in {"usb", "usb3", "ethernet", "can", "rs485", "i2c", "pcie", "sdio"}:
        return "bidirectional"
    if re.search(r"\b(?:rx|receive|miso)\b", pin):
        return "input"
    if re.search(r"\b(?:tx|transmit|mosi|sck|clk|cs|enable|pwm|dir)\b", pin):
        return "output"
    if role == "host":
        return "output" if source else "input"
    if role == "device":
        return "input" if not source else "output"
    return "output" if source else "input"


def _ensure_protocol_interface(
    component: MutableMapping[str, Any],
    connection: Mapping[str, Any],
    *,
    source: bool,
    protocol: str,
) -> MutableMapping[str, Any]:
    component_id = str(component.get("id") or "component")
    role = _protocol_role(component, protocol)
    pin_hint = str(
        connection.get("source_pin" if source else "target_pin")
        or connection.get("from_pin" if source else "to_pin")
        or connection.get("signal_role")
        or connection.get("label")
        or protocol.upper()
    )
    desired_direction = _protocol_direction(protocol, source=source, pin_hint=pin_hint, role=role)
    interfaces = component.setdefault("typed_interfaces", [])

    candidates: List[Tuple[int, MutableMapping[str, Any]]] = []
    for interface in interfaces:
        if not isinstance(interface, MutableMapping):
            continue
        kind = token(interface.get("interface_kind") or interface.get("kind"))
        candidate_protocol = token(interface.get("protocol"))
        direction = token(interface.get("direction"))
        if kind not in {"data", "signal", "control"}:
            continue
        if candidate_protocol and candidate_protocol not in {protocol, "usb" if protocol == "usb3" else protocol}:
            continue
        if desired_direction == "bidirectional" and direction not in {"", "bidirectional", "passive"}:
            continue
        if desired_direction == "output" and direction not in {"", "output", "bidirectional", "passive"}:
            continue
        if desired_direction == "input" and direction not in {"", "input", "bidirectional", "passive"}:
            continue
        blob = token(" ".join(str(interface.get(key) or "") for key in (
            "id", "name", "pin", "interface_role", "signal_role", "signal_roles",
        )))
        score = 10 if candidate_protocol == protocol else 4
        if pin_hint and token(pin_hint) in blob:
            score += 8
        if role and role in blob:
            score += 4
        candidates.append((score, interface))
    if candidates:
        candidates.sort(key=lambda item: (-item[0], str(item[1].get("id") or "")))
        if len(candidates) == 1 or candidates[0][0] > candidates[1][0]:
            winner = candidates[0][1]
            winner.setdefault("protocol", protocol)
            winner.setdefault("interface_kind", "data")
            winner.setdefault("kind", "data")
            winner.setdefault("direction", desired_direction)
            winner.setdefault("owner_component_id", component_id)
            winner.setdefault("component_id", component_id)
            return winner

    base_id = slug(f"{component_id}_{protocol}_{role}_{pin_hint}", f"{component_id}_{protocol}_interface")
    existing_ids = {str(item.get("id") or "") for item in interfaces if isinstance(item, Mapping)}
    interface_id = base_id
    suffix = 2
    while interface_id in existing_ids:
        interface_id = f"{base_id}_{suffix}"
        suffix += 1
    interface: MutableMapping[str, Any] = {
        "id": interface_id,
        "component_id": component_id,
        "owner_component_id": component_id,
        "name": f"{protocol.upper()} {role} interface",
        "pin": pin_hint,
        "kind": "data",
        "family": "data",
        "interface_kind": "data",
        "interface_role": f"{protocol}_{role}",
        "protocol": protocol,
        "direction": desired_direction,
        "current_role": "none",
        "signal_role": token(connection.get("signal_role")) or protocol.upper(),
        "signal_roles": list(connection.get("signal_roles") or ([str(connection.get("signal_role"))] if connection.get("signal_role") else [])),
        "required": True,
        "confidence": 0.82,
        "inferred_terminal": True,
        "source_of_truth": "canonical_incompatible_endpoint_repair",
        "verification_status": "requires_confirmation",
        "terminal_semantics": (
            "Endpoint synthesized from the existing protocol relationship and canonical host/device role; "
            "verify exact connector, port, and supplier pin identity before implementation."
        ),
    }
    interfaces.append(interface)
    pins = component.setdefault("pins", [])
    if isinstance(pins, list) and pin_hint not in pins:
        pins.append(pin_hint)
    names = component.setdefault("interfaces", [])
    if isinstance(names, list) and interface["name"] not in names:
        names.append(interface["name"])
    return interface


def _bind_connection_interface(
    connection: MutableMapping[str, Any],
    interface: Mapping[str, Any],
    *,
    source: bool,
) -> None:
    interface_id = str(interface.get("id") or "")
    pin = str(interface.get("pin") or interface.get("name") or "")
    if source:
        connection["source_interface_id"] = interface_id
        connection["from_interface_id"] = interface_id
        connection["source_pin"] = pin
        connection["from_pin"] = pin
    else:
        connection["target_interface_id"] = interface_id
        connection["to_interface_id"] = interface_id
        connection["target_pin"] = pin
        connection["to_pin"] = pin




def repair_usb_service_links_misclassified_as_uart(architecture: MutableMapping[str, Any]) -> None:
    """Canonicalize USB D+/D- service links that were mislabeled as UART.

    A USB-C programming/service receptacle often arrives from the model with a
    generic ``data`` or even ``UART`` endpoint because the controller exposes
    several communication interfaces.  D+/D- is conclusive physical evidence of
    USB, not a full-duplex UART obligation.  Rebind only that explicit cable
    relationship and keep CC, ESD, connector and power-role details unverified.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    connections = [
        item for item in architecture.get("connections") or []
        if isinstance(item, MutableMapping)
    ]
    for connection in connections:
        source_id = _connection_endpoint_id(connection, source=True)
        target_id = _connection_endpoint_id(connection, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue
        source_identity = _ac_contract_identity(source)
        target_identity = _ac_contract_identity(target)
        endpoint_identity = f"{source_identity} {target_identity}"
        raw = " ".join(str(connection.get(key) or "") for key in (
            "id", "label", "interface", "description", "reason", "wire",
            "source_pin", "target_pin", "from_pin", "to_pin", "member_wires",
            "signal_role", "signal_roles", "protocol",
        )).upper()
        explicit_usb_pair = (
            ("D+" in raw and "D-" in raw)
            or ("USB_DPLUS" in raw and "USB_DMINUS" in raw)
            or ("USB DP" in raw and "USB DM" in raw)
        )
        usb_service_identity = bool(re.search(
            r"\b(?:usb[ -]?c|type[ -]?c|usb service|service port|programming port|debug port)\b",
            endpoint_identity,
        ))
        if not (explicit_usb_pair and usb_service_identity):
            continue

        source_if = _ensure_discrete_interface(
            source,
            pin=str(connection.get("source_pin") or connection.get("from_pin") or "USB_D+/D-"),
            name="USB differential data pair",
            direction="bidirectional",
            interface_role="usb_data",
            interface_kind="data",
            signal_roles=["D+", "D-", "GROUND"],
            current_role="none",
        )
        target_if = _ensure_discrete_interface(
            target,
            pin=str(connection.get("target_pin") or connection.get("to_pin") or "USB_D+/D-"),
            name="USB differential data pair",
            direction="bidirectional",
            interface_role="usb_data",
            interface_kind="data",
            signal_roles=["D+", "D-", "GROUND"],
            current_role="none",
        )
        source_if.update({
            "protocol": "usb",
            "signal_role": "USB_DATA",
            "signal_roles": ["D+", "D-", "GROUND"],
            "verification_status": "requires_confirmation",
        })
        target_if.update({
            "protocol": "usb",
            "signal_role": "USB_DATA",
            "signal_roles": ["D+", "D-", "GROUND"],
            "verification_status": "requires_confirmation",
        })
        _bind_connection_interface(connection, source_if, source=True)
        _bind_connection_interface(connection, target_if, source=False)
        previous_protocol = connection.get("protocol")
        connection.update({
            "classification": "data",
            "connection_kind": "data",
            "kind": "data",
            "primary_kind": "data",
            "wire_kind": "data",
            "wire_class": "data",
            "protocol": "usb",
            "signal_role": "USB_DATA",
            "signal_roles": ["D+", "D-", "GROUND"],
            "member_wires": ["USB_D+", "USB_D-", "USB_GND"],
            "composite_usb_bundle": True,
            "compatibility_status": "unverified",
            "verification_status": "requires_confirmation",
            "reason": (
                "D+/D- proves this is a USB service link rather than UART. "
                "Verify USB-C CC resistors/controller, ESD protection, connector pinout, cable ground, and power role."
            ),
        })
        for component in (source, target):
            identity = _ac_contract_identity(component)
            if re.search(r"\b(?:service port|programming port|debug port|usb[ -]?c|type[ -]?c)\b", identity):
                component["usb_data"] = True
                component["usb_data_only"] = True
                active = [
                    value for value in component.get("active_protocols") or []
                    if token(value) != "uart"
                ]
                if "usb" not in {token(value) for value in active}:
                    active.append("usb")
                component["active_protocols"] = active
        _append_repair(architecture, connection, repair_record(
            "REPAIR.USB_SERVICE_TRANSPORT",
            "connection",
            str(connection.get("id") or "usb_service"),
            "protocol",
            previous_protocol or "uart",
            "usb",
            0.995,
            True,
        ))


def repair_series_ac_current_monitor_links(architecture: MutableMapping[str, Any]) -> None:
    """Compile an aggregate AC current monitor into the field-common path.

    Irrigation and appliance architectures commonly place one current monitor
    in the shared AC return/common conductor.  Generic endpoint selection can
    bind that relationship to a logic ``POWER`` port and mark the edge
    incompatible.  When the connection and component identities explicitly say
    monitored AC common/current path, create a dedicated pass-through contract.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    for connection in architecture.get("connections") or []:
        if not isinstance(connection, MutableMapping):
            continue
        source_id = _connection_endpoint_id(connection, source=True)
        target_id = _connection_endpoint_id(connection, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue

        def is_current_monitor(component: Mapping[str, Any]) -> bool:
            return bool(re.search(
                r"\b(?:current monitor|current sensor|current transformer|hall current|ac current|shunt monitor|load current)\b",
                _ac_contract_identity(component),
            ))

        monitor = source if is_current_monitor(source) else target if is_current_monitor(target) else None
        peer = target if monitor is source else source if monitor is target else None
        if monitor is None or peer is None:
            continue
        semantic = token(" ".join(str(connection.get(key) or "") for key in (
            "id", "label", "interface", "description", "reason", "wire", "net_id",
            "source_pin", "target_pin", "from_pin", "to_pin", "classification",
        )))
        peer_identity = _ac_contract_identity(peer)
        explicit_series_path = bool(
            re.search(r"\b(?:ac com|vac common|field common|monitored common|current path|shared current|valve current)\b", semantic)
            and re.search(r"\b(?:zone|triac|relay|valve|solenoid|field|24\s*vac|ac output)\b", peer_identity)
        )
        if not explicit_series_path:
            continue

        monitor_pin = str(
            connection.get("source_pin" if monitor is source else "target_pin")
            or connection.get("from_pin" if monitor is source else "to_pin")
            or "AC_SENSE_PATH"
        )
        peer_pin = str(
            connection.get("target_pin" if monitor is source else "source_pin")
            or connection.get("to_pin" if monitor is source else "from_pin")
            or "AC_COM"
        )
        monitor_if = _ensure_discrete_interface(
            monitor,
            pin=monitor_pin,
            name="Monitored AC common path",
            direction="bidirectional",
            interface_role="monitored_ac_path",
            interface_kind="power",
            signal_roles=["AC_RETURN", "CURRENT_SENSE_PATH"],
            current_role="pass_through",
        )
        peer_if = _ensure_discrete_interface(
            peer,
            pin=peer_pin,
            name="24 VAC field common",
            direction="bidirectional",
            interface_role="ac_common",
            interface_kind="power",
            signal_roles=["AC_RETURN"],
            current_role="return",
        )
        monitor_if.update({"verification_status": "requires_confirmation"})
        peer_if.update({"verification_status": "requires_confirmation"})
        if monitor is source:
            _bind_connection_interface(connection, monitor_if, source=True)
            _bind_connection_interface(connection, peer_if, source=False)
        else:
            _bind_connection_interface(connection, peer_if, source=True)
            _bind_connection_interface(connection, monitor_if, source=False)
        previous_status = connection.get("compatibility_status")
        connection.update({
            "classification": "ac_power",
            "connection_kind": "ac_power",
            "kind": "resource",
            "primary_kind": "resource",
            "wire_kind": "power",
            "wire_class": "field_ac",
            "protocol": "",
            "signal_role": "AC_RETURN",
            "signal_roles": ["AC_RETURN", "CURRENT_SENSE_PATH"],
            "power_conductors": ["return"],
            "compatibility_status": "compatible",
            "verification_status": "requires_confirmation",
            "reason": (
                "Canonical aggregate-current path through the shared 24 VAC common. "
                "Verify sensor topology, isolation, conductor rating, burden/scaling, fault current and transformer reference."
            ),
        })

        # Active Hall/shunt front ends still need their separate logic return.
        # Create the terminal contract so the normal unique power-tree compiler
        # can attach it to the already-selected logic rail.
        monitor_caps = _effective_capabilities(monitor)
        if (
            monitor_caps & {"consumes_power", "requires_return"}
            or (monitor.get("power_requirements") or {}).get("requires_return")
        ):
            ground_if = _ensure_discrete_interface(
                monitor,
                pin="GND",
                name="Current-monitor logic return",
                direction="passive",
                interface_role="ground_reference",
                interface_kind="ground",
                signal_roles=["GROUND"],
                current_role="return",
            )
            ground_if["voltage_domain"] = 0.0
            requirements = dict(monitor.get("power_requirements") or {})
            requirements["requires_return"] = True
            monitor["power_requirements"] = requirements

        _append_repair(architecture, connection, repair_record(
            "REPAIR.SERIES_AC_CURRENT_MONITOR",
            "connection",
            str(connection.get("id") or "ac_current_path"),
            "compatibility_status",
            previous_status or "incompatible",
            "compatible",
            0.98,
            True,
        ))


def repair_explicit_rf_antenna_links(architecture: MutableMapping[str, Any]) -> None:
    """Repair a stale UART/data endpoint on an explicit radio-to-antenna link.

    Model output often selects the controller's first data interface (commonly
    UART) for a connection whose label and peer unambiguously describe an RF
    feed.  This repair changes only the endpoint contract; it does not claim a
    connector type, impedance match, antenna certification, or regulatory
    approval.  Those remain verification obligations.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    for connection in architecture.get("connections") or []:
        if not isinstance(connection, MutableMapping):
            continue
        if token(connection.get("compatibility_status")) != "incompatible":
            continue
        source_id = _connection_endpoint_id(connection, source=True)
        target_id = _connection_endpoint_id(connection, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue
        source_identity = _ac_contract_identity(source)
        target_identity = _ac_contract_identity(target)
        semantic = token(" ".join(str(connection.get(key) or "") for key in (
            "id", "label", "interface", "description", "reason", "wire", "net_id",
            "classification", "connection_kind", "kind", "protocol", "source_pin", "target_pin",
        )))

        def is_standalone_antenna(component: Mapping[str, Any]) -> bool:
            caps = _effective_capabilities(component)
            object_identity = token(" ".join(str(component.get(key) or "") for key in (
                "id", "label", "name", "type", "category",
            )))
            active_radio = bool(caps & {
                "controller", "compute", "rf_transceiver", "communication_controller", "protocol_host",
            }) or bool(re.search(r"\b(?:mcu|controller|module|radio|transceiver|esp32)\b", object_identity))
            antenna_identity = bool(re.search(
                r"\b(?:antenna|u\.?fl|u fl|ipex|sma|mmcx|dipole|whip|patch)\b",
                object_identity,
            ))
            return antenna_identity and not active_radio

        source_is_antenna = is_standalone_antenna(source)
        target_is_antenna = is_standalone_antenna(target)
        if source_is_antenna == target_is_antenna:
            continue
        if not re.search(r"\b(?:wi[ -]?fi|rf|antenna|u\.?fl|ipex|sma|mmcx|2\.4\s*ghz|5\.8\s*ghz)\b", semantic):
            continue
        if source_is_antenna:
            _swap_connection_endpoints(connection)
            source_id, target_id = target_id, source_id
            source, target = target, source
            source_identity, target_identity = target_identity, source_identity
        radio_caps = _effective_capabilities(source)
        radio_identity = _ac_contract_identity(source)
        if not (
            radio_caps & {"controller", "compute", "rf_transceiver", "communication_controller", "protocol_host"}
            or re.search(r"\b(?:esp32|wi[ -]?fi|radio|transceiver|wireless mcu|wireless module)\b", radio_identity)
        ):
            continue

        source_pin = str(connection.get("source_pin") or connection.get("from_pin") or "RF_PORT")
        target_pin = str(connection.get("target_pin") or connection.get("to_pin") or "RF_FEED")
        source_if = _ensure_discrete_interface(
            source,
            pin=source_pin,
            name="Radio-frequency antenna port",
            direction="bidirectional",
            interface_role="rf_antenna_port",
            interface_kind="rf",
            signal_roles=["RF"],
            current_role="none",
        )
        target_if = _ensure_discrete_interface(
            target,
            pin=target_pin,
            name="Antenna RF feed",
            direction="passive",
            interface_role="rf_feed",
            interface_kind="rf",
            signal_roles=["RF"],
            current_role="none",
        )
        _bind_connection_interface(connection, source_if, source=True)
        _bind_connection_interface(connection, target_if, source=False)
        connection.update({
            "classification": "rf",
            "connection_kind": "rf",
            "kind": "data",
            "primary_kind": "data",
            "wire_kind": "rf",
            "wire_class": "rf",
            "protocol": "rf",
            "signal_role": "RF",
            "signal_roles": ["RF"],
            "power_conductors": [],
            "compatibility_status": "unverified",
            "verification_status": "requires_confirmation",
            "reason": (
                "The explicit radio-to-antenna relationship was rebound from a stale data endpoint to RF terminals. "
                "Verify the selected module variant, connector/pigtail, 50-ohm routing, matching network, antenna placement, and certification."
            ),
        })
        _append_repair(architecture, connection, repair_record(
            "REPAIR.EXPLICIT_RF_ANTENNA_LINK",
            "connection",
            str(connection.get("id") or "rf_link"),
            "endpoint_contract",
            "incompatible_data_endpoint",
            "unverified_rf_endpoint",
            0.98,
            True,
        ))


def repair_explicit_ac_field_load_links(architecture: MutableMapping[str, Any]) -> None:
    """Rebind an explicit AC switch-bank-to-field-load relationship.

    An eight-channel triac/relay output and an irrigation-solenoid bank are a
    direct AC power relationship, even when the model emits one bundled
    ``ZONE1..ZONE8`` interface on one side and a generic ``AC_LINE`` interface
    on the other.  This bounded repair preserves the selected hardware and
    marks exact channel mapping and ratings for verification.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    for connection in architecture.get("connections") or []:
        if not isinstance(connection, MutableMapping):
            continue
        if token(connection.get("compatibility_status")) != "incompatible":
            continue
        source_id = _connection_endpoint_id(connection, source=True)
        target_id = _connection_endpoint_id(connection, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue
        semantic = token(" ".join(str(connection.get(key) or "") for key in (
            "id", "label", "interface", "description", "reason", "wire", "net_id",
            "classification", "connection_kind", "kind", "protocol", "source_pin", "target_pin",
        )))
        if not re.search(r"\b(?:24\s*vac|vac|ac line|ac output|zone\d*|zones?|valves?|solenoids?|field load)\b", semantic):
            continue

        def is_switch(component: Mapping[str, Any]) -> bool:
            identity = _ac_contract_identity(component)
            caps = _effective_capabilities(component)
            return bool(
                caps & {"power_switching", "driver"}
                and re.search(r"\b(?:triac|solid state|ssr|relay|ac switch|zone output|zone channel)\b", identity)
            )

        def is_ac_load(component: Mapping[str, Any]) -> bool:
            identity = _ac_contract_identity(component)
            caps = _effective_capabilities(component)
            return bool(
                caps & {"actuator", "inductive_load"}
                or re.search(r"\b(?:irrigation valve|valve solenoid|solenoid valve|24\s*vac valve|field load)\b", identity)
            )

        if is_switch(target) and is_ac_load(source):
            _swap_connection_endpoints(connection)
            source_id, target_id = target_id, source_id
            source, target = target, source
        if not (is_switch(source) and is_ac_load(target)):
            continue

        source_pin = str(connection.get("source_pin") or connection.get("from_pin") or "ZONE1..ZONE8")
        target_pin = str(connection.get("target_pin") or connection.get("to_pin") or "ZONE1..ZONE8")
        source_if = _ensure_discrete_interface(
            source,
            pin=source_pin,
            name="Switched 24 VAC zone outputs",
            direction="output",
            interface_role="switched_ac_output",
            interface_kind="power_source",
            signal_roles=["AC_LINE", "ZONE_OUTPUT"],
            current_role="source",
        )
        target_if = _ensure_discrete_interface(
            target,
            pin=target_pin,
            name="24 VAC field-load inputs",
            direction="input",
            interface_role="ac_load_input",
            interface_kind="power_input",
            signal_roles=["AC_LINE", "ZONE_LOAD"],
            current_role="sink",
        )
        if re.search(r"\b24\s*vac\b", semantic):
            source_if.setdefault("voltage_domain", {"nominal_v": 24.0, "kind": "ac"})
            target_if.setdefault("voltage_domain", {"nominal_v": 24.0, "kind": "ac"})
        _bind_connection_interface(connection, source_if, source=True)
        _bind_connection_interface(connection, target_if, source=False)
        connection.update({
            "classification": "ac_power",
            "connection_kind": "ac_power",
            "kind": "resource",
            "primary_kind": "resource",
            "wire_kind": "power",
            "wire_class": "ac_line",
            "protocol": "",
            "signal_role": "ZONE_OUTPUT",
            "signal_roles": ["AC_LINE", "ZONE_OUTPUT"],
            "power_conductors": ["ac_line"],
            "compatibility_status": "unverified",
            "verification_status": "requires_confirmation",
            "reason": (
                "The explicit AC switch-bank-to-irrigation-load relationship was rebound to canonical AC power endpoints. "
                "Verify each channel assignment, terminal mapping, valve inrush/RMS current, branch protection, triac thermal margin, and common return."
            ),
        })
        _append_repair(architecture, connection, repair_record(
            "REPAIR.EXPLICIT_AC_FIELD_LOAD_LINK",
            "connection",
            str(connection.get("id") or "ac_field_link"),
            "endpoint_contract",
            "incompatible_bundled_endpoint",
            "unverified_ac_field_endpoint",
            0.98,
            True,
        ))


def repair_incompatible_endpoint_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Rebind stale model-selected endpoints when topology already proves the relationship.

    This is deliberately not a generic "mark compatible" pass. It only repairs
    connections whose component pair and edge semantics identify one bounded
    contract: ordinary protocol host/device links or positive/return power
    conductors. Real driver/actuator transport conflicts and voltage conflicts
    remain structural blockers.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    for connection in architecture.get("connections") or []:
        if not isinstance(connection, MutableMapping):
            continue
        if token(connection.get("compatibility_status")) != "incompatible":
            continue
        source_id = _connection_endpoint_id(connection, source=True)
        target_id = _connection_endpoint_id(connection, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue

        source_caps = _effective_capabilities(source)
        target_caps = _effective_capabilities(target)
        # Preserve genuine physical drive mismatches for the atomic selection
        # transaction; endpoint rebinding cannot turn CAN/serial smart motors
        # into brushed/three-phase loads or vice versa.
        if (
            ("driver" in source_caps and "actuator" in target_caps)
            or ("actuator" in source_caps and "driver" in target_caps)
        ):
            continue

        semantic = token(" ".join(str(connection.get(key) or "") for key in (
            "id", "label", "interface", "description", "reason", "wire", "net_id", "bus_id",
            "classification", "connection_kind", "kind", "protocol", "source_pin", "target_pin",
        )))
        classification = token(connection.get("classification") or connection.get("connection_kind") or connection.get("kind"))
        is_ground = classification == "ground" or bool(re.search(r"\b(?:gnd|ground|return|0v|vss)\b", semantic))
        is_positive = (
            classification in {"positive power", "positive_power", "power", "resource"}
            and not is_ground
            and bool(re.search(r"\b(?:vbat|vin|vcc|vdd|vbus|supply|rail|positive|[0-9]+v[0-9]*|[0-9]+(?:\.[0-9]+)? v)\b", semantic))
        )
        is_ac_line = (
            classification in {"ac power", "ac_power", "ac line", "ac_line"}
            or bool(re.search(r"\b(?:vac|ac hot|ac line|fused hot|field hot)\b", semantic))
        ) and not is_ground

        repaired = False
        if is_ground or is_positive or is_ac_line:
            passive_protection_target = bool(
                _effective_capabilities(target) & {"passive", "protection"}
                and re.search(r"\b(?:mov|varistor|tvs|snubber|surge|clamp|protection)\b", _ac_contract_identity(target))
            )
            if (is_positive or is_ac_line) and passive_protection_target:
                source_if = _ensure_discrete_interface(
                    source,
                    pin=str(connection.get("source_pin") or connection.get("from_pin") or "PROTECTED_LINE"),
                    name="Protected line output",
                    direction="output",
                    interface_role="protected_line_output",
                    interface_kind="power_source",
                    signal_roles=["AC_LINE" if re.search(r"\b(?:vac|ac line|hot)\b", semantic) else "POSITIVE"],
                    current_role="source",
                )
                target_if = _ensure_discrete_interface(
                    target,
                    pin=str(connection.get("target_pin") or connection.get("to_pin") or "PROTECTED_NET"),
                    name="Protection terminal",
                    direction="passive",
                    interface_role="protected_net",
                    interface_kind="power_input",
                    signal_roles=["AC_LINE" if re.search(r"\b(?:vac|ac line|hot)\b", semantic) else "POSITIVE"],
                    current_role="none",
                )
                _bind_connection_interface(connection, source_if, source=True)
                _bind_connection_interface(connection, target_if, source=False)
                connection.update({
                    "classification": "ac_power" if re.search(r"\b(?:vac|ac line|hot)\b", semantic) else "positive_power",
                    "connection_kind": "ac_power" if re.search(r"\b(?:vac|ac line|hot)\b", semantic) else "positive_power",
                    "kind": "resource",
                    "primary_kind": "resource",
                    "wire_kind": "power",
                    "wire_class": "ac_line" if re.search(r"\b(?:vac|ac line|hot)\b", semantic) else "positive_power",
                    "power_conductors": ["ac_line" if re.search(r"\b(?:vac|ac line|hot)\b", semantic) else "positive"],
                    "protocol": "",
                })
                repaired = True
            elif is_positive:
                source_provider = _component_power_provider_score(source, connection)
                target_provider = _component_power_provider_score(target, connection)
                source_consumer = _component_power_consumer_score(source)
                target_consumer = _component_power_consumer_score(target)
                if target_provider > source_provider and source_consumer >= target_consumer:
                    _swap_connection_endpoints(connection)
                    source_id, target_id = target_id, source_id
                    source, target = target, source
                    source_provider, target_provider = target_provider, source_provider
                if source_provider <= 0 or _power_voltage_contract_conflicts(connection, source, target):
                    continue
                source_if = _ensure_discrete_interface(
                    source,
                    pin=str(connection.get("source_pin") or connection.get("from_pin") or "VOUT"),
                    name="Positive supply output",
                    direction="output",
                    interface_role="regulated_output",
                    interface_kind="power_source",
                    signal_roles=["POSITIVE"],
                    current_role="source",
                )
                target_if = _ensure_discrete_interface(
                    target,
                    pin=str(connection.get("target_pin") or connection.get("to_pin") or "VIN"),
                    name="Positive supply input",
                    direction="input",
                    interface_role="source_input",
                    interface_kind="power_input",
                    signal_roles=["POSITIVE"],
                    current_role="sink",
                )
                edge_voltages = sorted(_connection_voltage_values(connection))
                if edge_voltages:
                    voltage = edge_voltages[0]
                    source_if.setdefault("voltage_domain", {"nominal_v": voltage, "rail": str(connection.get("net_id") or connection.get("label") or "")})
                    target_if.setdefault("voltage_domain", {"nominal_v": voltage, "rail": str(connection.get("net_id") or connection.get("label") or "")})
                connection.update({
                    "classification": "positive_power",
                    "connection_kind": "positive_power",
                    "kind": "resource",
                    "primary_kind": "resource",
                    "wire_kind": "power",
                    "wire_class": "positive_power",
                    "power_conductors": ["positive"],
                    "signal_role": "POSITIVE",
                    "signal_roles": ["POSITIVE"],
                    "protocol": "",
                })
            else:
                source_if = _ensure_discrete_interface(
                    source,
                    pin=str(connection.get("source_pin") or connection.get("from_pin") or "GND"),
                    name="Return/reference output",
                    direction="passive",
                    interface_role="ground_reference",
                    interface_kind="ground",
                    signal_roles=["GROUND"],
                    current_role="return",
                )
                target_if = _ensure_discrete_interface(
                    target,
                    pin=str(connection.get("target_pin") or connection.get("to_pin") or "GND"),
                    name="Return/reference input",
                    direction="passive",
                    interface_role="ground_reference",
                    interface_kind="ground",
                    signal_roles=["GROUND"],
                    current_role="return",
                )
                source_if["voltage_domain"] = 0.0
                target_if["voltage_domain"] = 0.0
                connection.update({
                    "classification": "ground",
                    "connection_kind": "ground",
                    "kind": "resource",
                    "primary_kind": "resource",
                    "wire_kind": "power",
                    "wire_class": "ground",
                    "power_conductors": ["return"],
                    "signal_role": "GROUND",
                    "signal_roles": ["GROUND"],
                    "protocol": "",
                })
            _bind_connection_interface(connection, source_if, source=True)
            _bind_connection_interface(connection, target_if, source=False)
            repaired = True
        else:
            analog_semantics = bool(
                token(connection.get("protocol")) == "analog"
                or re.search(r"\b(?:analog|adc|ain|aout|sensor output|current adc|soil adc)\b", semantic)
            )
            if analog_semantics:
                source_candidates = _explicit_analog_interfaces(source, output=True)
                target_candidates = _explicit_analog_interfaces(target, output=False)
                reverse_source_candidates = _explicit_analog_interfaces(target, output=True)
                reverse_target_candidates = _explicit_analog_interfaces(source, output=False)
                if not source_candidates or not target_candidates:
                    if reverse_source_candidates and reverse_target_candidates:
                        _swap_connection_endpoints(connection)
                        source_id, target_id = target_id, source_id
                        source, target = target, source
                        source_candidates = reverse_source_candidates
                        target_candidates = reverse_target_candidates

                # Bind the concrete terminals named by this connection rather
                # than blindly taking the first ADC interface. Model output can
                # reuse one generic ADC contract for several independent sensor
                # channels; preserving each edge's pin/name gives every signal
                # a distinct logical endpoint and lets pin-assignment remain an
                # explicit verification obligation instead of a false voltage-
                # domain incompatibility.
                source_pin = str(
                    connection.get("source_pin") or connection.get("from_pin")
                    or (source_candidates[0].get("pin") if source_candidates else "ANALOG_OUT")
                    or "ANALOG_OUT"
                )
                target_pin = str(
                    connection.get("target_pin") or connection.get("to_pin")
                    or (target_candidates[0].get("pin") if target_candidates else "ADC_IN")
                    or "ADC_IN"
                )
                source_if = _ensure_discrete_interface(
                    source, pin=source_pin, name=f"Analog output {source_pin}", direction="output",
                    interface_role="analog_output", interface_kind="analog",
                    signal_roles=["ANALOG"], current_role="source",
                )
                target_if = _ensure_discrete_interface(
                    target, pin=target_pin, name=f"ADC input {target_pin}", direction="input",
                    interface_role="analog_input", interface_kind="analog",
                    signal_roles=["ANALOG"], current_role="sink",
                )
                _bind_connection_interface(connection, source_if, source=True)
                _bind_connection_interface(connection, target_if, source=False)
                connection.update({
                    "classification": "signal",
                    "connection_kind": "signal",
                    "kind": "data",
                    "primary_kind": "data",
                    "wire_kind": "data",
                    "wire_class": "analog",
                    "protocol": "analog",
                    "signal_role": "ANALOG",
                    "signal_roles": ["ANALOG"],
                })
                repaired = True
            else:
                control_semantics = bool(
                    classification in {"control", "signal"}
                    or re.search(r"\b(?:gpio|enable|command|control|fail off|fail_off|shutdown|zone gate|relay input|triac gate)\b", semantic)
                )
                source_controller = bool(_effective_capabilities(source) & {"controller", "compute", "protocol_host"})
                target_driver = bool(_effective_capabilities(target) & {"driver", "power_switching"})
                if control_semantics and source_controller and target_driver:
                    source_pin = str(connection.get("source_pin") or connection.get("from_pin") or "GPIO_OUT")
                    target_pin = str(connection.get("target_pin") or connection.get("to_pin") or "CONTROL_IN")
                    source_if = _ensure_discrete_interface(
                        source, pin=source_pin, name="Controller output", direction="output",
                        interface_role="control_output", interface_kind="control",
                        signal_roles=["CONTROL"], current_role="source",
                    )
                    target_if = _ensure_discrete_interface(
                        target, pin=target_pin, name="Driver control input", direction="input",
                        interface_role="control_input", interface_kind="control",
                        signal_roles=["CONTROL"], current_role="sink",
                    )
                    _bind_connection_interface(connection, source_if, source=True)
                    _bind_connection_interface(connection, target_if, source=False)
                    connection.update({
                        "classification": "control",
                        "connection_kind": "control",
                        "kind": "data",
                        "primary_kind": "data",
                        "wire_kind": "data",
                        "wire_class": "control",
                        "protocol": "gpio",
                        "signal_role": "CONTROL",
                        "signal_roles": ["CONTROL"],
                    })
                    repaired = True
            if repaired:
                pass
            else:
                protocol = token(connection.get("protocol") or infer_protocol(connection))
                if protocol in {"usb 3", "usb3", "usb 3.0", "usb 3 0"}:
                    protocol = "usb"
                if not protocol:
                    match = re.search(r"\b(usb3?|i2c|spi|uart|can|rs485|ethernet|pcie|sdio)\b", semantic)
                    protocol = token(match.group(1)) if match else ""
                    if protocol in {"usb3"}:
                        protocol = "usb"
                if protocol not in {"usb", "i2c", "spi", "uart", "can", "rs485", "ethernet", "pcie", "sdio"}:
                    continue
                source_role = _protocol_role(source, protocol)
                target_role = _protocol_role(target, protocol)
                if source_role == "device" and target_role == "host":
                    _swap_connection_endpoints(connection)
                    source_id, target_id = target_id, source_id
                    source, target = target, source
                    source_role, target_role = target_role, source_role
                if protocol in {"usb", "pcie", "sdio", "i2c", "spi"} and source_role == target_role == "device":
                    continue
                source_if = _ensure_protocol_interface(source, connection, source=True, protocol=protocol)
                target_if = _ensure_protocol_interface(target, connection, source=False, protocol=protocol)
                _bind_connection_interface(connection, source_if, source=True)
                _bind_connection_interface(connection, target_if, source=False)
                connection.update({
                    "classification": "data" if classification not in {"control", "signal"} else classification,
                    "connection_kind": "data" if classification not in {"control", "signal"} else classification,
                    "kind": "data" if classification not in {"control", "signal"} else classification,
                    "primary_kind": "data" if classification not in {"control", "signal"} else classification,
                    "wire_kind": "data",
                    "wire_class": "data",
                    "protocol": protocol,
                })
                repaired = True
        if repaired:
            connection["compatibility_status"] = "unverified"
            connection["verification_status"] = "requires_confirmation"
            connection["reason"] = (
                "Maverick rebound the existing relationship to component-owned canonical endpoint contracts. "
                "The topology is coherent; verify exact connector, pinout, voltage/current rating, and supplier documentation before release."
            )
            connection.setdefault("assumptions", []).append(
                "Canonical endpoint repair removed a stale model-selected interface mismatch without changing the intended subsystem relationship."
            )
            _append_repair(architecture, connection, repair_record(
                "REPAIR.INCOMPATIBLE_ENDPOINT_CONTRACT",
                "connection",
                str(connection.get("id") or "connection"),
                "compatibility_status",
                "incompatible",
                "unverified",
                0.94,
                True,
            ))



def repair_passive_contact_power_misclassification(architecture: MutableMapping[str, Any]) -> None:
    """Remove fabricated supply semantics from dry contacts before power fanout.

    E-stops, bumpers, limit switches and relay contacts are two-terminal (or
    NO/NC/COM) passive circuits.  A model-generated positive edge into the
    contact is a classification error unless the component explicitly contains
    a powered lamp or coil.  Reclassifying/removing that edge prevents the
    power-tree compiler from treating the contact as a load and then multiplying
    one error into missing-positive/missing-return cascades.
    """
    components = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    connections = [item for item in architecture.get("connections") or [] if isinstance(item, MutableMapping)]
    kept: List[MutableMapping[str, Any]] = []
    for component_id, component in components.items():
        # Classify the physical object, not the names of controller pins that
        # happen to receive a safety signal.  A controller exposing
        # ``PC13_ESTOP`` is still a controller; only a component whose own
        # identity is an E-stop/bumper/limit contact becomes a dry contact.
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
        )))
        object_identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category",
        )))
        if not re.search(
            r"\b(?:emergency[ -]?stop|e[ -]?stop|bumper switch|limit switch|reed switch|dry contact|"
            r"micro ?switch|push ?button(?: contact)?|manual buttons?|momentary buttons?|button bank|"
            r"manual controls?|local controls?|rain sensor contact|rain switch|"
            r"zone button|cancel button|toggle switch|selector switch|key switch)\b",
            object_identity,
        ):
            continue
        if re.search(r"\b(?:illuminated|lamp|led|coil|contactor coil|relay coil|keypad|touch|display|encoder)\b", identity):
            continue
        caps = set(component.get("capabilities") or infer_capabilities(component))
        # Do not collapse an active safety controller/interlock into the dry
        # contact it supervises merely because its description mentions an
        # E-stop or manual reset. Active interlocks still need their own supply
        # and return; only the physical switch/button object is passive.
        if caps & {"safety_control", "power_switching", "driver"}:
            continue
        caps.update({"passive", "dry_contact"})
        caps.difference_update({"consumes_power", "requires_positive_supply", "requires_return"})
        component["capabilities"] = sorted(caps)
        requirements = dict(component.get("power_requirements") or {})
        requirements.update({"requires_positive_supply": False, "requires_return": False})
        component["power_requirements"] = requirements

    for edge in connections:
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        contact_id = source_id if source_id in components else target_id if target_id in components else ""
        contact = components.get(contact_id)
        if not contact or not {"passive", "dry_contact"}.issubset(_effective_capabilities(contact)):
            kept.append(edge)
            continue
        edge_text = token(" ".join(str(edge.get(key) or "") for key in (
            "id", "label", "interface", "description", "reason", "source_pin", "target_pin", "from_pin", "to_pin",
        )))
        positive = _edge_has_power_conductor(edge, "positive") or token(edge.get("classification")) in {"positive power", "positive_power"}
        explicit_series_safety = bool(re.search(r"\b(?:safety loop|safety chain|contactor enable|relay coil loop|series contact)\b", edge_text))
        if positive and not explicit_series_safety:
            _append_repair(architecture, None, repair_record(
                "REPAIR.REMOVE_FALSE_PASSIVE_CONTACT_SUPPLY",
                "connection",
                str(edge.get("id") or "passive_contact_supply"),
                "connections",
                dict(edge),
                None,
                0.99,
                True,
            ))
            continue
        kept.append(edge)
    architecture["connections"] = kept


def repair_explicit_usb_peripheral_power_edges(architecture: MutableMapping[str, Any]) -> None:
    """Materialize VBUS and cable return as separate canonical edges.

    The USB bundle annotation is useful for rendering, but the power validator
    intentionally proves source reachability from explicit edges.  Add those
    edges for one unambiguous bus-powered host/device relationship so cameras,
    LiDARs, storage and USB adapters cannot remain false isolated loads.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        item for item in architecture.get("connections") or [] if isinstance(item, MutableMapping)
    ]
    used_ids = {str(item.get("id") or "") for item in connections}
    additions: List[MutableMapping[str, Any]] = []

    def usb_role(component: Mapping[str, Any]) -> str:
        identity = token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "type", "category", "role", "description",
        )))
        caps = _effective_capabilities(component)
        if re.search(r"\b(?:powered )?usb hub\b", identity):
            return "host"
        if "protocol_host" in caps or caps & {"compute", "controller", "single_board_computer"} or re.search(r"\b(?:raspberry pi|jetson|beaglebone|industrial pc|single board computer|usb host)\b", identity):
            return "host"
        if "protocol_device" in caps or caps & {"sensor", "camera", "storage"} or re.search(r"\b(?:camera|lidar|sensor|encoder|usb adapter|usb device|peripheral)\b", identity):
            return "device"
        return "peer"

    for edge in list(connections):
        edge_text = token(" ".join(str(edge.get(key) or "") for key in (
            "protocol", "label", "interface", "description", "source_pin", "target_pin", "from_pin", "to_pin",
        )))
        if token(edge.get("protocol")) != "usb" and not re.search(r"\busb\b", edge_text):
            continue
        if re.search(r"\b(?:data[ -]?only|no[ -]?vbus|self[ -]?powered)\b", edge_text):
            continue
        source_id = _connection_endpoint_id(edge, source=True)
        target_id = _connection_endpoint_id(edge, source=False)
        source = components.get(source_id)
        target = components.get(target_id)
        if not source or not target:
            continue
        source_role, target_role = usb_role(source), usb_role(target)
        if source_role == "device" and target_role == "host":
            source_id, target_id, source, target = target_id, source_id, target, source
            source_role, target_role = target_role, source_role
        if source_role != "host" or target_role != "device":
            continue
        if target.get("self_powered") or "self_powered" in _effective_capabilities(target):
            continue

        host_vbus = _ensure_discrete_interface(
            source, pin="USB_VBUS", name="USB host VBUS", direction="output",
            interface_role="power_output", interface_kind="power_source",
            signal_roles=["POSITIVE", "VBUS"], current_role="source",
        )
        host_vbus["voltage_domain"] = {"nominal_v": 5.0, "source": "usb_standard_unverified"}
        device_vbus = _ensure_discrete_interface(
            target, pin="USB_VBUS", name="USB device VBUS", direction="input",
            interface_role="power_input", interface_kind="power_input",
            signal_roles=["POSITIVE", "VBUS"], current_role="sink",
        )
        device_vbus["voltage_domain"] = {"nominal_v": 5.0, "source": "usb_standard_unverified"}
        host_gnd = _ensure_discrete_interface(
            source, pin="USB_GND", name="USB host cable reference", direction="passive",
            interface_role="ground_reference", interface_kind="ground",
            signal_roles=["GROUND"], current_role="return",
        )
        host_gnd["voltage_domain"] = 0.0
        device_gnd = _ensure_discrete_interface(
            target, pin="USB_GND", name="USB device cable return", direction="passive",
            interface_role="ground_reference", interface_kind="ground",
            signal_roles=["GROUND"], current_role="return",
        )
        device_gnd["voltage_domain"] = 0.0

        if not _has_positive_input(connections + additions, target_id):
            additions.append(_make_power_edge(
                architecture,
                edge_id=_unique_connection_id(f"{source_id}_to_{target_id}_usb_vbus", used_ids),
                source_component=source, target_component=target, ground=False,
                source_interface_id=str(host_vbus.get("id") or ""), target_interface_id=str(device_vbus.get("id") or ""),
                source_pin="USB_VBUS", target_pin="USB_VBUS",
                rule="REPAIR.EXPLICIT_USB_VBUS",
                reason="Canonical USB host-to-device VBUS conductor; verify host-port current budget, cable and connector revision.",
                confidence=0.96,
            ))
        if not _has_return_connection(connections + additions, target_id):
            return_edge = _make_power_edge(
                architecture,
                edge_id=_unique_connection_id(f"{source_id}_to_{target_id}_usb_ground", used_ids),
                source_component=source, target_component=target, ground=True,
                source_interface_id=str(host_gnd.get("id") or ""), target_interface_id=str(device_gnd.get("id") or ""),
                source_pin="USB_GND", target_pin="USB_GND",
                rule="REPAIR.EXPLICIT_USB_RETURN",
                reason="Canonical USB cable return conductor; verify grounding/noise strategy and any self-powered mode.",
                confidence=0.97,
            )
            return_edge["net_id"] = "gnd_usb"
            additions.append(return_edge)
    if additions:
        architecture["connections"] = connections + additions


def repair_linux_host_can_adapter_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Insert a provisional host CAN adapter for Linux SBCs without native CAN.

    A Raspberry Pi/Jetson is not a physical CAN controller merely because the
    generated architecture labels its IPC link "CAN".  Preserve CAN as the
    selected interprocessor bus by inserting one generic controller+transceiver
    adapter and moving the CAN physical endpoints to it.  Exact USB/SPI adapter
    selection remains an explicit verification obligation.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(item.get("id") or ""): item
        for item in architecture.get("components") or []
        if isinstance(item, MutableMapping) and item.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        item for item in architecture.get("connections") or [] if isinstance(item, MutableMapping)
    ]
    used_ids = {str(item.get("id") or "") for item in connections}

    for host_id, host in list(components.items()):
        identity = token(" ".join(str(host.get(key) or "") for key in (
            "id", "label", "name", "exact_part", "type", "category", "role", "description", "operating_system",
        )))
        linux_sbc = bool(re.search(r"\b(?:raspberry pi|jetson|beaglebone|linux sbc|linux single board computer)\b", identity))
        native_can = bool(re.search(r"\b(?:native can|can controller|fdcan|bxcan|mcp251|mcp2518|sja1000)\b", identity))
        can_interfaces = [
            interface for interface in host.get("typed_interfaces") or []
            if isinstance(interface, MutableMapping) and token(interface.get("protocol")) == "can"
        ]
        can_edges = [
            edge for edge in connections
            if host_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}
            and (token(edge.get("protocol")) == "can" or re.search(r"\b(?:canh|canl|can bus|txcan|rxcan)\b", token(" ".join(str(edge.get(key) or "") for key in ("label", "interface", "source_pin", "target_pin", "from_pin", "to_pin")))))
        ]
        if not linux_sbc or native_can or (not can_interfaces and not can_edges):
            continue

        adapter_id = f"{slug(host_id)}_can_adapter"
        suffix = 2
        while adapter_id in components:
            adapter_id = f"{slug(host_id)}_can_adapter_{suffix}"
            suffix += 1
        adapter: MutableMapping[str, Any] = {
            "id": adapter_id,
            "label": f"Provisional CAN adapter for {host.get('label') or host_id}",
            "name": "Generic host CAN controller and physical transceiver",
            "type": "Communication",
            "category": "Communication / CAN Adapter",
            "normalized_category": "communication_can_adapter",
            "layer": "communication",
            "role": "Provides the Linux host with a real CAN controller and differential physical layer.",
            "capabilities": [
                "communication_controller", "physical_transceiver", "protocol_device",
                "consumes_power", "requires_positive_supply", "requires_return",
            ],
            "pins": ["USB", "CAN_H", "CAN_L", "VBUS", "GND"],
            "interfaces": ["USB host link", "CANH/CANL"],
            "verification_status": "unverified",
            "provisional": True,
            "assumptions": [
                "Select either a supported USB-CAN adapter or an SPI CAN controller plus transceiver; verify Linux driver support, logic voltage, bitrate, isolation and EMC requirements."
            ],
            "power_requirements": {"requires_positive_supply": True, "requires_return": True},
        }
        architecture.setdefault("components", []).append(adapter)
        components[adapter_id] = adapter

        # The Linux host owns only the USB/SPI side. Retire direct inferred CAN
        # interfaces so it is no longer misclassified as a native CAN controller.
        for interface in can_interfaces:
            interface["protocol"] = ""
            interface["required"] = False
            interface["optional"] = True
            interface["verification_status"] = "superseded_by_host_can_adapter"
        active_protocols = [value for value in host.get("active_protocols") or [] if token(value) != "can"]
        host["active_protocols"] = active_protocols

        usb_host = _ensure_protocol_interface(host, {"label": "USB host uplink", "source_pin": "USB_HOST"}, source=True, protocol="usb")
        usb_device = _ensure_protocol_interface(adapter, {"label": "USB device uplink", "target_pin": "USB_DEVICE"}, source=False, protocol="usb")
        usb_edge_id = _unique_connection_id(f"{host_id}_to_{adapter_id}_usb", used_ids)
        connections.append(_generic_control_edge(
            edge_id=usb_edge_id,
            source_component=host, target_component=adapter,
            source_interface=usb_host, target_interface=usb_device,
            source_pin="USB_HOST", target_pin="USB_DEVICE",
            protocol="usb", signal_role="USB_DATA", label="USB_CAN_ADAPTER",
            reason="Provisional host transport for a CAN controller/transceiver adapter; exact adapter and Linux driver remain unverified.",
            compatibility_status="unverified",
        ))

        adapter_canh = _ensure_can_interface(adapter, pin="CAN_H", direction="bidirectional", role="CANH", bus_side=True)
        adapter_canl = _ensure_can_interface(adapter, pin="CAN_L", direction="bidirectional", role="CANL", bus_side=True)
        for edge in can_edges:
            if _connection_endpoint_id(edge, source=True) == host_id:
                edge["from"] = edge["source_component_id"] = adapter_id
                role_text = token(" ".join(str(edge.get(key) or "") for key in ("source_pin", "from_pin", "label", "signal_role", "signal_roles")))
                interface = adapter_canl if re.search(r"\bcan[ _-]?l\b", role_text) else adapter_canh
                _bind_connection_interface(edge, interface, source=True)
                edge["source_pin"] = edge["from_pin"] = "CAN_L" if interface is adapter_canl else "CAN_H"
            elif _connection_endpoint_id(edge, source=False) == host_id:
                edge["to"] = edge["target_component_id"] = adapter_id
                role_text = token(" ".join(str(edge.get(key) or "") for key in ("target_pin", "to_pin", "label", "signal_role", "signal_roles")))
                interface = adapter_canl if re.search(r"\bcan[ _-]?l\b", role_text) else adapter_canh
                _bind_connection_interface(edge, interface, source=False)
                edge["target_pin"] = edge["to_pin"] = "CAN_L" if interface is adapter_canl else "CAN_H"
            edge["protocol"] = "can"
            edge["compatibility_status"] = "unverified"
        _append_repair(architecture, None, repair_record(
            "REPAIR.LINUX_HOST_CAN_ADAPTER",
            "component", host_id, "can_transport", "direct_native_can", adapter_id,
            0.97, True,
        ))
    architecture["connections"] = connections


def repair_host_cooling_accessory_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Bind active compute cooling accessories to a real local power contract.

    Product labels such as ``Raspberry Pi Active Cooler`` often cause broad
    component classifiers to treat the accessory as a second computer.  The
    physical object is instead a host-owned fan/thermal accessory.  This
    repair uses explicit ownership and power-terminal evidence only:

    * it never fabricates a data bus for a fan;
    * it prefers an explicit host fan/accessory output;
    * otherwise it may use one voltage-compatible regulated source already in
      the graph;
    * it creates both positive and return conductors atomically; and
    * all inferred pin/rating details remain unverified.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    if not components:
        return

    def identity(component: Mapping[str, Any]) -> str:
        return token(" ".join(str(component.get(key) or "") for key in (
            "id", "label", "name", "exact_part", "type", "category",
            "normalized_category", "role", "description",
        )))

    def is_active_cooler(component: Mapping[str, Any]) -> bool:
        text = identity(component)
        passive_only = bool(re.search(r"\b(?:passive heatsink|heat sink only|thermal pad|heat spreader)\b", text))
        active = bool(re.search(
            r"\b(?:active cooler|cooling fan|processor fan|cpu fan|sbc fan|"
            r"heatsink fan|heat sink fan|blower fan|fan module|thermal fan)\b",
            text,
        ))
        pin_text = token(" ".join(str(value or "") for value in (component.get("pins") or [])))
        interface_text = token(" ".join(str(value or "") for value in (component.get("interfaces") or [])))
        fan_electrical = "fan" in text and bool(re.search(r"\b(?:5v|12v|24v|vcc|power|pwm|tach|gnd)\b", f"{pin_text} {interface_text}"))
        return not passive_only and (active or fan_electrical)

    def is_compute_host(component: Mapping[str, Any]) -> bool:
        if is_active_cooler(component):
            return False
        text = identity(component)
        caps = _effective_capabilities(component)
        category = token(component.get("normalized_category") or component.get("category") or component.get("type"))
        return bool(
            caps & {"controller", "protocol_host", "compute_node"}
            or re.search(r"\b(?:single board computer|sbc|raspberry pi|jetson|beaglebone|application processor|compute module|linux computer|processor board)\b", text)
            or category in {"computer", "processor", "controller", "compute"}
        )

    def voltage_range(interface: Mapping[str, Any], component: Mapping[str, Any]) -> Tuple[Optional[float], Optional[float]]:
        values = " ".join(str(interface.get(key) or "") for key in (
            "voltage_domain", "name", "pin", "provided_properties", "required_properties",
        ))
        parsed = _voltage_domain_numbers(values)
        if None not in parsed:
            return parsed
        return _voltage_domain_numbers(" ".join(str(component.get(key) or "") for key in ("voltage", "label", "name")))

    def explicit_host_source(host: MutableMapping[str, Any], cooler: MutableMapping[str, Any]) -> Optional[Mapping[str, Any]]:
        target_inputs = _power_interfaces(cooler, source=False)
        target_range = voltage_range(target_inputs[0], cooler) if target_inputs else _voltage_domain_numbers(str(cooler.get("voltage") or ""))
        candidates: List[Mapping[str, Any]] = []
        for interface in _power_interfaces(host, source=True):
            text = token(" ".join(str(interface.get(key) or "") for key in ("name", "pin", "interface_role", "current_role")))
            # Do not reinterpret a host's normal VIN as an output.  Require
            # explicit source direction or accessory/fan/header semantics.
            if token(interface.get("direction")) not in {"out", "output", "source", "provider"} and not re.search(
                r"\b(?:accessory|fan|header|vout|output|rail out|load out)\b", text
            ):
                continue
            source_range = voltage_range(interface, host)
            if None not in (*source_range, *target_range) and not _ranges_overlap(source_range, target_range):
                continue
            candidates.append(interface)
        if len(candidates) == 1:
            return candidates[0]
        if candidates:
            candidates.sort(key=lambda item: (
                0 if re.search(r"\b(?:fan|accessory|header)\b", token(" ".join(str(item.get(k) or "") for k in ("name", "pin")))) else 1,
                _power_interface_rank(item, source=True),
            ))
            return candidates[0]
        return None

    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}

    for cooler_id, cooler in components.items():
        if not is_active_cooler(cooler):
            continue

        host_id = str(cooler.get("host_component_id") or cooler.get("parent_component_id") or "")
        host = components.get(host_id)
        if host is None or not is_compute_host(host):
            cooler_words = set(re.findall(r"[a-z0-9]+", identity(cooler))) - {
                "active", "cooler", "cooling", "fan", "module", "heatsink", "heat", "sink"
            }
            ranked: List[Tuple[int, str, MutableMapping[str, Any]]] = []
            for candidate_id, candidate in components.items():
                if candidate_id == cooler_id or not is_compute_host(candidate):
                    continue
                candidate_words = set(re.findall(r"[a-z0-9]+", identity(candidate)))
                overlap = len(cooler_words & candidate_words)
                ranked.append((-overlap, candidate_id, candidate))
            ranked.sort(key=lambda item: (item[0], item[1]))
            if ranked and (-ranked[0][0] > 0 or len(ranked) == 1):
                host = ranked[0][2]
                host_id = ranked[0][1]
            else:
                continue

        cooler["host_component_id"] = host_id
        cooler["parent_component_id"] = host_id
        cooler["integrated_host_accessory"] = True
        cooler["thermal_role"] = cooler.get("thermal_role") or "active_compute_cooling"
        # Correct broad model classification without deleting original labels.
        cooler["type"] = "Thermal Accessory"
        cooler["category"] = "Thermal / Active Cooling"
        cooler["normalized_category"] = "thermal_active_cooling"
        caps = set(cooler.get("capabilities") or [])
        caps.update({"consumes_power", "requires_positive_supply", "requires_return", "thermal_management"})
        caps.discard("controller")
        caps.discard("protocol_host")
        cooler["capabilities"] = sorted(caps)

        # A cooler is not a generic USB/PCIe peripheral. Remove only
        # deterministically synthesized host-data edges; preserve an explicit
        # tach/PWM control edge or a real vendor USB fan controller.
        filtered: List[MutableMapping[str, Any]] = []
        for edge in connections:
            endpoints = {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}
            if cooler_id not in endpoints:
                filtered.append(edge)
                continue
            protocol = token(edge.get("protocol"))
            synthesized = any(
                str(record).startswith("repair_")
                for record in edge.get("repair_provenance") or []
            ) or "provisional" in token(" ".join(str(edge.get(key) or "") for key in ("reason", "description", "compatibility_status")))
            if synthesized and protocol in {"usb", "pcie", "sdio", "ethernet"}:
                continue
            filtered.append(edge)
        connections = filtered
        used_ids = {str(edge.get("id") or "") for edge in connections}

        positive_exists = any(
            _connection_endpoint_id(edge, source=False) == cooler_id
            and token(edge.get("classification") or edge.get("connection_kind")) in {"positive power", "positive_power"}
            for edge in connections
        )
        return_exists = any(
            cooler_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}
            and token(edge.get("classification") or edge.get("connection_kind")) in {"ground", "return"}
            for edge in connections
        )

        cooler_inputs = _power_interfaces(cooler, source=False)
        if cooler_inputs:
            cooler_input = cooler_inputs[0]
        else:
            cooler_input = _ensure_discrete_interface(
                cooler,
                pin="FAN_SUPPLY",
                name="Fan supply input",
                direction="input",
                interface_role="source_input",
                interface_kind="power_input",
                signal_roles=["POSITIVE"],
                current_role="sink",
            )
        cooler_grounds = _ground_interfaces(cooler)
        cooler_ground = cooler_grounds[0] if cooler_grounds else _ensure_discrete_interface(
            cooler,
            pin="GND",
            name="Fan return",
            direction="passive",
            interface_role="ground_reference",
            interface_kind="ground",
            signal_roles=["GROUND"],
            current_role="return",
        )

        source_component: Optional[MutableMapping[str, Any]] = host
        source_interface = explicit_host_source(host, cooler)
        if source_interface is None:
            target_range = voltage_range(cooler_input, cooler)
            source_candidates: List[Tuple[int, str, MutableMapping[str, Any], Mapping[str, Any]]] = []
            for candidate_id, candidate in components.items():
                if candidate_id == cooler_id or _charging_lifecycle_only(candidate):
                    continue
                for interface in _power_interfaces(candidate, source=True):
                    source_range = voltage_range(interface, candidate)
                    if None not in (*source_range, *target_range) and not _ranges_overlap(source_range, target_range):
                        continue
                    distance = 0 if candidate_id == host_id else 1
                    source_candidates.append((distance, candidate_id, candidate, interface))
            source_candidates.sort(key=lambda item: (item[0], item[1], _power_interface_rank(item[3], source=True)))
            if source_candidates:
                _, _, source_component, source_interface = source_candidates[0]
        if source_component is None or source_interface is None:
            # No safe source is available. Preserve the ownership correction,
            # but do not invent a voltage rail.
            _append_repair(architecture, None, repair_record(
                "REPAIR.HOST_COOLING_ACCESSORY_OWNERSHIP",
                "component", cooler_id, "host_component_id", None, host_id, 0.99, False,
            ))
            continue

        source_grounds = _ground_interfaces(source_component, output_preferred=True)
        source_ground = source_grounds[0] if source_grounds else _ensure_discrete_interface(
            source_component,
            pin="GND",
            name="Accessory return",
            direction="passive",
            interface_role="ground_reference",
            interface_kind="ground",
            signal_roles=["GROUND"],
            current_role="return",
        )

        if not positive_exists:
            edge_id = _unique_connection_id(f"{source_component.get('id')}_to_{cooler_id}_fan_supply", used_ids)
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=source_component,
                target_component=cooler,
                ground=False,
                source_interface_id=str(source_interface.get("id") or ""),
                target_interface_id=str(cooler_input.get("id") or ""),
                source_pin=str(source_interface.get("pin") or source_interface.get("name") or "ACCESSORY_OUT"),
                target_pin=str(cooler_input.get("pin") or cooler_input.get("name") or "FAN_SUPPLY"),
                rule="REPAIR.HOST_COOLING_ACCESSORY_SUPPLY",
                reason="Bind an active compute cooling accessory to an explicit compatible host/accessory power output; verify header current rating and exact connector pinout.",
                confidence=0.98,
            )
            edge["compatibility_status"] = "unverified"
            connections.append(edge)
        if not return_exists:
            edge_id = _unique_connection_id(f"{source_component.get('id')}_to_{cooler_id}_fan_return", used_ids)
            edge = _make_power_edge(
                architecture,
                edge_id=edge_id,
                source_component=source_component,
                target_component=cooler,
                ground=True,
                source_interface_id=str(source_ground.get("id") or ""),
                target_interface_id=str(cooler_ground.get("id") or ""),
                source_pin=str(source_ground.get("pin") or source_ground.get("name") or "GND"),
                target_pin=str(cooler_ground.get("pin") or cooler_ground.get("name") or "GND"),
                rule="REPAIR.HOST_COOLING_ACCESSORY_RETURN",
                reason="Complete the active cooling accessory return conductor to the same local reference used by its power source.",
                confidence=0.99,
            )
            edge["compatibility_status"] = "unverified"
            connections.append(edge)

        _append_repair(architecture, None, repair_record(
            "REPAIR.HOST_COOLING_ACCESSORY_CONTRACT",
            "component", cooler_id, "host_power_contract", None,
            {"host_component_id": host_id, "source_component_id": source_component.get("id")},
            0.98, True,
        ))

    architecture["connections"] = connections


def _ac_contract_identity(component: Mapping[str, Any]) -> str:
    return token(" ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "exact_part", "type", "category",
        "normalized_category", "role", "description", "voltage", "pins", "interfaces",
    )))


def _declared_quantity(component: Mapping[str, Any], default: int = 1) -> int:
    value = component.get("quantity") or component.get("count") or component.get("channel_count")
    try:
        count = int(value)
        if count > 0:
            return count
    except (TypeError, ValueError):
        pass
    text = _ac_contract_identity(component)
    words = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
        "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
        "sixteen": 16,
    }
    for word, count in words.items():
        if re.search(rf"\b{word}\b", text):
            return count
    match = re.search(r"\b([0-9]{1,3})\s*(?:channel|zone|output|driver|triac|load|valve)", text)
    if match:
        return max(1, int(match.group(1)))
    return default


def _edge_between(
    connections: Sequence[Mapping[str, Any]],
    source_id: str,
    target_id: str,
    *,
    contains: str = "",
) -> bool:
    for edge in connections:
        if _connection_endpoint_id(edge, source=True) != source_id:
            continue
        if _connection_endpoint_id(edge, source=False) != target_id:
            continue
        if contains:
            edge_text = token(" ".join(str(edge.get(key) or "") for key in (
                "id", "label", "interface", "description", "source_pin", "target_pin",
                "from_pin", "to_pin", "signal_role", "signal_roles", "power_conductors",
            )))
            if token(contains) not in edge_text:
                continue
        return True
    return False


def _make_ac_power_edge(
    *,
    edge_id: str,
    source_component: Mapping[str, Any],
    target_component: Mapping[str, Any],
    source_interface: Mapping[str, Any],
    target_interface: Mapping[str, Any],
    source_pin: str,
    target_pin: str,
    label: str,
    conductor_role: str,
    conductor_count: int,
    reason: str,
) -> MutableMapping[str, Any]:
    source_id = str(source_component.get("id") or "")
    target_id = str(target_component.get("id") or "")
    classification = "ac_return" if conductor_role == "ac_return" else "ac_power"
    signal_role = "AC_COMMON" if conductor_role == "ac_return" else "AC_LINE"
    return {
        "id": edge_id,
        "from": source_id,
        "to": target_id,
        "source_component_id": source_id,
        "target_component_id": target_id,
        "source_interface_id": str(source_interface.get("id") or ""),
        "target_interface_id": str(target_interface.get("id") or ""),
        "from_interface_id": str(source_interface.get("id") or ""),
        "to_interface_id": str(target_interface.get("id") or ""),
        "source_pin": source_pin,
        "target_pin": target_pin,
        "from_pin": source_pin,
        "to_pin": target_pin,
        "classification": classification,
        "connection_kind": classification,
        "kind": "resource",
        "primary_kind": "resource",
        "wire_kind": "power",
        "protocol": "24vac_field" if "24" in label else "ac_power",
        "signal_role": signal_role,
        "signal_roles": [signal_role],
        "power_conductors": [conductor_role],
        "label": label,
        "display_label": label,
        "net_id": slug(label),
        "conductor_count": max(1, int(conductor_count or 1)),
        "compatibility_status": "unverified",
        "verification_status": "requires_confirmation",
        "reason": reason,
        "assumptions": [
            "Verify transformer secondary rating, load current, triac thermal margin, creepage/clearance, terminal assignment, and field-wiring protection."
        ],
        "repair_provenance": [],
    }


def repair_external_isolated_source_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Normalize external transformers and isolated supplies as branch sources.

    A field transformer or isolated wall supply is an operating source at the
    product boundary, even though it is not onboard energy storage. Generated
    graphs often preserve its voltage and terminals while categorizing it as a
    generic converter, causing the source compiler to invent a provisional
    battery. This pass establishes only the declared secondary/output contract
    and never bridges isolated returns together.
    """
    for component in architecture.get("components") or []:
        if not isinstance(component, MutableMapping):
            continue
        text = _ac_contract_identity(component)
        external_source = bool(re.search(
            r"\b(?:external|off[ -]?board|wall|plug[ -]?in|class 2|listed)\b", text
        ))
        transformer = bool(re.search(r"\btransformer\b", text))
        isolated_supply = bool(re.search(
            r"\b(?:isolated|class 2)\b.{0,40}\b(?:supply|adapter|power source)\b|"
            r"\b(?:supply|adapter|power source)\b.{0,40}\b(?:isolated|class 2)\b",
            text,
        ))
        if not (transformer or isolated_supply or (external_source and re.search(r"\b(?:ac|dc|logic)\s+supply\b", text))):
            continue

        before = {
            "category": component.get("category"),
            "normalized_category": component.get("normalized_category"),
            "capabilities": list(component.get("capabilities") or []),
            "power_requirements": dict(component.get("power_requirements") or {}),
        }
        capabilities = _effective_capabilities(component)
        capabilities.update({"provides_power", "external_interface", "self_powered"})
        capabilities.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return",
            "energy_storage", "battery_charger", "charging_only",
        })
        component["capabilities"] = sorted(capabilities)
        component["category"] = "External power source"
        component["normalized_category"] = "external_power_source"
        component["self_powered"] = True
        component["power_requirements"] = {
            **dict(component.get("power_requirements") or {}),
            "requires_positive_supply": False,
            "requires_return": False,
            "self_powered": True,
        }

        ac_match = re.search(r"\b([0-9]+(?:\.[0-9]+)?)\s*v\s*ac\b|\b([0-9]+(?:\.[0-9]+)?)\s*vac\b", text)
        dc_match = re.search(r"\b([0-9]+(?:\.[0-9]+)?)\s*v(?:\s*dc)?\b", text)
        if transformer or ac_match:
            voltage = float(next(value for value in (ac_match.group(1), ac_match.group(2)) if value)) if ac_match else None
            line = _ensure_discrete_interface(
                component,
                pin="SECONDARY_LINE",
                name="Isolated AC secondary line",
                direction="output",
                interface_role="ac_secondary_line",
                interface_kind="power_source",
                signal_roles=["AC_LINE"],
                current_role="source",
            )
            common = _ensure_discrete_interface(
                component,
                pin="SECONDARY_COMMON",
                name="Isolated AC secondary common",
                direction="passive",
                interface_role="ac_secondary_common",
                interface_kind="ground",
                signal_roles=["AC_COMMON"],
                current_role="return",
            )
            if voltage is not None:
                line["voltage_domain"] = voltage
            common["voltage_domain"] = 0.0
            component["isolation_boundary"] = component.get("isolation_boundary") or "external transformer secondary isolated from primary/mains"
        else:
            voltage = float(dc_match.group(1)) if dc_match else None
            positive = _ensure_discrete_interface(
                component,
                pin="VOUT+",
                name="Isolated regulated output",
                direction="output",
                interface_role="regulated_output",
                interface_kind="power_source",
                signal_roles=["POSITIVE"],
                current_role="source",
            )
            common = _ensure_discrete_interface(
                component,
                pin="VOUT-",
                name="Isolated output return",
                direction="passive",
                interface_role="output_return",
                interface_kind="ground",
                signal_roles=["GROUND"],
                current_role="return",
            )
            if voltage is not None:
                positive["voltage_domain"] = voltage
            common["voltage_domain"] = 0.0
            component["isolation_boundary"] = component.get("isolation_boundary") or "isolated output; do not bond to other domains without an explicit requirement"

        after = {
            "category": component.get("category"),
            "normalized_category": component.get("normalized_category"),
            "capabilities": list(component.get("capabilities") or []),
            "power_requirements": dict(component.get("power_requirements") or {}),
        }
        if before != after:
            _append_repair(architecture, None, repair_record(
                "REPAIR.EXTERNAL_ISOLATED_SOURCE_CONTRACT",
                "component",
                str(component.get("id") or "external_source"),
                "source_contract",
                before,
                after,
                0.99,
                True,
            ))


def repair_isolated_ac_switching_chains(architecture: MutableMapping[str, Any]) -> None:
    """Compile controller -> isolation -> AC switch -> load chains.

    This is a product-independent closure for discrete optotriac/SSR gate
    couplers, power triacs, and two-wire AC loads. It keeps logic and field
    returns isolated, models line/common instead of fictitious DC VCC/GND on
    passive switching parts, and expands aggregate channel banks without
    inventing a catalog part.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}

    opto_banks = [component for component in components.values() if re.search(
        r"\b(?:opto[ -]?triac|photo[ -]?triac|phototriac|moc30[0-9]{2})\b",
        _ac_contract_identity(component),
    )]
    triac_banks = [component for component in components.values() if re.search(
        r"\b(?:power\s+)?triacs?\b",
        _ac_contract_identity(component),
    ) and component not in opto_banks]
    ac_loads = [component for component in components.values() if (
        re.search(r"\b(?:valves?|solenoids?|contactor coils?|relay coils?|ac loads?|zone loads?)\b", _ac_contract_identity(component))
        and re.search(r"\b(?:[0-9]+(?:\.[0-9]+)?\s*v\s*ac|vac|ac load)\b", _ac_contract_identity(component))
    )]
    ac_sources = [component for component in components.values() if (
        _real_operating_source(component)
        and re.search(r"\b(?:transformer|vac|v\s*ac|ac secondary|class 2)\b", _ac_contract_identity(component))
    )]
    controllers = [component for component in components.values() if (
        "controller" in _effective_capabilities(component)
        and not _real_operating_source(component)
    )]

    for opto in opto_banks:
        before = list(opto.get("capabilities") or [])
        caps = _effective_capabilities(opto)
        caps.update({"passive", "switching_element", "isolation_device"})
        caps.difference_update({
            "driver", "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host", "communication_controller",
        })
        opto["capabilities"] = sorted(caps)
        opto["category"] = "Isolation driver"
        opto["normalized_category"] = "isolation_driver"
        opto["power_requirements"] = {
            **dict(opto.get("power_requirements") or {}),
            "requires_positive_supply": False,
            "requires_return": False,
            "self_powered": False,
        }
        opto["channel_count"] = _declared_quantity(opto)
        opto["electrical_role"] = "isolated AC gate-control bank"
        _append_repair(architecture, None, repair_record(
            "REPAIR.OPTOTRIAC_CONTROL_TRANSFER_SEMANTICS",
            "component", str(opto.get("id")), "capabilities", before,
            list(opto.get("capabilities") or []), 0.995, True,
        ))

    for triac in triac_banks:
        before = list(triac.get("capabilities") or [])
        caps = _effective_capabilities(triac)
        caps.update({"driver", "switching_element", "power_switching", "passive"})
        caps.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host",
        })
        triac["capabilities"] = sorted(caps)
        triac["power_requirements"] = {
            **dict(triac.get("power_requirements") or {}),
            "requires_positive_supply": False,
            "requires_return": False,
            "self_powered": False,
        }
        triac["channel_count"] = _declared_quantity(triac)
        triac["electrical_role"] = "multi-channel AC switching bank"
        _append_repair(architecture, None, repair_record(
            "REPAIR.POWER_TRIAC_AC_PATH_SEMANTICS",
            "component", str(triac.get("id")), "capabilities", before,
            list(triac.get("capabilities") or []), 0.995, True,
        ))

    for load in ac_loads:
        before = list(load.get("capabilities") or [])
        caps = _effective_capabilities(load)
        caps.update({"actuator", "inductive_load", "passive", "ac_load"})
        caps.difference_update({
            "consumes_power", "requires_positive_supply", "requires_return",
            "protocol_device", "protocol_host",
        })
        load["capabilities"] = sorted(caps)
        load["power_requirements"] = {
            **dict(load.get("power_requirements") or {}),
            "requires_positive_supply": False,
            "requires_return": False,
            "self_powered": False,
        }
        load["channel_count"] = _declared_quantity(load)
        load["ac_power_requirements"] = {
            "requires_switched_line": True,
            "requires_ac_common": True,
            "nominal_voltage_vac": next(iter(_declared_voltage_values(load.get("voltage"), load.get("label"))), None),
        }
        _append_repair(architecture, None, repair_record(
            "REPAIR.AC_TWO_WIRE_LOAD_SEMANTICS",
            "component", str(load.get("id")), "capabilities", before,
            list(load.get("capabilities") or []), 0.995, True,
        ))

    if not (opto_banks and triac_banks and ac_loads):
        architecture["connections"] = connections
        return

    # Only close automatically when the chain is unique at the subsystem level.
    if len(opto_banks) != 1 or len(triac_banks) != 1 or len(ac_sources) != 1:
        architecture["connections"] = connections
        return
    opto = opto_banks[0]
    triac = triac_banks[0]
    source = ac_sources[0]
    channel_count = max(_declared_quantity(opto), _declared_quantity(triac), max((_declared_quantity(load) for load in ac_loads), default=1))

    opto_input = _ensure_discrete_interface(
        opto, pin=f"CONTROL_IN[1..{channel_count}]", name="Optotriac LED control inputs",
        direction="input", interface_role="isolated_gate_control_input",
        interface_kind="control", signal_roles=["GATE_CONTROL"],
    )
    opto_output = _ensure_discrete_interface(
        opto, pin=f"ISOLATED_OUT[1..{channel_count}]", name="Floating optotriac outputs",
        direction="output", interface_role="isolated_gate_output",
        interface_kind="control", signal_roles=["ISOLATED_GATE_DRIVE"],
    )
    triac_gate = _ensure_discrete_interface(
        triac, pin=f"GATE[1..{channel_count}]", name="Power-triac gate inputs",
        direction="input", interface_role="gate_input",
        interface_kind="control", signal_roles=["ISOLATED_GATE_DRIVE"],
    )
    triac_line = _ensure_discrete_interface(
        triac, pin="AC_LINE_IN", name="Unswitched AC line input",
        direction="input", interface_role="ac_line_input",
        interface_kind="power_input", signal_roles=["AC_LINE"], current_role="load",
    )
    triac_output = _ensure_discrete_interface(
        triac, pin=f"SWITCHED_LINE[1..{channel_count}]", name="Switched AC zone outputs",
        direction="output", interface_role="switched_ac_output",
        interface_kind="power_source", signal_roles=["AC_LINE"], current_role="source",
    )

    source_line = next((interface for interface in source.get("typed_interfaces") or [] if (
        isinstance(interface, Mapping)
        and interface.get("interface_kind") == "power_source"
        and re.search(r"\b(?:line|hot|secondary|ac)\b", token(" ".join(str(interface.get(key) or "") for key in ("id", "name", "pin", "interface_role"))))
    )), None)
    source_common = next((interface for interface in source.get("typed_interfaces") or [] if (
        isinstance(interface, Mapping)
        and interface.get("interface_kind") == "ground"
    )), None)
    if source_line is None or source_common is None:
        architecture["connections"] = connections
        return

    if len(controllers) == 1 and not _edge_between(connections, str(controllers[0].get("id")), str(opto.get("id"))):
        controller = controllers[0]
        controller_output = next((interface for interface in controller.get("typed_interfaces") or [] if (
            isinstance(interface, Mapping)
            and token(interface.get("direction")) in {"output", "bidirectional"}
            and token(interface.get("interface_kind")) in {"control", "data", "gpio"}
            and re.search(r"\b(?:zone|gpio|output|control|valve)\b", token(" ".join(str(interface.get(key) or "") for key in ("id", "name", "pin", "interface_role"))))
        )), None)
        if controller_output is None:
            controller_output = _ensure_discrete_interface(
                controller, pin=f"ZONE_CONTROL[1..{channel_count}]", name="Zone control outputs",
                direction="output", interface_role="zone_control_output",
                interface_kind="control", signal_roles=["GATE_CONTROL"],
            )
        edge_id = _unique_connection_id(f"{controller.get('id')}_to_{opto.get('id')}_zone_control", used_ids)
        edge = _generic_control_edge(
            edge_id=edge_id,
            source_component=controller,
            target_component=opto,
            source_interface=controller_output,
            target_interface=opto_input,
            source_pin=str(controller_output.get("pin") or f"ZONE_CONTROL[1..{channel_count}]"),
            target_pin=str(opto_input.get("pin") or f"CONTROL_IN[1..{channel_count}]"),
            protocol="gpio",
            signal_role="GATE_CONTROL",
            label="ZONE_GATE_CONTROL_BANK",
            reason="Connected the unique controller output bank to the isolated AC gate-control bank; verify LED series resistance and GPIO current limits.",
        )
        edge["conductor_count"] = channel_count
        connections.append(edge)

    if not _edge_between(connections, str(opto.get("id")), str(triac.get("id"))):
        edge_id = _unique_connection_id(f"{opto.get('id')}_to_{triac.get('id')}_isolated_gate_drive", used_ids)
        edge = _generic_control_edge(
            edge_id=edge_id,
            source_component=opto,
            target_component=triac,
            source_interface=opto_output,
            target_interface=triac_gate,
            source_pin=str(opto_output.get("pin")),
            target_pin=str(triac_gate.get("pin")),
            protocol="isolated_gate_drive",
            signal_role="ISOLATED_GATE_DRIVE",
            label="ISOLATED_TRIAC_GATE_BANK",
            reason="Connected the floating optotriac outputs to the power-triac gate bank; verify gate resistor, snubber, zero-cross/non-zero-cross selection, and commutation margin.",
        )
        edge["conductor_count"] = 2 * channel_count
        connections.append(edge)

    if not _edge_between(connections, str(source.get("id")), str(triac.get("id")), contains="ac"):
        edge_id = _unique_connection_id(f"{source.get('id')}_to_{triac.get('id')}_ac_line", used_ids)
        connections.append(_make_ac_power_edge(
            edge_id=edge_id,
            source_component=source,
            target_component=triac,
            source_interface=source_line,
            target_interface=triac_line,
            source_pin=str(source_line.get("pin") or "SECONDARY_LINE"),
            target_pin=str(triac_line.get("pin") or "AC_LINE_IN"),
            label="24VAC_UNSWITCHED_LINE",
            conductor_role="ac_line",
            conductor_count=1,
            reason="Bound the AC switch bank to the unique isolated field-transformer secondary line.",
        ))

    for load in ac_loads:
        load_id = str(load.get("id") or "")
        load_count = max(1, _declared_quantity(load))
        load_line = _ensure_discrete_interface(
            load, pin=f"AC_LINE[1..{load_count}]", name="Switched AC load lines",
            direction="input", interface_role="ac_load_line",
            interface_kind="power_input", signal_roles=["AC_LINE"], current_role="load",
        )
        load_common = _ensure_discrete_interface(
            load, pin="AC_COMMON", name="AC load common",
            direction="passive", interface_role="ac_load_common",
            interface_kind="ground", signal_roles=["AC_COMMON"], current_role="return",
        )
        if not _edge_between(connections, str(triac.get("id")), load_id):
            edge_id = _unique_connection_id(f"{triac.get('id')}_to_{load_id}_switched_ac", used_ids)
            connections.append(_make_ac_power_edge(
                edge_id=edge_id,
                source_component=triac,
                target_component=load,
                source_interface=triac_output,
                target_interface=load_line,
                source_pin=str(triac_output.get("pin")),
                target_pin=str(load_line.get("pin")),
                label="24VAC_SWITCHED_ZONE_LINES",
                conductor_role="ac_line",
                conductor_count=load_count,
                reason="Connected each switched triac channel to its corresponding AC load line as an indexed bank.",
            ))
        if not _edge_between(connections, str(source.get("id")), load_id, contains="common"):
            edge_id = _unique_connection_id(f"{source.get('id')}_to_{load_id}_ac_common", used_ids)
            connections.append(_make_ac_power_edge(
                edge_id=edge_id,
                source_component=source,
                target_component=load,
                source_interface=source_common,
                target_interface=load_common,
                source_pin=str(source_common.get("pin") or "SECONDARY_COMMON"),
                target_pin=str(load_common.get("pin") or "AC_COMMON"),
                label="24VAC_FIELD_COMMON",
                conductor_role="ac_return",
                conductor_count=1,
                reason="Completed the two-wire AC load circuit to the same isolated transformer-secondary common; no logic-ground bond is implied.",
            ))

    architecture["connections"] = connections


def repair_isolated_relay_ac_switching_chains(architecture: MutableMapping[str, Any]) -> None:
    """Compile a unique isolated relay bank into an AC zone-load circuit.

    A model may represent an appliance-style relay module as a generic
    ``driver`` and omit the contact-side line/load edges. When the architecture
    contains exactly one isolated relay bank, one field AC source, and one AC
    load bank, the missing relationships are not an open-ended design choice:
    controller outputs drive relay inputs, field hot feeds COM, NO feeds each
    load, and the transformer common returns directly to the loads. Coil/module
    logic power remains a separate low-voltage obligation handled by the normal
    power-tree compiler.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}

    relay_banks = []
    for component in components.values():
        identity = _ac_contract_identity(component)
        pins_text = token(" ".join(str(value or "") for value in (
            component.get("pins"), component.get("interfaces"), component.get("typed_interfaces"),
        )))
        explicit_contact_bank = bool(
            re.search(r"\b(?:isolated relay|relay module|relay board|relay bank|electromechanical relay)\b", identity)
            or (
                re.search(r"\brelay\b", identity)
                and re.search(r"\b(?:com|common|no|normally open|nc|contact|load output)\b", pins_text)
            )
        )
        if not explicit_contact_bank or is_safety_control_component(component):
            continue
        if re.search(r"\b(?:relay coil|contactor coil|solenoid)\b", identity):
            continue
        relay_banks.append(component)

    ac_loads = [component for component in components.values() if (
        re.search(r"\b(?:valves?|solenoids?|ac loads?|zone loads?|irrigation zones?)\b", _ac_contract_identity(component))
        and re.search(r"\b(?:[0-9]+(?:\.[0-9]+)?\s*v\s*ac|vac|ac load)\b", _ac_contract_identity(component))
    )]
    ac_sources = [component for component in components.values() if (
        _real_operating_source(component)
        and re.search(r"\b(?:transformer|vac|v\s*ac|ac secondary|class 2)\b", _ac_contract_identity(component))
    )]
    controllers = [component for component in components.values() if (
        "controller" in _effective_capabilities(component)
        and not _real_operating_source(component)
    )]
    if len(relay_banks) != 1 or len(ac_sources) != 1 or not ac_loads:
        architecture["connections"] = connections
        return

    relay = relay_banks[0]
    source = ac_sources[0]
    channel_count = max(
        _declared_quantity(relay),
        max((_declared_quantity(load) for load in ac_loads), default=1),
    )
    before_caps = list(relay.get("capabilities") or [])
    relay_caps = _effective_capabilities(relay)
    relay_caps.update({"driver", "power_switching", "switching_element", "isolation_device"})
    relay["capabilities"] = sorted(relay_caps)
    relay["channel_count"] = channel_count
    relay["electrical_role"] = "isolated electromechanical AC switching bank"
    _append_repair(architecture, None, repair_record(
        "REPAIR.ISOLATED_RELAY_AC_SWITCH_SEMANTICS",
        "component", str(relay.get("id")), "capabilities", before_caps,
        list(relay.get("capabilities") or []), 0.98, True,
    ))

    source_line = next((interface for interface in source.get("typed_interfaces") or [] if (
        isinstance(interface, Mapping)
        and interface.get("interface_kind") == "power_source"
        and re.search(r"\b(?:line|hot|secondary|ac)\b", _interface_text(interface))
    )), None)
    source_common = next((interface for interface in source.get("typed_interfaces") or [] if (
        isinstance(interface, Mapping)
        and interface.get("interface_kind") == "ground"
    )), None)
    if source_line is None or source_common is None:
        architecture["connections"] = connections
        return

    relay_control = _ensure_discrete_interface(
        relay, pin=f"IN[1..{channel_count}]", name="Relay control input bank",
        direction="input", interface_role="relay_control_input",
        interface_kind="control", signal_roles=["CONTROL"], current_role="sink",
    )
    relay_common = _ensure_discrete_interface(
        relay, pin=f"COM[1..{channel_count}]", name="Relay field-line common contacts",
        direction="input", interface_role="relay_contact_common",
        interface_kind="power_input", signal_roles=["AC_LINE"], current_role="load",
    )
    relay_no = _ensure_discrete_interface(
        relay, pin=f"NO[1..{channel_count}]", name="Normally-open switched zone contacts",
        direction="output", interface_role="relay_switched_output",
        interface_kind="power_source", signal_roles=["AC_LINE"], current_role="source",
    )

    if len(controllers) == 1 and not _edge_between(connections, str(controllers[0].get("id")), str(relay.get("id"))):
        controller = controllers[0]
        controller_output = next((interface for interface in controller.get("typed_interfaces") or [] if (
            isinstance(interface, Mapping)
            and token(interface.get("direction")) in {"output", "bidirectional"}
            and re.search(r"\b(?:zone|gpio|output|control|relay)\b", _interface_text(interface))
        )), None)
        if controller_output is None:
            controller_output = _ensure_discrete_interface(
                controller, pin=f"ZONE_CONTROL[1..{channel_count}]", name="Zone relay controls",
                direction="output", interface_role="zone_control_output",
                interface_kind="control", signal_roles=["CONTROL"], current_role="source",
            )
        edge = _generic_control_edge(
            edge_id=_unique_connection_id(f"{controller.get('id')}_to_{relay.get('id')}_relay_control", used_ids),
            source_component=controller,
            target_component=relay,
            source_interface=controller_output,
            target_interface=relay_control,
            source_pin=str(controller_output.get("pin") or f"ZONE_CONTROL[1..{channel_count}]"),
            target_pin=str(relay_control.get("pin")),
            protocol="gpio",
            signal_role="CONTROL",
            label="ZONE_RELAY_CONTROL_BANK",
            reason="Connected the unique controller output bank to the isolated relay input bank; verify active polarity and boot-safe pull states.",
        )
        edge["conductor_count"] = channel_count
        connections.append(edge)

    if not _edge_between(connections, str(source.get("id")), str(relay.get("id")), contains="ac"):
        connections.append(_make_ac_power_edge(
            edge_id=_unique_connection_id(f"{source.get('id')}_to_{relay.get('id')}_ac_hot", used_ids),
            source_component=source,
            target_component=relay,
            source_interface=source_line,
            target_interface=relay_common,
            source_pin=str(source_line.get("pin") or "SECONDARY_LINE"),
            target_pin=str(relay_common.get("pin")),
            label="24VAC_RELAY_COMMON_FEED",
            conductor_role="ac_line",
            conductor_count=1,
            reason="Fed the isolated field AC hot conductor to the relay contact common bank.",
        ))

    for load in ac_loads:
        load_id = str(load.get("id") or "")
        load_count = max(1, _declared_quantity(load))
        load_caps = _effective_capabilities(load)
        load_caps.update({"actuator", "inductive_load", "passive", "ac_load"})
        load_caps.difference_update({"consumes_power", "requires_positive_supply", "requires_return"})
        load["capabilities"] = sorted(load_caps)
        load["power_requirements"] = {
            **dict(load.get("power_requirements") or {}),
            "requires_positive_supply": False,
            "requires_return": False,
        }
        load_line = _ensure_discrete_interface(
            load, pin=f"AC_LINE[1..{load_count}]", name="Switched AC load lines",
            direction="input", interface_role="ac_load_line",
            interface_kind="power_input", signal_roles=["AC_LINE"], current_role="load",
        )
        load_common = _ensure_discrete_interface(
            load, pin="AC_COMMON", name="AC load common",
            direction="passive", interface_role="ac_load_common",
            interface_kind="ground", signal_roles=["AC_COMMON"], current_role="return",
        )
        if not _edge_between(connections, str(relay.get("id")), load_id):
            connections.append(_make_ac_power_edge(
                edge_id=_unique_connection_id(f"{relay.get('id')}_to_{load_id}_switched_ac", used_ids),
                source_component=relay,
                target_component=load,
                source_interface=relay_no,
                target_interface=load_line,
                source_pin=str(relay_no.get("pin")),
                target_pin=str(load_line.get("pin")),
                label="24VAC_RELAY_SWITCHED_ZONES",
                conductor_role="ac_line",
                conductor_count=load_count,
                reason="Connected each normally-open relay contact to its corresponding irrigation-zone load line.",
            ))
        if not _edge_between(connections, str(source.get("id")), load_id, contains="common"):
            connections.append(_make_ac_power_edge(
                edge_id=_unique_connection_id(f"{source.get('id')}_to_{load_id}_ac_common", used_ids),
                source_component=source,
                target_component=load,
                source_interface=source_common,
                target_interface=load_common,
                source_pin=str(source_common.get("pin") or "SECONDARY_COMMON"),
                target_pin=str(load_common.get("pin")),
                label="24VAC_FIELD_COMMON",
                conductor_role="ac_return",
                conductor_count=1,
                reason="Completed the two-wire 24 VAC zone circuit to the isolated transformer-secondary common.",
            ))

    architecture["connections"] = connections



def _interface_text(interface: Mapping[str, Any]) -> str:
    return token(" ".join(str(interface.get(key) or "") for key in (
        "id", "name", "pin", "protocol", "interface_kind", "kind",
        "interface_role", "signal_role", "signal_roles", "direction",
    )))


def _explicit_analog_interfaces(
    component: MutableMapping[str, Any], *, output: bool
) -> List[MutableMapping[str, Any]]:
    """Return only explicitly declared analog source/input terminals.

    This intentionally does not invent an ADC from a generic GPIO. A terminal
    must declare analog/ADC semantics in its protocol, role, name, or pin.
    """
    matches: List[MutableMapping[str, Any]] = []
    desired = {"output", "bidirectional", "passive"} if output else {"input", "bidirectional", "passive"}
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, MutableMapping):
            continue
        text = _interface_text(interface)
        direction = token(interface.get("direction")) or "passive"
        protocol = token(interface.get("protocol"))
        if direction not in desired:
            continue
        if protocol == "analog" or re.search(r"\b(?:analog|adc|ain|aout|sensor output)\b", text):
            matches.append(interface)
    return matches


def repair_unambiguous_analog_source_bindings(architecture: MutableMapping[str, Any]) -> None:
    """Bind an isolated analog source to one provably best free ADC input.

    The closure is conservative: exact analog terminals must already exist,
    occupied ADC interfaces are excluded, and a connection is created only
    when the highest-ranked target is unique. Equivalent choices remain a
    user-visible blocker instead of being selected arbitrarily.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}
    occupied_targets = {
        str(edge.get("target_interface_id") or edge.get("to_interface_id") or "")
        for edge in connections
        if token(edge.get("protocol")) == "analog"
    }

    for source_id, source in components.items():
        source_interfaces = _explicit_analog_interfaces(source, output=True)
        if not source_interfaces:
            continue
        if any(
            source_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}
            and token(edge.get("protocol")) == "analog"
            for edge in connections
        ):
            continue
        # Multiple declared outputs require channel mapping rather than a
        # blanket one-wire repair.
        if len(source_interfaces) != 1:
            continue
        source_interface = source_interfaces[0]
        candidates: List[Tuple[int, str, MutableMapping[str, Any], MutableMapping[str, Any]]] = []
        for host_id, host in components.items():
            if host_id == source_id:
                continue
            caps = _effective_capabilities(host)
            identity = _ac_contract_identity(host)
            if not (caps & {"controller", "compute", "single_board_computer", "protocol_host"} or re.search(r"\b(?:mcu|microcontroller|controller|plc|fpga|adc)\b", identity)):
                continue
            for interface in _explicit_analog_interfaces(host, output=False):
                interface_id = str(interface.get("id") or "")
                if interface_id and interface_id in occupied_targets:
                    continue
                text = _interface_text(interface)
                score = 30
                if token(interface.get("protocol")) == "analog":
                    score += 10
                if re.search(r"\b(?:adc|ain|analog input)\b", text):
                    score += 8
                if re.search(r"\b(?:reserved|debug|boot|strap|occupied|unavailable)\b", text):
                    score -= 40
                # Prefer a declared range that contains the source range, but
                # never fabricate either range merely to win the ranking.
                source_range = source.get("analog_output_range_v") or source.get("output_range_v")
                input_range = interface.get("input_range_v") or host.get("analog_input_range_v") or host.get("input_range_v")
                if isinstance(source_range, (list, tuple)) and len(source_range) >= 2 and isinstance(input_range, (list, tuple)) and len(input_range) >= 2:
                    try:
                        if float(input_range[0]) <= float(source_range[0]) and float(input_range[1]) >= float(source_range[1]):
                            score += 12
                        else:
                            score -= 100
                    except (TypeError, ValueError):
                        pass
                candidates.append((score, host_id, host, interface))
        viable = [item for item in candidates if item[0] > 0]
        if not viable:
            continue
        viable.sort(key=lambda item: (-item[0], item[1], str(item[3].get("id") or "")))
        if len(viable) > 1 and viable[0][0] == viable[1][0]:
            continue
        _, host_id, host, target_interface = viable[0]
        edge_id = _unique_connection_id(f"{source_id}_to_{host_id}_analog_signal", used_ids)
        source_pin = str(source_interface.get("pin") or source_interface.get("name") or "ANALOG_OUT")
        target_pin = str(target_interface.get("pin") or target_interface.get("name") or "ADC_IN")
        edge = _generic_control_edge(
            edge_id=edge_id,
            source_component=source,
            target_component=host,
            source_interface=source_interface,
            target_interface=target_interface,
            source_pin=source_pin,
            target_pin=target_pin,
            protocol="analog",
            signal_role="ANALOG",
            label=f"{source_id.upper()}_ANALOG_SIGNAL",
            reason="Bound the single isolated analog source to the unique highest-ranked free ADC input declared by the controller.",
            compatibility_status="unverified",
        )
        connections.append(edge)
        occupied_targets.add(str(target_interface.get("id") or ""))
        _append_repair(architecture, edge, repair_record(
            "REPAIR.UNAMBIGUOUS_ANALOG_BINDING", "connection", edge_id,
            "connections", None, edge_id, 0.96, True,
        ))
    architecture["connections"] = connections


def _power_net_role(edge: Mapping[str, Any]) -> str:
    classification = token(edge.get("classification") or edge.get("connection_kind") or edge.get("kind"))
    conductors = {token(value) for value in edge.get("power_conductors") or []}
    text = token(" ".join(str(edge.get(key) or "") for key in (
        "id", "label", "net_id", "source_pin", "target_pin", "from_pin", "to_pin",
    )))
    if classification in {"ground", "return", "ac return", "ac_return"} or conductors & {"return", "ac return", "ac_return"} or re.search(r"\b(?:gnd|ground|return|common|0v|vss)\b", text):
        return "return"
    if classification in {"positive power", "positive_power", "power", "ac power", "ac_power"} or conductors & {"positive", "ac line", "ac_line"} or re.search(r"\b(?:vbat|vcc|vdd|supply|line|switched|coil\+|positive)\b", text):
        return "feed"
    return ""


def repair_required_snubber_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Place one required floating RC snubber across one unambiguous load.

    The repair copies the exact two existing load nets; it does not choose RC
    values or claim a voltage/energy rating. Systems with multiple equally
    plausible loads remain blocked for explicit mapping.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    materials = {
        str(material.get("id") or ""): material
        for material in architecture.get("materials") or []
        if isinstance(material, Mapping) and material.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}

    for snubber_id, snubber in components.items():
        material = materials.get(str(snubber.get("part_id") or snubber.get("source_material_id") or snubber_id), {})
        snubber_text = token(_ac_contract_identity(snubber) + " " + " ".join(str(material.get(key) or "") for key in ("name", "exact_part", "why", "notes", "role")))
        if not re.search(r"\b(?:rc\s+snubber|snubber(?:\s+network|\s+module|\s+capacitor)?)\b", snubber_text):
            continue
        incident = [edge for edge in connections if snubber_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}]
        if len(incident) >= 2 or len(snubber.get("across_nets") or []) >= 2:
            continue

        load_candidates: List[Tuple[int, str, MutableMapping[str, Any], MutableMapping[str, Any], MutableMapping[str, Any]]] = []
        for load_id, load in components.items():
            if load_id == snubber_id:
                continue
            caps = _effective_capabilities(load)
            identity = _ac_contract_identity(load)
            if not (caps & {"actuator", "inductive_load"} or re.search(r"\b(?:coil|solenoid|valve|relay|contactor|motor|inductive load|transformer)\b", identity)):
                continue
            load_edges = [edge for edge in connections if load_id in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}]
            feed_edges = [edge for edge in load_edges if _power_net_role(edge) == "feed"]
            return_edges = [edge for edge in load_edges if _power_net_role(edge) == "return"]
            if len(feed_edges) != 1 or len(return_edges) != 1:
                continue
            score = 20
            load_words = {word for word in re.findall(r"[a-z0-9]+", identity) if len(word) >= 4}
            score += 4 * sum(1 for word in load_words if re.search(rf"\b{re.escape(word)}\b", snubber_text))
            if "inductive_load" in caps or re.search(r"\b(?:coil|solenoid|relay|contactor|motor)\b", identity):
                score += 5
            load_candidates.append((score, load_id, load, feed_edges[0], return_edges[0]))
        if not load_candidates:
            continue
        load_candidates.sort(key=lambda item: (-item[0], item[1]))
        if len(load_candidates) > 1 and load_candidates[0][0] == load_candidates[1][0]:
            continue
        _, load_id, load, feed_edge, return_edge = load_candidates[0]
        feed_net = str(feed_edge.get("net_id") or feed_edge.get("label") or feed_edge.get("id") or "switched_load")
        return_net = str(return_edge.get("net_id") or return_edge.get("label") or return_edge.get("id") or "load_return")
        if token(feed_net) == token(return_net):
            continue

        terminal_a = _ensure_discrete_interface(
            snubber, pin="SNUBBER_A", name="Snubber terminal A", direction="passive",
            interface_role="snubber_terminal_a", interface_kind="control",
            signal_roles=["SNUBBER_A"],
        )
        terminal_b = _ensure_discrete_interface(
            snubber, pin="SNUBBER_B", name="Snubber terminal B", direction="passive",
            interface_role="snubber_terminal_b", interface_kind="ground",
            signal_roles=["SNUBBER_B"], current_role="return",
        )

        def load_endpoint(edge: MutableMapping[str, Any]) -> Tuple[str, str]:
            if _connection_endpoint_id(edge, source=True) == load_id:
                return str(edge.get("source_interface_id") or edge.get("from_interface_id") or ""), str(edge.get("source_pin") or edge.get("from_pin") or "")
            return str(edge.get("target_interface_id") or edge.get("to_interface_id") or ""), str(edge.get("target_pin") or edge.get("to_pin") or "")

        for role, original, terminal, net_name in (
            ("feed", feed_edge, terminal_a, feed_net),
            ("return", return_edge, terminal_b, return_net),
        ):
            load_interface_id, load_pin = load_endpoint(original)
            edge_id = _unique_connection_id(f"{load_id}_to_{snubber_id}_{role}", used_ids)
            classification = "ground" if role == "return" else str(original.get("classification") or original.get("connection_kind") or "positive_power")
            edge: MutableMapping[str, Any] = {
                "id": edge_id,
                "from": load_id,
                "to": snubber_id,
                "source_component_id": load_id,
                "target_component_id": snubber_id,
                "source_interface_id": load_interface_id,
                "target_interface_id": str(terminal.get("id") or ""),
                "from_interface_id": load_interface_id,
                "to_interface_id": str(terminal.get("id") or ""),
                "source_pin": load_pin or ("LOAD_LINE" if role == "feed" else "LOAD_RETURN"),
                "target_pin": str(terminal.get("pin") or ""),
                "from_pin": load_pin or ("LOAD_LINE" if role == "feed" else "LOAD_RETURN"),
                "to_pin": str(terminal.get("pin") or ""),
                "classification": classification,
                "connection_kind": classification,
                "kind": "resource",
                "primary_kind": "resource",
                "wire_kind": "power",
                "wire_class": classification,
                "power_conductors": ["return" if role == "return" else "positive"],
                "signal_roles": ["SNUBBER_RETURN" if role == "return" else "SNUBBER_PROTECTED_NET"],
                "signal_role": "SNUBBER_RETURN" if role == "return" else "SNUBBER_PROTECTED_NET",
                "label": net_name,
                "display_label": net_name,
                "net_id": net_name,
                "compatibility_status": "compatible",
                "verification_status": "requires_confirmation",
                "reason": "Placed the required snubber terminal on the exact existing load net; verify RC values, voltage rating, pulse energy, and physical placement at the load/switch.",
                "repair_provenance": [],
            }
            connections.append(edge)
            _append_repair(architecture, edge, repair_record(
                "REPAIR.REQUIRED_SNUBBER_ACROSS_LOAD", "connection", edge_id,
                "connections", None, edge_id, 0.97, True,
            ))
        snubber["across_nets"] = [feed_net, return_net]
        snubber["verification_status"] = "requires_confirmation"
        snubber.setdefault("verification_requirements", []).append(
            "Verify RC values, working-voltage rating, pulse-energy rating, thermal behavior, and placement across the intended switched/inductive load."
        )
        _append_repair(architecture, None, repair_record(
            "REPAIR.REQUIRED_SNUBBER_ACROSS_LOAD", "component", snubber_id,
            "across_nets", None, [feed_net, return_net], 0.97, True,
        ))
    architecture["connections"] = connections


def repair_required_across_net_protection_contracts(architecture: MutableMapping[str, Any]) -> None:
    """Connect unambiguous TVS/MOV protection across its declared domain.

    Across-net protection is completed only when the protected signal/domain
    and local reference are uniquely identifiable. The repair records the
    clamped nets and preserves voltage/energy-rating verification rather than
    silently selecting a part.
    """
    components: Dict[str, MutableMapping[str, Any]] = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, MutableMapping) and component.get("id")
    }
    materials = {
        str(material.get("id") or ""): material
        for material in architecture.get("materials") or []
        if isinstance(material, Mapping) and material.get("id")
    }
    connections: List[MutableMapping[str, Any]] = [
        edge for edge in architecture.get("connections") or []
        if isinstance(edge, MutableMapping)
    ]
    used_ids = {str(edge.get("id") or "") for edge in connections}

    for protection_id, protection in components.items():
        material = materials.get(str(protection.get("part_id") or protection.get("source_material_id") or protection_id), {})
        text = token(" ".join([
            _ac_contract_identity(protection),
            " ".join(str(material.get(key) or "") for key in ("name", "exact_part", "why", "notes", "role")),
        ]))
        if not re.search(r"\b(?:tvs(?: diode)?|transient voltage suppressor|mov|varistor)\b", text):
            continue
        incident = [edge for edge in connections if protection_id in {
            _connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)
        }]
        if len(incident) >= 2 or len(protection.get("across_nets") or []) >= 2:
            continue

        protected_terminal = _ensure_discrete_interface(
            protection, pin="PROTECTED_NET", name="Protected net terminal",
            direction="passive", interface_role="protected_net",
            interface_kind="control", signal_roles=["PROTECTED_SIGNAL"],
        )
        clamp_terminal = _ensure_discrete_interface(
            protection, pin="CLAMP_RETURN", name="Clamp return terminal",
            direction="passive", interface_role="clamp_return",
            interface_kind="ground", signal_roles=["GROUND"], current_role="return",
        )

        # Input/sensor protection: match the named field input to one live signal
        # edge and clamp to the receiving controller's local reference.
        subject_tokens = [
            word for word in re.findall(r"[a-z0-9]+", text)
            if word not in {"input", "tvs", "diode", "transient", "voltage", "suppressor", "protection", "required", "across", "logic", "return"}
            and len(word) >= 4
        ]
        signal_candidates: List[Tuple[int, MutableMapping[str, Any], str, str]] = []
        for edge in connections:
            edge_class = token(edge.get("classification") or edge.get("connection_kind"))
            if edge_class not in {"control", "data", "signal"}:
                continue
            edge_text = token(" ".join(str(edge.get(key) or "") for key in (
                "id", "label", "interface", "description", "source_pin", "target_pin",
            )))
            source_id = _connection_endpoint_id(edge, source=True)
            target_id = _connection_endpoint_id(edge, source=False)
            endpoint_text = token(_ac_contract_identity(components.get(source_id, {})) + " " + _ac_contract_identity(components.get(target_id, {})))
            score = sum(1 for word in subject_tokens if re.search(rf"\b{re.escape(word)}\b", edge_text + " " + endpoint_text))
            if score > 0:
                # Explicitly named input/sense nets outrank broad endpoint-name
                # matches. Duplicate normalized/repaired edges between the same
                # endpoint pair still represent one physical protected net.
                if re.search(r"\b(?:input|sense|signal)\b", edge_text):
                    score += 2
                signal_candidates.append((score, edge, source_id, target_id))
        selected_signal: Optional[Tuple[MutableMapping[str, Any], str, str]] = None
        if signal_candidates:
            best_score = max(item[0] for item in signal_candidates)
            best = [item for item in signal_candidates if item[0] == best_score]
            endpoint_pairs = {(item[2], item[3]) for item in best}
            if len(endpoint_pairs) == 1:
                _, edge, source_id, target_id = sorted(best, key=lambda item: str(item[1].get("id") or ""))[0]
                selected_signal = (edge, source_id, target_id)
        if selected_signal is not None:
            protected_edge, source_id, target_id = selected_signal
            receiving_id = target_id
            receiving = components.get(receiving_id)
            if receiving is None or "controller" not in _effective_capabilities(receiving):
                other = components.get(source_id)
                if other is not None and "controller" in _effective_capabilities(other):
                    receiving_id, receiving = source_id, other
            if receiving is not None:
                receiving_ground = _operating_input_ground(receiving)
                if receiving_ground is not None:
                    source_component = components.get(source_id) or receiving
                    protected_pin = str(protected_edge.get("source_pin") or protected_edge.get("from_pin") or "SIGNAL")
                    edge_id = _unique_connection_id(f"{protection_id}_to_{source_id}_protected_signal", used_ids)
                    signal_edge = _generic_control_edge(
                        edge_id=edge_id,
                        source_component=protection,
                        target_component=source_component,
                        source_interface=protected_terminal,
                        target_interface=next((interface for interface in source_component.get("typed_interfaces") or [] if str(interface.get("pin") or "") == protected_pin), protected_terminal),
                        source_pin="PROTECTED_NET",
                        target_pin=protected_pin,
                        protocol="surge_clamp",
                        signal_role="PROTECTED_SIGNAL",
                        label=f"{slug(protected_edge.get('label') or 'input').upper()}_TVS_CLAMP",
                        reason="Connected the declared input TVS to the unique named field-input net; verify standoff voltage, capacitance, surge waveform, and connector placement.",
                        compatibility_status="unverified",
                    )
                    connections.append(signal_edge)
                    edge_id = _unique_connection_id(f"{protection_id}_to_{receiving_id}_clamp_return", used_ids)
                    return_edge = _make_power_edge(
                        architecture,
                        edge_id=edge_id,
                        source_component=receiving,
                        target_component=protection,
                        ground=True,
                        source_interface_id=str(receiving_ground.get("id") or ""),
                        target_interface_id=str(clamp_terminal.get("id") or ""),
                        source_pin=str(receiving_ground.get("pin") or "GND"),
                        target_pin="CLAMP_RETURN",
                        rule="REPAIR.INPUT_TVS_LOCAL_REFERENCE",
                        reason="Connected the TVS clamp return to the receiving controller's local logic reference without crossing an isolation boundary.",
                        confidence=0.98,
                    )
                    return_edge["compatibility_status"] = "unverified"
                    connections.append(return_edge)
                    protection["across_nets"] = [
                        str(protected_edge.get("net_id") or protected_edge.get("label") or "protected_input"),
                        str(receiving_ground.get("net_id") or receiving_ground.get("pin") or "logic_return"),
                    ]
                    _append_repair(architecture, None, repair_record(
                        "REPAIR.REQUIRED_INPUT_TVS_ACROSS_NET",
                        "component", protection_id, "across_nets", None,
                        list(protection.get("across_nets") or []), 0.97, True,
                    ))
                    continue

        # Power-domain MOV/TVS: clamp only when one matching AC/DC source exists.
        source_candidates = [component for component in components.values() if _real_operating_source(component)]
        if len(source_candidates) == 1:
            source = source_candidates[0]
            positive = next((interface for interface in source.get("typed_interfaces") or [] if interface.get("interface_kind") == "power_source"), None)
            common = next((interface for interface in source.get("typed_interfaces") or [] if interface.get("interface_kind") == "ground"), None)
            if positive is not None and common is not None:
                edge_id = _unique_connection_id(f"{source.get('id')}_to_{protection_id}_surge_line", used_ids)
                connections.append(_make_ac_power_edge(
                    edge_id=edge_id,
                    source_component=source,
                    target_component=protection,
                    source_interface=positive,
                    target_interface=protected_terminal,
                    source_pin=str(positive.get("pin") or "LINE"),
                    target_pin="PROTECTED_NET",
                    label="SURGE_PROTECTED_LINE",
                    conductor_role="ac_line" if re.search(r"\b(?:ac|vac|transformer)\b", _ac_contract_identity(source)) else "positive",
                    conductor_count=1,
                    reason="Connected the required surge suppressor to the unique source rail named by the architecture.",
                ))
                edge_id = _unique_connection_id(f"{source.get('id')}_to_{protection_id}_surge_return", used_ids)
                connections.append(_make_ac_power_edge(
                    edge_id=edge_id,
                    source_component=source,
                    target_component=protection,
                    source_interface=common,
                    target_interface=clamp_terminal,
                    source_pin=str(common.get("pin") or "RETURN"),
                    target_pin="CLAMP_RETURN",
                    label="SURGE_PROTECTED_RETURN",
                    conductor_role="ac_return" if re.search(r"\b(?:ac|vac|transformer)\b", _ac_contract_identity(source)) else "return",
                    conductor_count=1,
                    reason="Completed the required surge-suppressor return to the same source domain.",
                ))
                protection["across_nets"] = ["surge_protected_line", "surge_protected_return"]

    architecture["connections"] = connections


def repair_canonical_power_domain_records(architecture: MutableMapping[str, Any]) -> None:
    """Keep power-domain records aligned with the repaired live graph."""
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, Mapping) and component.get("id")
    }
    connections = [edge for edge in architecture.get("connections") or [] if isinstance(edge, Mapping)]
    domains = architecture.get("power_domains")
    if not isinstance(domains, list):
        return
    for domain in domains:
        if not isinstance(domain, MutableMapping):
            continue
        before = dict(domain)
        consumers = [str(value) for value in domain.get("consumer_component_ids") or [] if str(value) in components]
        sources = [str(value) for value in domain.get("source_component_ids") or [] if str(value) in components]
        protections = [str(value) for value in domain.get("protection_component_ids") or [] if str(value) in components]
        domain["consumer_component_ids"] = list(dict.fromkeys(consumers))
        domain["source_component_ids"] = list(dict.fromkeys(sources))
        domain["protection_component_ids"] = list(dict.fromkeys(protections))

        inferred_roots: Set[str] = set()
        return_nets: Set[str] = set(str(value) for value in domain.get("return_net_ids") or [] if value)
        for consumer_id in consumers:
            inferred_roots.update(_positive_power_roots_for_node(consumer_id, components, connections))
            for edge in connections:
                if consumer_id not in {_connection_endpoint_id(edge, source=True), _connection_endpoint_id(edge, source=False)}:
                    continue
                conductors = set(edge.get("power_conductors") or [])
                if conductors & {"return", "ac_return"} or token(edge.get("classification")) in {"ground", "ac return", "ac_return"}:
                    return_nets.add(str(edge.get("net_id") or edge.get("label") or "return_reference"))
        if not sources and len(inferred_roots) == 1:
            domain["source_component_ids"] = sorted(inferred_roots)
        if not return_nets and len(domain.get("source_component_ids") or []) == 1:
            source = components.get(str(domain["source_component_ids"][0]))
            if source:
                ground = next((interface for interface in source.get("typed_interfaces") or [] if interface.get("interface_kind") == "ground"), None)
                if ground:
                    return_nets.add(str(ground.get("net_id") or ground.get("id") or ground.get("pin") or "source_return"))
        if return_nets:
            domain["return_net_ids"] = sorted(return_nets)
            domain["return_reference"] = domain.get("return_reference") or sorted(return_nets)[0]
        if before != dict(domain):
            _append_repair(architecture, None, repair_record(
                "REPAIR.CANONICAL_POWER_DOMAIN_MEMBERSHIP",
                "power_domain", str(domain.get("id") or "power_domain"), "domain_contract",
                before, dict(domain), 0.99, True,
            ))


def repair_canonical_safety_function_records(architecture: MutableMapping[str, Any]) -> None:
    """Complete unambiguous detection-logic-actuation safety chains."""
    functions = architecture.get("safety_functions")
    if not isinstance(functions, list):
        return
    components = {
        str(component.get("id") or ""): component
        for component in architecture.get("components") or []
        if isinstance(component, Mapping) and component.get("id")
    }
    current_detectors = [cid for cid, component in components.items() if re.search(
        r"\b(?:current sensor|overcurrent|fuse|breaker|shunt)\b", _ac_contract_identity(component)
    )]
    controllers = [cid for cid, component in components.items() if "controller" in _effective_capabilities(component)]
    actuators = [cid for cid, component in components.items() if (
        _effective_capabilities(component) & {"power_switching", "driver", "safety_control"}
        or re.search(r"\b(?:triac|relay|contactor|load switch|power switch)\b", _ac_contract_identity(component))
    )]
    for safety in functions:
        if not isinstance(safety, MutableMapping):
            continue
        before = dict(safety)
        detection = [str(value) for value in safety.get("detection_component_ids") or [] if str(value) in components]
        logic = [str(value) for value in safety.get("logic_component_ids") or safety.get("controller_component_ids") or [] if str(value) in components]
        actuation = [str(value) for value in safety.get("actuation_component_ids") or safety.get("mitigation_component_ids") or [] if str(value) in components]
        hazard_text = token(" ".join(str(safety.get(key) or "") for key in ("id", "name", "hazard", "safe_state")))
        if not detection and re.search(r"\b(?:overcurrent|short|overload|fault current)\b", hazard_text) and current_detectors:
            detection = list(dict.fromkeys(current_detectors))
        if not logic and len(controllers) == 1:
            logic = list(controllers)
        if not actuation and actuators:
            # Prefer actual power switches over sensing/control-only drivers.
            ranked = sorted(actuators, key=lambda cid: (
                0 if re.search(r"\b(?:triac|relay|contactor|load switch|power switch)\b", _ac_contract_identity(components[cid])) else 1,
                cid,
            ))
            best_rank = 0 if ranked and re.search(r"\b(?:triac|relay|contactor|load switch|power switch)\b", _ac_contract_identity(components[ranked[0]])) else 1
            actuation = [cid for cid in ranked if (0 if re.search(r"\b(?:triac|relay|contactor|load switch|power switch)\b", _ac_contract_identity(components[cid])) else 1) == best_rank]
        safety["detection_component_ids"] = detection
        safety["logic_component_ids"] = logic
        safety["actuation_component_ids"] = actuation
        if not token(safety.get("safe_state")) and actuation:
            safety["safe_state"] = "de-energize the affected outputs and require a deliberate fault reset"
        safety.setdefault("diagnostic_coverage", "Unverified: validate sensor range, stuck-on output detection, and independent branch protection")
        safety.setdefault("reset_policy", "Latched fault; manual or authenticated reset only after current returns below the safe threshold")
        if before != dict(safety):
            _append_repair(architecture, None, repair_record(
                "REPAIR.CANONICAL_SAFETY_FUNCTION_CHAIN",
                "safety_function", str(safety.get("id") or "safety_function"), "chain",
                before, dict(safety), 0.94, True,
            ))


def apply_deterministic_repairs(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    """Apply the bounded repair sequence and return a copied architecture."""
    result = copy.deepcopy(dict(architecture or {}))
    result.setdefault("repair_log", [])
    repair_external_ac_load_bom_links(result)
    repair_external_isolated_source_contracts(result)
    repair_isolated_ac_switching_chains(result)
    repair_isolated_relay_ac_switching_chains(result)
    repair_required_operating_sources_from_materials(result)
    synthesize_required_protection_material_components(result)
    repair_required_bulk_capacitor_contracts(result)
    synthesize_uniquely_referenced_material_components(result)
    repair_host_cooling_accessory_contracts(result)
    repair_connection_component_endpoints(result)
    repair_declared_signal_interface_kinds(result)
    repair_passive_contact_power_misclassification(result)
    repair_linux_host_can_adapter_contracts(result)
    reclassify_mechanical_only_connections(result)
    repair_floating_motor_output_semantics(result)
    split_combined_power_return_connections(result)
    repair_encoder_auxiliary_supply_semantics(result)
    synthesize_explicit_mechanical_interfaces(result)
    repair_orphan_passive_contact_contracts(result)
    repair_passive_contact_switched_terminal_roles(result)
    repair_passive_contact_references(result)
    repair_connection_interface_endpoints(result)
    repair_passive_operating_voltage_domains(result)
    repair_usb_service_links_misclassified_as_uart(result)
    repair_positive_power_endpoint_bindings(result)
    repair_explicit_rf_antenna_links(result)
    repair_explicit_ac_field_load_links(result)
    repair_series_ac_current_monitor_links(result)
    repair_incompatible_endpoint_contracts(result)
    repair_single_operating_protocol_selection(result)
    repair_regulator_voltage_domains(result)
    repair_connected_power_input_voltage_metadata(result)
    repair_over_air_rf_relationships(result)
    # Bind unambiguous analog sources before power fanout so a sensor with a
    # missing signal path is still recognized as an active required module.
    repair_unambiguous_analog_source_bindings(result)
    # Establish explicit positive/return conductors before any fanout repair
    # searches for a grounded regulated rail. The final pass below still
    # refreshes metadata after all newly synthesized edges are present.
    repair_connection_compatibility_metadata(result)
    repair_miswired_low_voltage_power_domains(result)
    repair_standard_usb_host_power(result)
    repair_unique_compatible_power_tree(result)
    repair_estop_coil_return_loop(result)
    repair_watchdog_relay_common_supply(result)
    repair_motor_driver_serial_command_semantics(result)
    repair_smart_integrated_actuator_contracts(result)
    repair_contactor_coil_control_paths(result)
    repair_level_shifter_supply_rails(result)
    repair_required_i2c_device_fanout(result)
    repair_standalone_encoder_contracts(result)
    repair_unique_compatible_power_tree(result)
    repair_converter_input_returns_from_unique_source(result)
    repair_unique_root_common_returns(result)
    repair_missing_low_voltage_module_supplies(result)
    repair_unique_compatible_power_tree(result)
    repair_unique_root_common_returns(result)
    repair_required_encoder_feedback_paths(result)
    repair_missing_companion_power_returns(result)
    repair_missing_operating_returns(result)
    repair_missing_safety_control_returns(result)
    repair_unique_root_common_returns(result)
    repair_unpowered_safety_relay_supply(result)
    repair_obvious_simplex_uart_modes(result)
    repair_uart_crossed_pairs(result)
    repair_input_only_receiver_uart_mode(result)
    repair_standard_usb_host_power(result)
    repair_positive_power_endpoint_bindings(result)
    # Positive endpoint binding can expose a legacy edge that still carries
    # both positive and return semantics.  Split it in the same pass rather
    # than waiting for a second engine invocation, preserving idempotence.
    split_combined_power_return_connections(result)
    repair_connection_interface_endpoints(result)
    repair_passive_operating_voltage_domains(result)
    repair_usb_service_links_misclassified_as_uart(result)
    repair_explicit_rf_antenna_links(result)
    repair_explicit_ac_field_load_links(result)
    repair_series_ac_current_monitor_links(result)
    repair_incompatible_endpoint_contracts(result)
    repair_connection_compatibility_metadata(result)
    repair_isolated_ac_switching_chains(result)
    repair_isolated_relay_ac_switching_chains(result)
    repair_unambiguous_analog_source_bindings(result)
    repair_required_analog_conditioning_contracts(result)
    repair_required_bulk_capacitor_contracts(result)
    repair_required_snubber_contracts(result)
    repair_required_across_net_protection_contracts(result)
    split_explicit_across_net_passives(result)
    # Protection synthesis may create new connections after the earlier
    # endpoint-binding pass. Re-run ownership and compatibility normalization
    # so those edges cannot surface as GRAPH.INVALID_INTERFACE_ENDPOINT.
    repair_connection_component_endpoints(result)
    repair_connection_interface_endpoints(result)
    repair_passive_operating_voltage_domains(result)
    repair_connection_compatibility_metadata(result)
    remove_support_from_live_graph(result)
    repair_explicit_bus_membership(result)
    deduplicate_connections(result)
    result["nets"] = build_nets(result.get("connections") or [])
    repair_canonical_power_domain_records(result)
    repair_canonical_safety_function_records(result)
    return result
