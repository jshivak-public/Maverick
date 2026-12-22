"""Deterministic graph cleanup helpers for live architecture display graphs."""

from copy import deepcopy
import re

from .kinds import is_permanent_protection_text, is_temporary_support_text
from .normalize import is_external_item, is_optional_item, is_support_material
from .semantic_contracts import hard_energy_source_exclusion


DISPLAY_LIVE_KINDS = {
    "power_source",
    "external_power_source",
    "power_distribution",
    "regulator",
    "controller",
    "computer",
    "sensor",
    "communication",
    "connector",
    "external_interface",
    "driver",
    "actuator",
    "mechanical_load",
    "mechanical_structure",
    "display",
    "other",
}

EXCLUDED_DISPLAY_KINDS = {"tool", "support", "passive", "external_tool"}
POWERED_KINDS = {"controller", "computer", "sensor", "communication", "driver", "display", "actuator", "regulator"}
LOAD_KINDS = {"actuator", "mechanical_load", "display"}
PROTOCOL_TERMS = (
    "uart", "i2c", "spi", "can", "gpio", "pwm", "sbus", "serial", "video",
    "smartaudio", "signal", "data", "control", "rx", "tx", "sda", "scl",
)
MOUNT_TERMS = ("mount", "mounted", "mounts", "hold", "holds", "secure", "secured", "attach", "attached", "frame", "chassis", "structure")
MECHANICAL_LOAD_TERMS = ("propeller", "prop ", "props", "wheel", "gear", "pulley", "rotor", "fan blade", "rotor blade", "turbine blade")
DRIVE_TERMS = ("output", "phase", "motor", "drive", "drives", "speaker output", "led output", "load output", "heater output", "pump output", "fan output")

MECHANICAL_STRUCTURE_TERMS = (
    "enclosure", "frame", "cabinet", "chassis", "housing", "baffle",
    "speaker box", "case", "mounting plate",
)

SUPPORT_COMPONENT_TERMS = (
    "speaker wire", "speaker cable", "hookup wire", "loose wire", "grill cloth",
    "grille cloth", "screw", "standoff", "heat shrink", "heatshrink", "cable tie",
    "zip tie", "glue", "sealant", "multimeter", "soldering iron",
)

POWER_SWITCH_TERMS = (
    "power switch", "rocker switch", "spst switch", "inline switch",
    "slide switch", "spdt switch", "toggle switch", "on/off switch",
    "on off switch", "power on/off", "power on off", "switch interrupts",
    "switched 12v", "switched 5v", "switched +", "battery positive lead",
)

def _text(*values):
    return " ".join(str(value or "") for value in values).lower()


def component_text(component):
    return _text(
        component.get("id"),
        component.get("label"),
        component.get("name"),
        component.get("type"),
        component.get("category"),
        component.get("layer"),
        component.get("role"),
        component.get("description"),
        component.get("voltage"),
        " ".join(str(item) for item in component.get("interfaces") or []),
        " ".join(str(item) for item in component.get("pins") or []),
    )


def edge_text(edge):
    return _text(
        edge.get("id"),
        edge.get("from"),
        edge.get("to"),
        edge.get("wire_kind"),
        edge.get("kind"),
        edge.get("primary_kind"),
        edge.get("label"),
        edge.get("interface"),
        edge.get("wire"),
        edge.get("description"),
        edge.get("from_pin"),
        edge.get("to_pin"),
    )


def architecture_text(architecture):
    pieces = [
        architecture.get("title"),
        architecture.get("summary"),
        " ".join(str(item) for item in architecture.get("assumptions") or []),
        " ".join(str(item) for item in architecture.get("safety_notes") or []),
    ]
    for material in architecture.get("materials") or []:
        pieces.append(_text(material.get("id"), material.get("name"), material.get("category"), material.get("exact_part"), material.get("why"), material.get("notes")))
    for component in architecture.get("components") or []:
        pieces.append(component_text(component))
    for edge in architecture.get("connections") or []:
        pieces.append(edge_text(edge))
    for step in architecture.get("workflow_steps") or []:
        if isinstance(step, dict):
            pieces.append(_text(step.get("title"), step.get("goal"), step.get("description"), step.get("test"), " ".join(step.get("connections_to_make") or []), " ".join(step.get("component_ids") or []), " ".join(step.get("material_ids") or [])))
        else:
            pieces.append(str(step))
    for requirement in architecture.get("typed_requirements") or architecture.get("requirements") or []:
        if isinstance(requirement, dict):
            pieces.append(_text(
                requirement.get("id"),
                requirement.get("subject"),
                requirement.get("operator"),
                requirement.get("value"),
                requirement.get("unit"),
                requirement.get("statement"),
                requirement.get("text"),
                requirement.get("acceptance_criteria"),
                requirement.get("verification_method"),
                requirement.get("notes"),
            ))
        else:
            pieces.append(str(requirement))
    for node in (architecture.get("system_map") or {}).get("nodes") or []:
        if isinstance(node, dict):
            pieces.append(_text(
                node.get("id"), node.get("label"), node.get("title"),
                node.get("description"), node.get("domain"), node.get("status"),
            ))
    planning_contract = architecture.get("planning_contract") or {}
    if isinstance(planning_contract, dict):
        pieces.append(_text(
            planning_contract.get("summary"),
            planning_contract.get("product_class"),
            planning_contract.get("physical_systems"),
            planning_contract.get("mechanical_systems"),
            planning_contract.get("constraints"),
        ))
    return _text(*pieces)


def has_any(text, terms):
    lowered = str(text or "").lower()
    return any(term in lowered for term in terms)


_ROLLING_CONTACT_REQUIREMENT_RE = re.compile(
    r"\b(?:differential[ -]?drive|skid[ -]?steer|rolling contact|ground contact|"
    r"wheel contact(?: patch(?:es)?)?|wheel station(?:s)?|drive wheel(?:s)?|"
    r"traction wheel(?:s)?|road wheel(?:s)?|wheelbase|support polygon)\b",
    re.I,
)


def _mechanical_station_from_text(value):
    text = str(value or "").lower().replace("-", "_").replace(" ", "_")
    aliases = (
        ("front_left", ("front_left", "left_front", "forward_left", "left_forward")),
        ("front_right", ("front_right", "right_front", "forward_right", "right_forward")),
        ("rear_left", ("rear_left", "left_rear", "aft_left", "left_aft")),
        ("rear_right", ("rear_right", "right_rear", "aft_right", "right_aft")),
        ("left", ("left", "port")),
        ("right", ("right", "starboard")),
        ("front", ("front", "forward")),
        ("rear", ("rear", "aft")),
    )
    for station, values in aliases:
        if any(re.search(rf"(?:^|_){re.escape(candidate)}(?:_|$)", text) for candidate in values):
            return station
    return ""


