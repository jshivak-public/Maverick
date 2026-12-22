"""Apply one constrained LLM graph-repair delta.

This boundary intentionally accepts only operations that reference existing
graph evidence.  It cannot add ratings, voltages, part identities, or verified
facts, even if a model includes them in its response.
"""

from copy import deepcopy
import re

from .prompt_contracts import ALLOWED_REPAIR_OPERATIONS


_CATEGORY_ALIASES = {
    "communication controller": "Communication / Controller",
    "can controller": "Communication / CAN Controller",
    "can transceiver": "Communication / CAN Transceiver",
    "storage": "Storage",
    "display": "Display",
    "power source": "Power Source",
    "power distribution": "Protection / Power Distribution",
    "fuse": "Protection / Power Distribution",
    "regulator": "Regulator",
    "support": "Assembly Support",
    "tool": "Tool",
}


def _token(value):
    return str(value or "").strip()


def _find(items, item_id):
    return next((item for item in items if _token(item.get("id")) == _token(item_id)), None)


def _interface_belongs(component, interface_id):
    return any(
        _token(interface.get("id")) == _token(interface_id)
        for interface in component.get("typed_interfaces") or []
        if isinstance(interface, dict)
    )


def _identity(component):
    return " ".join(
        str(component.get(key) or "")
        for key in (
            "id", "label", "name", "part_id", "exact_part", "model",
            "type", "category", "normalized_category", "canonical_role",
        )
    ).strip().lower()


def _mechanical_actuator(component):
    identity = _identity(component)
    role = " ".join(str(component.get(key) or "").lower() for key in (
        "canonical_role", "normalized_category", "type", "category",
    ))
    explicit = any(
        isinstance(interface, dict)
        and str(interface.get("kind") or "").lower() == "mechanical"
        and str(interface.get("direction") or "").lower() in {"output", "bidirectional", "structural"}
        for interface in component.get("typed_interfaces") or []
    )
    if explicit or any(token in role for token in ("actuator", "motor", "servo")):
        if "propeller" not in identity and "wheel" not in identity:
            return True
    motor = bool(re.search(r"\b(?:brushless|brushed|bldc|dc|ac|stepper|servo|gear[ -]?motor|linear actuator|motors?)\b", identity))
    driver_only = bool(re.search(r"\b(?:electronic speed controller|esc|motor driver|h[ -]?bridge|gate driver)\b", identity))
    physical_motor = bool(re.search(r"\b(?:motor bank|motor set|brushless motors?|bldc motors?|gearmotors?|servo motors?|\d+x\s*motors?)\b", identity))
    return motor and (not driver_only or physical_motor)


def _mechanical_load(component):
    identity = _identity(component)
    role = " ".join(str(component.get(key) or "").lower() for key in (
        "canonical_role", "normalized_category", "type", "category",
    ))
    return (
        "mechanical_load" in role
        or "mechanical load" in role
        or bool(re.search(r"\b(?:propellers?|props?|rotors?|blades?|wheels?|tires?|pulleys?|belts?|linkages?)\b", identity))
    )


def _unique_id(prefix, items):
    used = {_token(item.get("id")) for item in items if isinstance(item, dict)}
    candidate = re.sub(r"[^a-z0-9_]+", "_", str(prefix or "mechanical_connection").lower()).strip("_") or "mechanical_connection"
    base = candidate
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _ensure_mechanical_interface(component, *, direction, suffix, name):
    interfaces = [item for item in component.get("typed_interfaces") or [] if isinstance(item, dict)]
    for interface in interfaces:
        if str(interface.get("kind") or "").lower() != "mechanical":
            continue
        existing_direction = str(interface.get("direction") or "").lower()
        if existing_direction in {direction, "bidirectional", "structural"}:
            return _token(interface.get("id"))
    interface_id = _unique_id(f"{component.get('id')}_{suffix}", interfaces)
    interfaces.append({
        "id": interface_id,
        "component_id": _token(component.get("id")),
        "name": name,
        "kind": "mechanical",
        "direction": direction,
        "confidence": 0.72,
        "verification_status": "unverified",
        "source": "bounded_llm_patch_existing_component_relation",
    })
    component["typed_interfaces"] = interfaces
    legacy = [str(value) for value in component.get("interfaces") or [] if not isinstance(value, dict)]
    if name not in legacy:
        legacy.append(name)
    component["interfaces"] = legacy
    return interface_id


def _record(operation, original, repaired):
    return {
        "original_value": original,
        "repaired_value": repaired,
        "repair_rule": _token(operation.get("rule_id") or "llm_constrained_patch"),
        "confidence": min(max(float(operation.get("confidence") or 0.5), 0.0), 1.0),
        "evidence": operation.get("evidence") or [],
        "changed_buildability": bool(operation.get("changed_buildability")),
        "source": "bounded_llm_patch",
    }


