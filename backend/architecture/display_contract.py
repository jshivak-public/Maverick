"""Build the frontend display graph from normalized architecture data."""

from .graph_cleanup import (
    bypass_temporary_support_nodes,
    component_display_kind,
    edge_operating_kind,
    is_live_display_component,
    promote_required_mechanical_load_materials,
    repair_obvious_self_loops,
    recover_obvious_display_edges,
    validate_display_graph,
)

def _string(value):
    return str(value or "").strip()


def _display_node(component):
    display_kind = component_display_kind(component)
    interfaces = component.get("interfaces") or []
    if display_kind == "mechanical_structure" and not interfaces:
        interfaces = ["mechanical_mount"]
    return {
        "id": _string(component.get("id")),
        "label": _string(component.get("label") or component.get("name") or component.get("id")),
        "type": _string(component.get("type") or component.get("category") or "Other"),
        "layer": _string(component.get("layer") or "other"),
        "role": _string(component.get("role")),
        "electrical_role": _string(component.get("electrical_role") or component.get("role")),
        "normalized_category": _string(component.get("normalized_category") or component.get("category") or component.get("type")),
        "description": _string(component.get("description")),
        "layout_role": _string(component.get("layout_role")),
        "anchor_priority": component.get("anchor_priority"),
        "power_stage_order": component.get("power_stage_order"),
        "part_id": _string(component.get("part_id")),
        "quantity": component.get("quantity") or component.get("graph_quantity") or 1,
        "interfaces": interfaces,
        "typed_interfaces": component.get("typed_interfaces") or [],
        "pins": component.get("pins") or [],
        "capabilities": component.get("capabilities") or [],
        "power_requirements": component.get("power_requirements") or {},
        "voltage_domains": component.get("voltage_domains") or [],
        "verification_status": _string(component.get("verification_status") or "unverified"),
        "uncertainty": component.get("uncertainty") or [],
        "constraints": component.get("constraints") or [],
        "display_kind": display_kind,
        "selected_status": _string(component.get("selected_status")),
        "optional": bool(component.get("optional") or component.get("required") is False),
        "active": component.get("active"),
        "support_status": _string(component.get("support_status")),
        "required": component.get("required", True),
        "render_in_graph": component.get("render_in_graph"),
    }


def _display_edge(edge, index):
    operating_kind = edge_operating_kind(edge)
    label = _string(edge.get("short_label") or edge.get("net_name") or edge.get("wire_label") or edge.get("label") or edge.get("interface"))
    return {
        "id": _string(edge.get("id") or f"display_edge_{index + 1}"),
        "from": _string(edge.get("from")),
        "to": _string(edge.get("to")),
        "kind": operating_kind,
        "label": label,
        "net_name": _string(edge.get("net_name") or edge.get("wire_label") or label),
        "from_pin": _string(edge.get("from_pin")),
        "to_pin": _string(edge.get("to_pin")),
        "from_interface_id": _string(edge.get("from_interface_id")),
        "to_interface_id": _string(edge.get("to_interface_id")),
        "protocol": _string(edge.get("protocol")),
        "direction": _string(edge.get("direction")),
        "connection_class": _string(edge.get("connection_class") or edge.get("wire_class") or edge.get("wire_role")),
        "net_id": _string(edge.get("net_id")),
        "bus_id": _string(edge.get("bus_id")),
        "wire": _string(edge.get("wire")),
        "description": _string(edge.get("description")),
        "compatibility_status": _string(edge.get("compatibility_status") or "unverified"),
        "reason": _string(edge.get("reason")),
        "optional": bool(edge.get("optional")),
        "confidence": edge.get("confidence"),
        "assumptions": edge.get("assumptions") or [],
        "repair_provenance": edge.get("repair_provenance") or [],
        "display_group": edge.get("display_group") or edge.get("parallelGroup") or operating_kind,
        "display_order": edge.get("display_order") or edge.get("parallelIndex") or index,
        "wire_kind": "power" if operating_kind == "power" else "mechanical" if operating_kind == "mechanical" else "data",
        "edge_style": edge.get("edge_style") or edge.get("edgeStyle") or "",
        "edge_color_token": edge.get("edge_color_token") or edge.get("connection_class") or edge.get("protocol") or operating_kind,
        "visual_role": edge.get("visual_role") or edge.get("connection_class") or operating_kind,
        "show_inline_label": False,
        "inferred": bool(edge.get("inferred")),
        "allow_self_loop": bool(edge.get("allow_self_loop")),
        "repaired_self_loop": bool(edge.get("repaired_self_loop")),
    }


def build_display_graph(architecture):
    display_architecture = recover_obvious_display_edges(
        repair_obvious_self_loops(
            bypass_temporary_support_nodes(
                promote_required_mechanical_load_materials(architecture or {})
            )
        )
    )

    nodes = []
    for component in display_architecture.get("components") or []:
        if not is_live_display_component(component):
            continue
        node = _display_node(component)
        if node["id"]:
            nodes.append(node)

    node_ids = {node["id"] for node in nodes}
    all_component_ids = {
        component.get("id")
        for component in display_architecture.get("components") or []
        if component.get("id")
    }
    source_edges = display_architecture.get("connections") or []
    edges = []
    skipped_edges = []
    missing_endpoints = []

    for index, edge in enumerate(source_edges):
        if not isinstance(edge, dict):
            skipped_edges.append({
                "id": f"malformed_display_edge_{index + 1}",
                "from": "",
                "to": "",
                "reason": "Malformed edge entry.",
            })
            continue

        display_edge = _display_edge(edge, index)
        if display_edge["from"] not in node_ids or display_edge["to"] not in node_ids:
            skipped = {
                "id": display_edge["id"],
                "from": display_edge["from"],
                "to": display_edge["to"],
                "reason": "Endpoint is not present in the visible display graph.",
            }
            skipped_edges.append(skipped)
            if display_edge["from"] and display_edge["to"] and (
                display_edge["from"] not in all_component_ids or display_edge["to"] not in all_component_ids
            ):
                missing_endpoints.append(skipped)
            continue
        edges.append(display_edge)

    graph = {
        "nodes": nodes,
        "edges": edges,
        "skipped_edges": skipped_edges,
        "review_only_warnings": list(display_architecture.get("support_tool_warnings") or []),
    }
    diagnostics = validate_display_graph(graph)
    diagnostics["skipped_edges"] = skipped_edges
    diagnostics["missing_endpoints"] = list(diagnostics.get("missing_endpoints") or []) + missing_endpoints
    diagnostics["structural_blockers"] = list(dict.fromkeys(
        list(diagnostics.get("structural_blockers") or [])
        + [
            f"Missing edge endpoint after cleanup: {edge.get('id') or 'edge'}."
            for edge in missing_endpoints
        ]
    ))
    diagnostics["review_only_warnings"] = list(dict.fromkeys(
        list(diagnostics.get("review_only_warnings") or []) + list(display_architecture.get("support_tool_warnings") or [])
    ))

    return {
        "nodes": nodes,
        "edges": edges,
        "nets": display_architecture.get("nets") or [],
        "diagnostics": diagnostics,
        "skipped_edges": skipped_edges,
    }