def _rolling_contact_dimensions_from_text(value, *, passive=False):
    text = str(value or "")
    patterns = (
        r"(?P<diameter>\d+(?:\.\d+)?)\s*mm[^\n]{0,45}\b(?:wheel|tire|tyre|roller|caster)\b",
        r"\b(?:wheel|tire|tyre|roller|caster)\b[^\n]{0,45}?(?P<diameter>\d+(?:\.\d+)?)\s*mm",
    )
    diameter = None
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.I)
        if match:
            candidate = float(match.group("diameter"))
            if 20.0 <= candidate <= 1000.0:
                diameter = candidate
                break
    if diameter is None:
        diameter = 60.0 if passive else 120.0
    width = max(18.0, min(80.0, diameter * (0.26 if passive else 0.22)))
    return {"x": round(diameter, 3), "y": round(width, 3), "z": round(diameter, 3)}


def _is_motor_actuator(component):
    identity_text = _text(
        component.get("id"),
        component.get("label"),
        component.get("name"),
        component.get("type"),
        component.get("category"),
        component.get("layer"),
        component.get("role"),
    )
    if has_any(identity_text, (
        "motor driver", "motor controller", "h-bridge", "h bridge", "esc",
        "electronic speed controller", "power stage", "motor mount",
        "motor bracket",
    )):
        return False
    has_motor_identity = bool(re.search(
        r"\b(?:traction motor|drive motor|gearmotor|gear motor|wheel motor|"
        r"axle motor|servo motor|stepper motor|dc motor|ac motor|motor)\b",
        identity_text,
    ))
    return has_motor_identity and component_display_kind(component) == "actuator"


def _is_non_traction_motor_role(component):
    identity_text = _text(
        component.get("id"), component.get("label"), component.get("name"),
        component.get("role"), component.get("description"),
    )
    return has_any(identity_text, (
        "fan", "blower", "pump", "compressor", "spindle", "conveyor",
        "gimbal", "camera pan", "camera tilt", "gripper", "robot arm",
        "lift actuator", "elevator actuator", "door actuator", "steering actuator",
        "winch", "auger", "mixer",
    )) and not has_any(identity_text, (
        "traction", "locomotion", "propulsion", "drivetrain", "drive wheel",
        "wheel motor", "axle motor",
    ))


def _is_traction_actuator(component):
    if not _is_motor_actuator(component) or _is_non_traction_motor_role(component):
        return False
    identity_text = _text(
        component.get("id"), component.get("label"), component.get("name"),
        component.get("role"), component.get("description"),
    )
    strong_role = has_any(identity_text, (
        "traction", "locomotion", "propulsion", "drivetrain", "drive motor",
        "wheel motor", "axle motor", "road wheel", "drive wheel",
    ))
    stationed_motor = bool(_mechanical_station_from_text(identity_text))
    return strong_role or stationed_motor


def _is_rolling_contact_component(component):
    text = component_text(component)
    return component_display_kind(component) == "mechanical_load" and bool(re.search(
        r"\b(?:wheel|tire|tyre|roller|caster|track|skid|rolling contact)\b",
        text,
    ))


def _mechanical_edge_exists(connections, first_id, second_id):
    for edge in connections:
        if not isinstance(edge, dict):
            continue
        endpoints = {str(edge.get("from") or ""), str(edge.get("to") or "")}
        if {str(first_id), str(second_id)} != endpoints:
            continue
        if edge_operating_kind(edge) == "mechanical" or has_any(edge_text(edge), ("shaft", "mount", "mechanical", "coupling")):
            return True
    return False


def _unique_graph_id(base, existing_ids):
    candidate = re.sub(r"[^a-z0-9_]+", "_", str(base or "item").lower()).strip("_") or "item"
    output = candidate
    suffix = 2
    while output in existing_ids:
        output = f"{candidate}_{suffix}"
        suffix += 1
    existing_ids.add(output)
    return output