def apply_repair_patch(result, patch):
    """Return a copied result with safe patch operations applied.

    Invalid or ambiguous operations are rejected and recorded.  The caller must
    always re-normalize and revalidate the returned graph.
    """
    updated = deepcopy(result or {})
    architecture = updated.get("architecture") if isinstance(updated.get("architecture"), dict) else updated
    components = architecture.setdefault("components", [])
    connections = architecture.setdefault("connections", [])
    component_by_id = {str(item.get("id")): item for item in components if isinstance(item, dict) and item.get("id")}
    existing_bus_ids = {
        _token(edge.get("bus_id") or edge.get("net_id"))
        for edge in connections
        if isinstance(edge, dict) and _token(edge.get("bus_id") or edge.get("net_id"))
    }
    existing_bus_ids.update(
        _token(net.get("id")) for net in architecture.get("nets") or []
        if isinstance(net, dict) and _token(net.get("id"))
    )
    accepted = []
    rejected = []

    operations = patch.get("operations") if isinstance(patch, dict) else []
    if not isinstance(operations, list):
        operations = []

    for index, operation in enumerate(operations[:24]):
        if not isinstance(operation, dict):
            rejected.append({"index": index, "reason": "operation_not_object"})
            continue
        kind = _token(operation.get("op") or operation.get("operation"))
        if kind not in ALLOWED_REPAIR_OPERATIONS:
            rejected.append({"index": index, "operation": kind, "reason": "operation_not_allowed"})
            continue

        if kind in {"replace_endpoint", "replace_interface"}:
            edge = _find(connections, operation.get("connection_id"))
            endpoint = _token(operation.get("endpoint"))
            if not edge or endpoint not in {"from", "to"}:
                rejected.append({"index": index, "operation": kind, "reason": "connection_or_endpoint_missing"})
                continue
            if kind == "replace_endpoint":
                value = _token(operation.get("value") or operation.get("repaired_value"))
                if value not in component_by_id:
                    rejected.append({"index": index, "operation": kind, "reason": "component_not_existing"})
                    continue
                field = endpoint
                original = edge.get(field)
                edge[field] = value
                edge[f"{endpoint}_component_id"] = value
            else:
                field = f"{endpoint}_interface_id"
                value = _token(operation.get("value") or operation.get("repaired_value"))
                component = component_by_id.get(_token(edge.get(endpoint)))
                if not component or not _interface_belongs(component, value):
                    rejected.append({"index": index, "operation": kind, "reason": "interface_not_on_endpoint"})
                    continue
                original = edge.get(field)
                edge[field] = value
            provenance = _record(operation, original, value)
            edge.setdefault("repair_provenance", []).append(provenance)
            accepted.append(provenance)
            continue

        if kind == "deduplicate_edge":
            edge = _find(connections, operation.get("connection_id"))
            if not edge:
                rejected.append({"index": index, "operation": kind, "reason": "connection_missing"})
                continue
            connections.remove(edge)
            accepted.append(_record(operation, edge, None))
            continue

        if kind == "add_explicit_bus_member":
            edge = operation.get("connection")
            if not isinstance(edge, dict):
                rejected.append({"index": index, "operation": kind, "reason": "connection_missing"})
                continue
            source = _token(edge.get("from"))
            target = _token(edge.get("to"))
            bus_id = _token(edge.get("bus_id") or edge.get("net_id"))
            if source not in component_by_id or target not in component_by_id or not bus_id or bus_id not in existing_bus_ids:
                rejected.append({"index": index, "operation": kind, "reason": "bus_or_endpoint_not_existing"})
                continue
            if not _token(edge.get("from_interface_id")) or not _token(edge.get("to_interface_id")):
                rejected.append({"index": index, "operation": kind, "reason": "explicit_interfaces_required"})
                continue
            if not _interface_belongs(component_by_id[source], edge["from_interface_id"]) or not _interface_belongs(component_by_id[target], edge["to_interface_id"]):
                rejected.append({"index": index, "operation": kind, "reason": "interface_not_on_endpoint"})
                continue
            allowed_keys = {
                "id", "from", "to", "from_component_id", "to_component_id",
                "from_interface_id", "to_interface_id", "from_pin", "to_pin",
                "net_id", "bus_id", "kind", "primary_kind", "wire_kind",
                "connection_class", "protocol", "direction", "label", "interface",
                "optional", "confidence", "assumptions", "compatibility_status",
            }
            safe_edge = {key: deepcopy(value) for key, value in edge.items() if key in allowed_keys}
            safe_edge.setdefault("id", f"repair_bus_edge_{len(connections) + 1}")
            provenance = _record(operation, None, safe_edge)
            safe_edge["repair_provenance"] = [provenance]
            safe_edge["compatibility_status"] = "unverified"
            connections.append(safe_edge)
            accepted.append(provenance)
            continue

        if kind == "add_mechanical_connection":
            source_id = _token(operation.get("from_component_id") or operation.get("from"))
            target_id = _token(operation.get("to_component_id") or operation.get("to"))
            source = component_by_id.get(source_id)
            target = component_by_id.get(target_id)
            if not source or not target or source_id == target_id:
                rejected.append({"index": index, "operation": kind, "reason": "existing_distinct_components_required"})
                continue
            if not _mechanical_actuator(source) or not _mechanical_load(target):
                rejected.append({"index": index, "operation": kind, "reason": "actuator_load_identity_not_proven"})
                continue
            if any(
                {source_id, target_id} == {_token(edge.get("from")), _token(edge.get("to"))}
                and str(edge.get("wire_kind") or edge.get("kind") or "").lower() == "mechanical"
                for edge in connections
                if isinstance(edge, dict)
            ):
                rejected.append({"index": index, "operation": kind, "reason": "mechanical_connection_already_exists"})
                continue
            from_interface_id = _token(operation.get("from_interface_id"))
            to_interface_id = _token(operation.get("to_interface_id"))
            if from_interface_id and not _interface_belongs(source, from_interface_id):
                rejected.append({"index": index, "operation": kind, "reason": "source_interface_not_on_component"})
                continue
            if to_interface_id and not _interface_belongs(target, to_interface_id):
                rejected.append({"index": index, "operation": kind, "reason": "target_interface_not_on_component"})
                continue
            from_interface_id = from_interface_id or _ensure_mechanical_interface(
                source,
                direction="output",
                suffix="mechanical_output",
                name="Mechanical output/shaft",
            )
            to_interface_id = to_interface_id or _ensure_mechanical_interface(
                target,
                direction="input",
                suffix="mechanical_coupling",
                name="Mechanical load coupling",
            )
            edge = {
                "id": _unique_id(
                    operation.get("connection_id") or f"repair_mechanical_{source_id}_to_{target_id}",
                    connections,
                ),
                "from": source_id,
                "to": target_id,
                "from_component_id": source_id,
                "to_component_id": target_id,
                "from_interface_id": from_interface_id,
                "to_interface_id": to_interface_id,
                "from_pin": "MECHANICAL_OUTPUT",
                "to_pin": "LOAD_COUPLING",
                "label": "MECHANICAL_COUPLING",
                "interface": "Mechanical attachment/coupling",
                "wire_kind": "mechanical",
                "kind": "mechanical",
                "primary_kind": "mechanical",
                "direction": "output",
                "compatibility_status": "unverified",
                "confidence": min(max(float(operation.get("confidence") or 0.72), 0.0), 1.0),
                "assumptions": [
                    "Mechanical fit, shaft geometry, fastener selection, rotation direction, and clearance remain verification obligations."
                ],
                "inferred": True,
                "show_inline_label": False,
            }
            provenance = _record(operation, None, edge)
            edge["repair_provenance"] = [provenance]
            connections.append(edge)
            accepted.append(provenance)
            continue

        if kind == "split_across_net_passive":
            replacement_edges = operation.get("connections")
            edge = _find(connections, operation.get("connection_id"))
            if not edge or not isinstance(replacement_edges, list) or len(replacement_edges) != 2:
                rejected.append({"index": index, "operation": kind, "reason": "two_replacement_edges_required"})
                continue
            safe = True
            for replacement in replacement_edges:
                if not isinstance(replacement, dict) or _token(replacement.get("from")) not in component_by_id or _token(replacement.get("to")) not in component_by_id:
                    safe = False
            explicit_nets = {_token(item) for item in edge.get("across_nets") or [] if _token(item)}
            replacement_nets = {_token(item.get("net_id")) for item in replacement_edges if _token(item.get("net_id"))}
            if not safe or len(explicit_nets) != 2 or replacement_nets != explicit_nets:
                rejected.append({"index": index, "operation": kind, "reason": "explicit_across_nets_do_not_match"})
                continue
            connections.remove(edge)
            provenance = _record(operation, edge, replacement_edges)
            for replacement in replacement_edges:
                replacement = deepcopy(replacement)
                replacement.setdefault("compatibility_status", "unverified")
                replacement["repair_provenance"] = [provenance]
                connections.append(replacement)
            accepted.append(provenance)
            continue

        if kind == "repair_category_alias":
            component = component_by_id.get(_token(operation.get("component_id")))
            alias = _token(operation.get("value") or operation.get("repaired_value")).lower()
            if not component or alias not in _CATEGORY_ALIASES:
                rejected.append({"index": index, "operation": kind, "reason": "category_alias_not_allowed"})
                continue
            original = component.get("category") or component.get("type")
            component["category"] = _CATEGORY_ALIASES[alias]
            component["type"] = _CATEGORY_ALIASES[alias]
            provenance = _record(operation, original, _CATEGORY_ALIASES[alias])
            component.setdefault("repair_provenance", []).append(provenance)
            accepted.append(provenance)
            continue

        if kind == "mark_non_live":
            component = component_by_id.get(_token(operation.get("component_id")))
            if not component:
                rejected.append({"index": index, "operation": kind, "reason": "component_missing"})
                continue
            original = {"render_in_graph": component.get("render_in_graph"), "active": component.get("active")}
            component["render_in_graph"] = False
            component["active"] = False
            component["support_status"] = "non_live"
            provenance = _record(operation, original, {"render_in_graph": False, "active": False})
            component.setdefault("repair_provenance", []).append(provenance)
            accepted.append(provenance)

    architecture["connections"] = connections
    architecture.setdefault("repair_log", []).extend(accepted)
    architecture["rejected_repair_operations"] = rejected
    return updated