def _append_requirement_derived_mechanical_contact(
    *,
    architecture,
    components,
    materials,
    connections,
    obligations,
    existing_component_ids,
    existing_material_ids,
    existing_connection_ids,
    station,
    host_component,
    architecture_context,
    passive=False,
):
    host_id = str((host_component or {}).get("id") or "")
    host_label = str((host_component or {}).get("label") or host_id or "primary structure")
    station_token = station or "unresolved"
    base = f"derived_{'support' if passive else 'drive'}_contact_{station_token}"
    component_id = _unique_graph_id(base, existing_component_ids)
    material_id = _unique_graph_id(f"mat_{component_id}", existing_material_ids)
    dimensions = _rolling_contact_dimensions_from_text(architecture_context, passive=passive)
    contact_name = (
        f"Provisional auxiliary caster/contact — {station_token.replace('_', ' ')}"
        if passive
        else f"Provisional drive wheel/contact — {station_token.replace('_', ' ')}"
    )
    relationship = "supported" if passive else "shaft"
    component = {
        "id": component_id,
        "label": contact_name,
        "type": "Mechanical Load",
        "layer": "mechanical",
        "role": "passive floor support contact" if passive else "rolling ground-contact load driven by the traction actuator",
        "description": (
            "Requirement-derived provisional support contact. Select the actual caster, skid, roller, or equivalent support element before release."
            if passive
            else "Requirement-derived provisional rolling contact member. Select the actual wheel/tire/hub and verify the shaft interface before release."
        ),
        "part_id": material_id,
        "quantity": 1,
        "interfaces": ["ground_contact", "mechanical_mount" if passive else "mechanical_shaft"],
        "typed_interfaces": [
            {"id": "ground_contact", "kind": "mechanical", "direction": "bidirectional", "role": "support_contact"},
            {"id": "mechanical_mount" if passive else "mechanical_shaft", "kind": "mechanical", "direction": "bidirectional", "role": relationship},
        ],
        "pins": [],
        "mechanical_only": True,
        "active": False,
        "required": True,
        "render_in_graph": True,
        "render_in_prototype": True,
        "verification_status": "requires_confirmation",
        "selected_status": "provisional_requirement_derived",
        "derived_interface": True,
        "requires_part_selection": True,
        "excluded_from_committed_bom": True,
        "mechanical_station": station_token,
        "station": station_token,
        "mechanical_host_component_id": host_id,
        "mechanical_relationship": relationship,
        "contact_geometry": "rolling",
        "support_datum": "z=0",
        "shaft_axis_hint": "y" if not passive else "unresolved",
        "dimensions": dimensions,
        "uncertainty": [
            "Exact contact product, diameter, width, load rating, bearing/hub interface, retention, and material are unselected.",
        ],
        "constraints": [
            "The contact face must lie on the primary support datum and remain exposed outside the primary structure.",
            "The selected contact member must close the payload-to-floor structural load path.",
        ],
    }
    components.append(component)
    materials.append({
        "id": material_id,
        "name": contact_name,
        "category": "Mechanical Load",
        "exact_part": "Unselected requirement-derived rolling contact interface",
        "quantity": 1,
        "render_in_graph": True,
        "verification_status": "requires_confirmation",
        "selected_status": "provisional_requirement_derived",
        "why": "Closes an explicit ground-contact/support obligation that was absent from the model-authored BOM.",
        "notes": "This is an interface envelope, not an approved purchased part. Replace it with a selected wheel, caster, roller, track, skid, or equivalent contact member.",
        "dimensions": dimensions,
    })
    if host_id:
        edge_id = _unique_graph_id(f"mechanical_{host_id}_to_{component_id}", existing_connection_ids)
        connections.append({
            "id": edge_id,
            "from": host_id,
            "to": component_id,
            "kind": "mechanical",
            "wire_kind": "mechanical",
            "primary_kind": "mechanical",
            "label": "support mount" if passive else "shaft-to-rolling-contact interface",
            "connection_class": "supported_contact" if passive else "mechanical_shaft_load",
            "from_interface_id": "mechanical_mount" if passive else "shaft_output",
            "to_interface_id": "mechanical_mount" if passive else "mechanical_shaft",
            "compatibility_status": "requires_confirmation",
            "inferred": True,
            "confidence": 0.72,
            "assumptions": [
                "The topology is required by explicit mobility/support requirements, but exact hardware and interface dimensions remain unselected.",
            ],
            "repair_provenance": ["canonical_mechanical_output_closure"],
        })
    obligations.append({
        "id": f"obligation_{component_id}",
        "kind": "auxiliary_support_contact" if passive else "rolling_contact_load",
        "required": True,
        "station": station_token,
        "component_id": component_id,
        "host_component_id": host_id,
        "relationship": relationship,
        "contact_axis": "z",
        "contact_side": "min",
        "contact_value_mm": 0.0,
        "shaft_axis": "y" if not passive else "",
        "provisional": True,
        "architecture_change_required_before_release": True,
        "reason": (
            f"The architecture requires a floor-support contact at {station_token.replace('_', ' ')}, but no selected physical contact member existed."
        ),
    })
    return component


def ensure_required_mechanical_output_components(architecture):
    """Close explicit actuator-to-environment mechanical obligations canonically.

    This is deliberately requirement-driven rather than product-template-driven.
    It only creates provisional interface components when the canonical text
    explicitly requires rolling ground contact and the model omitted the load.
    The generated items remain unselected and cannot be treated as released BOM
    parts, but downstream physical projections receive exact instance obligations
    instead of silently merging an actuator and its load into one cylinder.
    """
    cleaned = deepcopy(architecture or {})
    context = architecture_text(cleaned)
    if not _ROLLING_CONTACT_REQUIREMENT_RE.search(context):
        return cleaned

    components = list(cleaned.get("components") or [])
    materials = list(cleaned.get("materials") or [])
    connections = list(cleaned.get("connections") or [])
    obligations = list(cleaned.get("mechanical_obligations") or [])

    existing_component_ids = {str(item.get("id")) for item in components if isinstance(item, dict) and item.get("id")}
    existing_material_ids = {str(item.get("id")) for item in materials if isinstance(item, dict) and item.get("id")}
    existing_connection_ids = {str(item.get("id")) for item in connections if isinstance(item, dict) and item.get("id")}

    rolling_contacts = [item for item in components if isinstance(item, dict) and _is_rolling_contact_component(item)]
    motor_actuators = [item for item in components if isinstance(item, dict) and _is_motor_actuator(item)]
    traction_actuators = [item for item in motor_actuators if _is_traction_actuator(item)]

    # Differential/skid-drive requirements establish a paired traction topology,
    # but they do not turn every motor in the product into a wheel motor.  When
    # role labels are weak, infer only the unique two-motor set; otherwise keep
    # explicit station/traction identities and ignore fans, pumps, gimbals, etc.
    differential_required = bool(re.search(r"\b(?:differential[ -]?drive|skid[ -]?steer)\b", context))
    eligible_unclassified = [item for item in motor_actuators if not _is_non_traction_motor_role(item)]
    if differential_required and len(traction_actuators) < 2:
        if len(eligible_unclassified) == 2:
            traction_actuators = eligible_unclassified
        else:
            explicit_stationed = [
                item for item in eligible_unclassified
                if _mechanical_station_from_text(component_text(item))
            ]
            if len(explicit_stationed) >= 2:
                traction_actuators = explicit_stationed
    if not traction_actuators:
        return cleaned

    # Preserve explicit stations first. A two-actuator differential-drive system
    # with unnamed stations receives left/right identities because that topology
    # is stated by the requirement, derived from the explicit topology rather than a product template.
    actuator_stations = {}
    unresolved_actuators = []
    for actuator in traction_actuators:
        station = _mechanical_station_from_text(component_text(actuator))
        if station:
            actuator_stations[str(actuator.get("id"))] = station
        else:
            unresolved_actuators.append(actuator)
    if len(traction_actuators) == 2 and len(unresolved_actuators) == 2 and re.search(r"\bdifferential[ -]?drive\b", context):
        actuator_stations[str(unresolved_actuators[0].get("id"))] = "left"
        actuator_stations[str(unresolved_actuators[1].get("id"))] = "right"

    contact_by_host = {}
    for contact in rolling_contacts:
        host_id = str(contact.get("mechanical_host_component_id") or "")
        if host_id:
            contact_by_host.setdefault(host_id, []).append(contact)
        for actuator in traction_actuators:
            actuator_id = str(actuator.get("id") or "")
            if actuator_id and _mechanical_edge_exists(connections, actuator_id, str(contact.get("id") or "")):
                contact_by_host.setdefault(actuator_id, []).append(contact)

    for actuator in traction_actuators:
        actuator_id = str(actuator.get("id") or "")
        if not actuator_id or contact_by_host.get(actuator_id):
            continue
        station = actuator_stations.get(actuator_id) or _mechanical_station_from_text(component_text(actuator)) or f"drive_{len(contact_by_host) + 1}"
        created = _append_requirement_derived_mechanical_contact(
            architecture=cleaned,
            components=components,
            materials=materials,
            connections=connections,
            obligations=obligations,
            existing_component_ids=existing_component_ids,
            existing_material_ids=existing_material_ids,
            existing_connection_ids=existing_connection_ids,
            station=station,
            host_component=actuator,
            architecture_context=context,
            passive=False,
        )
        rolling_contacts.append(created)
        contact_by_host.setdefault(actuator_id, []).append(created)

    # A static support polygon is an explicit physical obligation, not a visual
    # preference. When a differential-drive architecture exposes only the two
    # driven contacts, add front/rear provisional support interfaces so the
    # physical prototype cannot masquerade as a stable product with no third
    # support point. Exact caster/skid hardware remains an architecture blocker.
    requires_support_polygon = bool(re.search(
        r"\b(?:support polygon|loaded stability|stability envelope|wheel contact patches|payload[- ]to[- ]floor load path|floor support)\b",
        context,
    ))
    if requires_support_polygon and len(rolling_contacts) < 3:
        structures = [
            item for item in components
            if isinstance(item, dict) and component_display_kind(item) == "mechanical_structure"
        ]
        primary_structure = next((
            item for item in structures
            if re.search(r"\b(?:chassis|frame|base|platform|primary structure)\b", component_text(item))
        ), structures[0] if structures else None)
        if primary_structure:
            existing_support_stations = {
                _mechanical_station_from_text(component_text(item))
                for item in rolling_contacts
            }
            for station in ("front", "rear"):
                if len(rolling_contacts) >= 4:
                    break
                if station in existing_support_stations:
                    continue
                created = _append_requirement_derived_mechanical_contact(
                    architecture=cleaned,
                    components=components,
                    materials=materials,
                    connections=connections,
                    obligations=obligations,
                    existing_component_ids=existing_component_ids,
                    existing_material_ids=existing_material_ids,
                    existing_connection_ids=existing_connection_ids,
                    station=station,
                    host_component=primary_structure,
                    architecture_context=context,
                    passive=True,
                )
                rolling_contacts.append(created)

    cleaned["components"] = components
    cleaned["materials"] = materials
    cleaned["connections"] = connections
    cleaned["mechanical_obligations"] = obligations
    return cleaned

def is_live_external_interface(component):
    """True for a connector/interface that remains part of the live data path."""
    if not isinstance(component, dict):
        return False

    identity_text = _text(
        component.get("type"),
        component.get("category"),
        component.get("role"),
        component.get("label"),
        component.get("name"),
        component.get("description"),
    )

    interface_text = _text(
        " ".join(
            str(value)
            for value in component.get("interfaces") or []
        ),
        " ".join(
            str(value)
            for value in component.get("pins") or []
        ),
    )

    combined = f"{identity_text} {interface_text}"

    connectorish = has_any(identity_text, (
        "connector",
        "external interface",
        "vehicle_interface",
        "vehicle interface",
        "bus connector",
        "external bus",
        "terminal",
        "port",
    ))

    return (
        has_any(identity_text, (
            "external_data_bus",
            "external data bus",
            "vehicle_interface",
            "vehicle interface",
            "bus connector",
            "external bus",
        ))
        or (
            connectorish
            and has_any(combined, (
                "can bus",
                "canh",
                "canl",
                "differential bus",
            ))
        )
    )

def text_is_rf_antenna(text):
    return (
        has_any(text, ("antenna", "aerial"))
        and has_any(text, (
            "rf",
            "radio",
            "5.8ghz",
            "5.8 ghz",
            "2.4ghz",
            "2.4 ghz",
            "vtx",
            "receiver",
            "transmitter",
            "sma",
            "rp-sma",
            "mmcx",
            "u.fl",
            "ufl",
            "coax",
            "lhcp",
            "rhcp",
        ))
    )

def edge_operating_kind(edge):
    """Return power, data, or mechanical using explicit type before text."""

    wire_kind = str(
        edge.get("wire_kind")
        or edge.get("wireKind")
        or ""
    ).strip().lower()

    primary_kind = str(
        edge.get("kind")
        or edge.get("primary_kind")
        or ""
    ).strip().lower()

    if wire_kind == "power":
        return "power"

    if wire_kind in {"data", "signal", "control"}:
        return "data"

    if wire_kind == "mechanical":
        return "mechanical"

    if primary_kind == "resource":
        return "power"

    if primary_kind in {
        "signal",
        "control",
        "data",
        "software_api",
        "human_interaction",
    }:
        return "data"

    if primary_kind in {
        "mechanical",
        "spatial",
        "material",
    }:
        return "mechanical"

    text = edge_text(edge)

    if has_any(text, (
        "power",
        "battery",
        "vbat",
        "vin",
        "vout",
        "vcc",
        "gnd",
        "ground",
        "rail",
        "phase",
        "load output",
        "bec",
        "ubec",
    )):
        return "power"

    if has_any(text, PROTOCOL_TERMS + ("audio", "logic")):
        return "data"

    if has_any(text, (
        "mechanical",
        "mount",
        "structural",
        "shaft",
        "spin",
        "rotate",
        "attached",
    )):
        return "mechanical"

    return "data"


def component_display_kind(component):
    """Return the semantic kind used for the live architecture canvas.

    Classification order matters:
    1. External-item semantics
    2. Strong object-specific overrides
    3. Permanent inline power hardware
    4. Explicit component type
    5. Broad text-based fallbacks
    """

    text = component_text(component)

    # Use identity fields for object classification. Descriptions often mention
    # related objects, such as a motor description mentioning propellers or a
    # connector description mentioning an enclosure.
    identity_text = _text(
        component.get("id"),
        component.get("label"),
        component.get("name"),
        component.get("type"),
        component.get("category"),
    )

    explicit = str(
        component.get("type")
        or component.get("category")
        or ""
    ).strip().lower()

    # User-owned/external equipment must remain external and must not be
    # interpreted as an internal power source or communication module.
    if is_external_item(component):
        if has_any(text, (
            "outlet",
            "mains",
            "power source",
            "power supply",
            "bench supply",
            "lab supply",
            "wall supply",
            "wall adapter",
            "ac adapter",
            "dc adapter",
        )):
            return "external_power_source"

        return "external_interface"
    
    # Live CAN/field-bus connectors remain in the operating graph. This must
    # run before temporary-support detection because labels such as
    # "screw terminal" contain the generic support word "screw".
    if is_live_external_interface(component):
        return "external_interface"

    # RF antennas are communication components even when the model labels them
    # as Support, Other, Passive, or Power Source.
    if text_is_rf_antenna(text):
        return "communication"

    # An onboard charger/power-path module is part of the operating power
    # architecture even though its name contains "charger".  Distinguish it
    # from an external balance charger or other temporary build tool by using
    # explicit electrical type plus battery/load terminal evidence.
    charger_interface_text = _text(
        " ".join(str(value) for value in component.get("interfaces") or []),
        " ".join(str(value) for value in component.get("pins") or []),
        component.get("role"),
        component.get("description"),
    )
    live_power_path_charger = (
        explicit in {"regulator", "power distribution", "power source"}
        and has_any(identity_text, ("charger", "charge controller", "powerpath", "power path"))
        and has_any(charger_interface_text, (
            "bat+", "bat-", "battery terminal", "load+", "load-",
            "sys", "system load", "powerpath", "power path",
        ))
    )
    if live_power_path_charger:
        return "regulator" if explicit == "regulator" else "power_distribution"

    # First-power-up limiters, external chargers, bench tools, loose hardware, and other
    # temporary support items are not live operating blocks. This check must
    # run before permanent-protection detection because phrases such as
    # "smoke stopper current limiter" contain the generic words "current
    # limiter" and would otherwise be misclassified as power distribution.
    if is_temporary_support_text(text):
        return "support"

    # A motor driver/ESC remains a Driver even when its description mentions
    # an optional or uncertain onboard BEC.  Otherwise a phrase such as
    # "5V_BEC?" incorrectly reclassifies the entire ESC as a regulator.
    if has_any(identity_text, (
        "electronic speed controller",
        " esc",
        "esc_",
        "_esc",
        "motor driver",
        "h-bridge",
        "h bridge",
        "power stage",
    )):
        return "driver"

    # Permanent protection and switching components are part of the live power
    # path. This must run before generic Support classification.
    if is_permanent_protection_text(text) or (
        has_any(text, POWER_SWITCH_TERMS)
        and has_any(text, (
            "power",
            "12v",
            "5v",
            "24v",
            "48v",
            "vin",
            "vbat",
            "dc",
            "adapter",
            "supply",
            "battery",
            "load",
            "fused",
        ))
    ):
        if has_any(text, (
            "regulator",
            "ubec",
            "bec",
            "buck",
            "boost",
            "converter",
            "dc-dc",
            "dc dc",
        )):
            return "regulator"

        return "power_distribution"

    # Concrete object identity should beat an incorrect model-supplied type.
    # Use identity_text rather than the full description so a motor mentioning
    # propellers does not itself become a mechanical load.
    if has_any(identity_text, ("motor mount", "motor bracket")):
        return "support"

    # A motor is an actuator, not its external mechanical load.  This guard is
    # intentionally ahead of the broad mechanical-load terms because words
    # such as "gear" and "wheel" legitimately occur in "gearmotor" and
    # "wheel motor".  Driver/controller identities were already handled above.
    if (
        bool(re.search(
            r"\b(?:traction motor|drive motor|gearmotor|gear motor|wheel motor|"
            r"axle motor|servo motor|stepper motor|dc motor|ac motor|motor)\b",
            identity_text,
        ))
        and not has_any(identity_text, (
            "motor driver", "motor controller", "h-bridge", "h bridge", "esc",
            "electronic speed controller", "power stage",
        ))
    ):
        return "actuator"

    if has_any(identity_text, MECHANICAL_LOAD_TERMS):
        return "mechanical_load"

    if has_any(identity_text, MECHANICAL_STRUCTURE_TERMS):
        return "mechanical_structure"

    if (
        has_any(identity_text, SUPPORT_COMPONENT_TERMS)
        or is_support_material(component)
    ):
        return "support"

    explicit_map = {
        "power source": "power_source",
        "external power source": "external_power_source",
        "power distribution": "power_distribution",
        "regulator": "regulator",
        "controller": "controller",
        "computer": "computer",
        "sensor": "sensor",
        "communication": "communication",
        "connector": "connector",
        "external interface": "external_interface",
        "driver": "driver",
        "actuator": "actuator",
        "mechanical load": "mechanical_load",
        "mechanical structure": "mechanical_structure",
        "display": "display",
        "tool": "tool",
        "external tool": "external_tool",
        "support": "support",
        "passive": "passive",
        "other": "other",
    }

    # Once strong semantic exceptions have been handled, trust a recognized
    # explicit type over incidental words in descriptions and interfaces.
    if explicit in explicit_map:
        return explicit_map[explicit]

    # Broad fallbacks for components labeled Other or missing a type.
    if has_any(text, (
        "regulator",
        "ubec",
        "bec",
        "buck",
        "boost",
        "converter",
        "dc-dc",
        "dc dc",
        "ldo",
    )):
        return "regulator"

    if has_any(text, (
        "amplifier",
        "motor driver",
        "load driver",
        "driver module",
        "esc",
        "electronic speed controller",
        "power stage",
        "h-bridge",
        "h bridge",
    )):
        return "driver"

    if has_any(text, (
        "microcontroller",
        "mcu",
        "controller",
        "control board",
        "arduino",
        "esp32",
        "stm32",
        "rp2040",
        "flight controller",
        "autopilot",
    )):
        return "controller"

    if has_any(text, (
        "raspberry pi",
        "jetson",
        "single board computer",
        "companion computer",
        "computer",
        "sbc",
    )):
        return "computer"

    if has_any(text, (
        "sensor",
        "transducer",
        "detector",
        "camera",
        "imu",
        "gps",
        "encoder",
        "microphone",
    )):
        return "sensor"

    if has_any(text, (
        "radio receiver",
        "receiver module",
        "transmitter module",
        "bluetooth",
        "wifi",
        "wi-fi",
        "lora",
        "zigbee",
        "telemetry",
        "can transceiver",
        "communication module",
        "vtx",
    )):
        return "communication"

    if has_any(text, (
        "connector",
        "adapter",
        "socket",
        "plug",
        "jack",
        "terminal block",
        "binding post",
        "port",
    )):
        return "connector"

    if has_any(text, (
        "display",
        "screen",
        "oled",
        "lcd",
        "led matrix",
        "touchscreen",
    )):
        return "display"

    if has_any(identity_text, (
        "battery",
        "lipo",
        "li-ion",
        "lithium ion",
        "power supply",
        "solar panel",
    )):
        return "power_source"

    if has_any(identity_text, (
        "motor",
        "servo",
        "pump",
        "heater",
        "solenoid",
        "speaker",
        "buzzer",
        "led strip",
        "fan",
        "valve",
        "actuator",
    )):
        return "actuator"

    return "other"


def should_exclude_from_display(component):
    if component.get("graph_central") is True:
        return False

    if is_live_external_interface(component):
        return False
    if component_display_kind(component) in EXCLUDED_DISPLAY_KINDS:
        return True
    if component.get("render_in_graph") is False:
        return True
    if is_optional_item(component) and component.get("render_in_graph") is not True:
        return True
    return False


def is_live_display_component(component):
    return bool(component.get("id")) and not should_exclude_from_display(component)


def should_bypass_temporary_support(component_text_value, incoming_edge, outgoing_edge):
    """True when a temporary support node can be collapsed into a direct live edge."""
    if not is_temporary_support_text(component_text_value):
        return False
    if is_permanent_protection_text(component_text_value):
        return False
    return edge_operating_kind(incoming_edge) == edge_operating_kind(outgoing_edge)


def temporary_support_review_message(label):
    name = str(label or "temporary support item").strip() or "temporary support item"
    return f"Use {name} only during bring-up/testing; omitted from live operating graph."


def _edge_polarity(edge):
    """Return positive/return when a power edge explicitly identifies polarity."""
    text = " ".join(str(edge.get(key) or "") for key in (
        "label", "interface", "from_pin", "to_pin", "description", "wire"
    )).lower()
    return_terms = (
        "ground", "gnd", "return", "negative", "battery -", "bat-",
        "xt60 -", "black", "0v",
    )
    positive_terms = (
        "positive", "vbat", "battery +", "bat+", "xt60 +", "red",
        "vcc", "vin", "5v", "12v", "24v",
    )
    has_return = any(term in text for term in return_terms)
    has_positive = any(term in text for term in positive_terms)
    if has_return and not has_positive:
        return "return"
    if has_positive and not has_return:
        return "positive"
    return "unknown"


def _edge_exists(edges, source_id, target_id, kind=None, polarity=None):
    for edge in edges:
        if {edge.get("from"), edge.get("to")} != {source_id, target_id}:
            continue
        if kind is not None and edge_operating_kind(edge) != kind:
            continue
        if polarity and polarity != "unknown" and _edge_polarity(edge) != polarity:
            continue
        return True
    return False


def _make_inferred_edge(source_id, target_id, kind, reason, index):
    return {
        "id": f"inferred_{kind}_{source_id}_to_{target_id}_{index}",
        "from": source_id,
        "to": target_id,
        "kind": "resource" if kind == "power" else "mechanical" if kind == "mechanical" else "data",
        "wire_kind": "power" if kind == "power" else "mechanical" if kind == "mechanical" else "data",
        "label": "Inferred " + kind,
        "interface": kind,
        "from_pin": "",
        "to_pin": "",
        "wire": "",
        "description": "Inferred display edge from architecture/workflow evidence.",
        "compatibility_status": "unverified",
        "reason": reason,
        "inferred": True,
        "show_inline_label": False,
    }


def bypass_temporary_support_nodes(architecture):
    """Return a copy with temporary support/tool nodes bypassed in the live graph."""
    cleaned = deepcopy(architecture or {})
    components = cleaned.get("components") or []
    edges = list(cleaned.get("connections") or [])
    by_id = {component.get("id"): component for component in components if component.get("id")}
    live_ids = {component.get("id") for component in components if is_live_display_component(component)}
    removable_ids = {
        cid
        for cid, component in by_id.items()
        if should_exclude_from_display(component)
        and not is_live_external_interface(component)
        and is_temporary_support_text(component_text(component))
        and not is_permanent_protection_text(component_text(component))
    }

    bypasses = []
    warnings = list(cleaned.get("support_tool_warnings") or [])
    for removed_id in removable_ids:
        component = by_id.get(removed_id) or {}
        incoming = [edge for edge in edges if edge.get("to") == removed_id and edge.get("from") in live_ids]
        outgoing = [edge for edge in edges if edge.get("from") == removed_id and edge.get("to") in live_ids]
        warnings.append(temporary_support_review_message(component.get("label") or component.get("name") or removed_id))
        for in_edge in incoming:
            for out_edge in outgoing:
                source_id = in_edge.get("from")
                target_id = out_edge.get("to")
                if not source_id or not target_id or source_id == target_id:
                    continue
                if not should_bypass_temporary_support(component_text(component), in_edge, out_edge):
                    continue

                incoming_polarity = _edge_polarity(in_edge)
                outgoing_polarity = _edge_polarity(out_edge)
                if (
                    incoming_polarity != "unknown"
                    and outgoing_polarity != "unknown"
                    and incoming_polarity != outgoing_polarity
                ):
                    continue
                bypass_polarity = (
                    outgoing_polarity
                    if outgoing_polarity != "unknown"
                    else incoming_polarity
                )
                operating_kind = edge_operating_kind(in_edge)
                if _edge_exists(
                    edges + bypasses,
                    source_id,
                    target_id,
                    operating_kind,
                    polarity=bypass_polarity,
                ):
                    continue

                bypass = {
                    **_make_inferred_edge(
                        source_id,
                        target_id,
                        operating_kind,
                        "Temporary support/tool bypassed for the live operating display graph.",
                        len(bypasses) + 1,
                    ),
                    "label": out_edge.get("label") or in_edge.get("label") or "Bypassed temporary support",
                    "interface": out_edge.get("interface") or in_edge.get("interface") or operating_kind,
                    "from_pin": in_edge.get("from_pin") or "",
                    "to_pin": out_edge.get("to_pin") or "",
                    "wire": out_edge.get("wire") or in_edge.get("wire") or "",
                    "source_interface_id": (
                        in_edge.get("source_interface_id")
                        or in_edge.get("from_interface_id")
                        or ""
                    ),
                    "target_interface_id": (
                        out_edge.get("target_interface_id")
                        or out_edge.get("to_interface_id")
                        or ""
                    ),
                    "polarity": bypass_polarity,
                    "description": f"Live display bypasses temporary support/tool {component.get('label') or removed_id}.",
                }
                bypasses.append(bypass)

    cleaned["connections"] = [
        edge for edge in edges
        if edge.get("from") not in removable_ids and edge.get("to") not in removable_ids
    ] + bypasses
    cleaned["support_tool_warnings"] = list(dict.fromkeys(str(item) for item in warnings if str(item or "").strip()))
    return cleaned


def _meaningful_tokens(value):
    stop = {
        "from", "into", "with", "this", "that", "connect", "connects", "connection",
        "input", "output", "source", "external", "module", "device", "component",
    }
    return {
        token for token in re.findall(r"[a-z0-9][a-z0-9+.#-]{2,}", str(value or "").lower())
        if token not in stop
    }


def _self_loop_source_score(component, edge, target):
    kind = component_display_kind(component)
    operating_kind = edge_operating_kind(edge)
    score = 0
    if is_external_item(component):
        score += 7
    if operating_kind == "power" and kind in {"power_source", "external_power_source"}:
        score += 5
    elif operating_kind == "data" and kind in {"external_interface", "sensor", "connector"}:
        score += 4
    elif operating_kind == "data" and kind in {"communication", "controller", "computer"}:
        score += 2
    elif operating_kind == "mechanical" and kind in {"mechanical_structure", "actuator", "mechanical_load"}:
        score += 3

    edge_hint = _text(
        edge.get("label"), edge.get("interface"), edge.get("description"),
        edge.get("from_pin"), edge.get("to_pin"), edge.get("wire"),
    )
    candidate_tokens = _meaningful_tokens(_text(component.get("label"), component.get("name"), component.get("role")))
    hint_tokens = _meaningful_tokens(edge_hint)
    score += min(len(candidate_tokens & hint_tokens) * 3, 9)

    # A candidate already described as downstream of the target is not an upstream source.
    target_tokens = _meaningful_tokens(_text(target.get("label"), target.get("name")))
    if candidate_tokens and candidate_tokens <= target_tokens:
        score -= 4
    return score


def repair_obvious_self_loops(architecture):
    """Repair a self-loop only when one upstream endpoint is unambiguous.

    This handles external phone/laptop/CAN/mains sources and explicit sensor
    sources without rewriting feedback/internal loops based on guesswork.
    """
    repaired = deepcopy(architecture or {})
    components = list(repaired.get("components") or [])
    connections = list(repaired.get("connections") or [])
    by_id = {component.get("id"): component for component in components if component.get("id")}
    repairs = list(repaired.get("repaired_self_loops") or [])

    for edge in connections:
        endpoint = edge.get("from")
        if not endpoint or endpoint != edge.get("to") or edge.get("allow_self_loop") is True:
            continue
        target = by_id.get(endpoint)
        if not target:
            continue
        ranked = []
        for component in components:
            if component.get("id") == endpoint or not component.get("id"):
                continue
            score = _self_loop_source_score(component, edge, target)
            if score >= 6:
                ranked.append((score, str(component.get("id")), component))
        ranked.sort(key=lambda row: (-row[0], row[1]))
        if not ranked:
            continue
        # Equal/near-equal candidates mean the source is not obvious enough to repair.
        if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 2:
            continue
        source = ranked[0][2]
        old_endpoint = endpoint
        edge["from"] = source.get("id")
        edge["from_component_id"] = source.get("id")
        edge["repaired_self_loop"] = True
        edge["repair_reason"] = "Deterministic cleanup selected the uniquely supported upstream source endpoint."
        repairs.append({
            "edge_id": edge.get("id"),
            "old_endpoint": old_endpoint,
            "from": source.get("id"),
            "to": target.get("id"),
        })

    repaired["connections"] = connections
    repaired["repaired_self_loops"] = repairs
    return repaired


def recover_obvious_display_edges(architecture):
    """Add deterministic inferred display edges when existing text clearly implies them."""
    recovered = deepcopy(architecture or {})
    components = [component for component in recovered.get("components") or [] if is_live_display_component(component)]
    edges = list(recovered.get("connections") or [])
    all_text = architecture_text(recovered)
    inferred = []

    by_kind = {}
    for component in components:
        by_kind.setdefault(component_display_kind(component), []).append(component)

    def add(source, target, kind, reason):
        if not source or not target or source.get("id") == target.get("id"):
            return
        if _edge_exists(edges + inferred, source.get("id"), target.get("id"), kind):
            return
        inferred.append(_make_inferred_edge(source.get("id"), target.get("id"), kind, reason, len(inferred) + 1))

    external_interfaces = by_kind.get("external_interface", [])
    communication_components = by_kind.get("communication", [])

    for external in external_interfaces:
        external_text = component_text(external)

        # User radio/controller sends commands to the onboard receiver.
        if has_any(external_text, (
            "radio transmitter",
            "remote transmitter",
            "handheld transmitter",
            "controller radio",
            "pilot radio",
        )):
            receiver_candidates = [
                component
                for component in communication_components
                if has_any(component_text(component), (
                    "receiver",
                    "rc_receiver",
                    "rc receiver",
                    "sbus",
                    "rx module",
                ))
            ]

            if len(receiver_candidates) == 1:
                add(
                    external,
                    receiver_candidates[0],
                    "data",
                    "External radio transmitter provides the wireless control input.",
                )

        # Onboard video transmitter sends video to external goggles/monitor.
        if has_any(external_text, (
            "goggles",
            "fpv goggles",
            "video monitor",
            "external display",
            "viewer",
        )):
            transmitter_candidates = [
                component
                for component in communication_components
                if has_any(component_text(component), (
                    "video transmitter",
                    "vtx",
                    "5.8ghz transmitter",
                    "5.8 ghz transmitter",
                ))
            ]

            if len(transmitter_candidates) == 1:
                add(
                    transmitter_candidates[0],
                    external,
                    "data",
                    "Onboard video transmitter sends the wireless video feed to the external display.",
                )
    if has_any(all_text, MOUNT_TERMS):
        for structure in by_kind.get("mechanical_structure", []):
            structure_text = component_text(structure)
            if not has_any(structure_text + " " + all_text, MOUNT_TERMS):
                continue
            for target in components:
                target_kind = component_display_kind(target)
                if target.get("id") == structure.get("id") or target_kind not in {"actuator", "mechanical_load", "driver", "controller", "computer", "sensor", "display", "communication", "connector", "power_distribution", "regulator"}:
                    continue
                add(structure, target, "mechanical", "Inferred from workflow/component text to keep display graph structurally connected.")

    if has_any(all_text, MECHANICAL_LOAD_TERMS + ("shaft", "spin", "rotate", "rotation")):
        for load in by_kind.get("mechanical_load", []):
            for actuator in by_kind.get("actuator", []):
                if has_any(component_text(load) + " " + component_text(actuator) + " " + all_text, ("shaft", "spin", "rotate", "prop", "wheel", "motor", "fan blade", "rotor blade", "turbine blade")):
                    add(actuator, load, "mechanical", "Inferred from workflow/component text to keep display graph structurally connected.")

    if has_any(all_text, DRIVE_TERMS):
        for driver in by_kind.get("driver", []):
            for load in by_kind.get("actuator", []) + by_kind.get("display", []):
                add(driver, load, "power", "Inferred from workflow/component text to keep display graph structurally connected.")

    if has_any(all_text, PROTOCOL_TERMS):
        controllers = by_kind.get("controller", []) + by_kind.get("computer", [])
        for controller in controllers:
            for target_kind in ("sensor", "communication", "display", "driver", "connector"):
                for target in by_kind.get(target_kind, []):
                    add(target, controller, "data", "Inferred from workflow/component text to keep display graph structurally connected.")

    power_sources = by_kind.get("power_source", []) + by_kind.get("external_power_source", [])
    power_targets = by_kind.get("power_distribution", []) + by_kind.get("regulator", []) + by_kind.get("driver", []) + by_kind.get("controller", [])
    if power_sources and power_targets and has_any(all_text, ("power", "battery", "source", "vin", "vbat", "bec", "ubec", "regulator", "driver")):
        for source in power_sources:
            has_power_edge = any(edge_operating_kind(edge) == "power" and source.get("id") in {edge.get("from"), edge.get("to")} for edge in edges + inferred)
            if not has_power_edge:
                add(source, power_targets[0], "power", "Inferred from workflow/component text to keep display graph structurally connected.")

    recovered["connections"] = edges + inferred
    recovered["inferred_display_edges"] = inferred
    return recovered


def validate_display_graph(display_graph):
    nodes = display_graph.get("nodes") or []
    edges = display_graph.get("edges") or []
    node_ids = {node.get("id") for node in nodes}
    diagnostics = {
        "skipped_edges": list(display_graph.get("skipped_edges") or []),
        "missing_endpoints": [],
        "isolated_nodes": [],
        "structural_blockers": [],
        "review_only_warnings": list(display_graph.get("review_only_warnings") or []),
    }

    degree = {node_id: 0 for node_id in node_ids if node_id}
    for edge in edges:
        missing = [endpoint for endpoint in (edge.get("from"), edge.get("to")) if endpoint not in node_ids]
        if missing:
            item = {"id": edge.get("id"), "from": edge.get("from"), "to": edge.get("to"), "missing": missing}
            diagnostics["missing_endpoints"].append(item)
            diagnostics["structural_blockers"].append(f"Missing edge endpoint after cleanup: {edge.get('id') or edge.get('from') or 'edge'}.")
            continue
        if edge.get("from") == edge.get("to") and edge.get("allow_self_loop") is not True:
            diagnostics["structural_blockers"].append(
                f"Invalid self-loop after cleanup: {edge.get('id') or edge.get('from') or 'edge'} still needs distinct source and target endpoints."
            )
            continue
        degree[edge.get("from")] = degree.get(edge.get("from"), 0) + 1
        degree[edge.get("to")] = degree.get(edge.get("to"), 0) + 1

    for node in nodes:
        node_id = node.get("id")
        kind = component_display_kind(node)
        text = component_text(node)
        intentionally_external = is_external_item(node) or has_any(text, ("wireless", "external", "user-owned", "user provided", "user-provided"))
        optional_or_hidden = is_optional_item(node) or node.get("render_in_graph") is False
        if kind in DISPLAY_LIVE_KINDS and not intentionally_external and not optional_or_hidden and len(nodes) > 1 and degree.get(node_id, 0) == 0:
            item = {"id": node_id, "label": node.get("label"), "kind": kind}
            diagnostics["isolated_nodes"].append(item)
            diagnostics["structural_blockers"].append(f"Visible important live node isolated after cleanup: {node.get('label') or node_id}.")

    kinds = {}
    for node in nodes:
        kinds.setdefault(component_display_kind(node), []).append(node)

    if (kinds.get("power_source") or kinds.get("external_power_source")) and any(kinds.get(kind) for kind in POWERED_KINDS):
        source_ids = {
            node.get("id")
            for node in (kinds.get("power_source") or []) + (kinds.get("external_power_source") or [])
            if not hard_energy_source_exclusion(node)
        }
        has_source_power = any(edge_operating_kind(edge) == "power" and (edge.get("from") in source_ids or edge.get("to") in source_ids) for edge in edges)
        if not has_source_power:
            diagnostics["structural_blockers"].append("Missing source path after cleanup: visible power source has no power edge to live powered components.")

    if kinds.get("driver") and any(kinds.get(kind) for kind in LOAD_KINDS):
        load_ids = {node.get("id") for kind in LOAD_KINDS for node in kinds.get(kind, [])}
        driver_ids = {node.get("id") for node in kinds.get("driver") or []}
        has_driver_load = any(
            edge_operating_kind(edge) in {"power", "data", "mechanical"}
            and {edge.get("from"), edge.get("to")} & driver_ids
            and {edge.get("from"), edge.get("to")} & load_ids
            for edge in edges
        )
        if not has_driver_load:
            diagnostics["structural_blockers"].append("Missing driver/load path after cleanup: visible driver has no output/load edge.")

    diagnostics["structural_blockers"] = list(dict.fromkeys(diagnostics["structural_blockers"]))
    return diagnostics

def promote_required_mechanical_load_materials(architecture):
    cleaned = deepcopy(architecture or {})
    components = list(cleaned.get("components") or [])
    materials = list(cleaned.get("materials") or [])

    existing_part_ids = {
        component.get("part_id")
        for component in components
        if component.get("part_id")
    }

    existing_ids = {
        component.get("id")
        for component in components
        if component.get("id")
    }

    for material in materials:
        material_id = material.get("id")
        if not material_id or material_id in existing_part_ids:
            continue

        material_text_value = _text(
            material.get("id"),
            material.get("name"),
            material.get("category"),
            material.get("exact_part"),
            material.get("why"),
            material.get("notes"),
        )

        if is_optional_item(material) or material.get("render_in_graph") is False:
            continue
        if is_support_material(material) or is_external_item(material):
            continue

        if not has_any(material_text_value, MECHANICAL_LOAD_TERMS):
            continue

        base_id = "comp_" + str(material_id).lower().replace("mat_", "")
        component_id = base_id
        suffix = 2

        while component_id in existing_ids:
            component_id = f"{base_id}_{suffix}"
            suffix += 1

        existing_ids.add(component_id)

        components.append({
            "id": component_id,
            "label": material.get("name") or material.get("exact_part") or component_id,
            "type": "Mechanical Load",
            "layer": "mechanical",
            "role": "mechanical output/load",
            "part_id": material_id,
            "voltage": "n/a",
            "interfaces": ["mechanical_mount"],
            "pins": [],
            "quantity": material.get("quantity") or 1,
            "description": material.get("why") or material.get("notes") or "Mechanical load attached to an actuator.",
            "verification_status": material.get("verification_status") or "unverified",
        })

    cleaned["components"] = components
    cleaned["materials"] = materials
    return ensure_required_mechanical_output_components(cleaned)