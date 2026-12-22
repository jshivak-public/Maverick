"""Schema-facing constants for architecture JSON contracts.

The generator is permissive at its input boundary, but the rest of the
application should share one deterministic status and severity vocabulary.
"""

DISPLAY_EDGE_KINDS = ("power", "data", "mechanical")

# The electronic engine keeps the legacy display vocabulary above, but uses a
# richer internal connection taxonomy.  These values are intentionally plain
# strings so architecture JSON remains portable across the Python and browser
# boundaries.
CONNECTION_KINDS = (
    "positive_power",
    "ground",
    "signal",
    "data",
    "control",
    "mechanical",
    "rf",
    "fluid",
    "support",
    "unknown",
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

ARCHITECTURE_RESPONSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "mode",
        "message",
        "questions",
        "architecture",
    ],
    "properties": {
        "mode": {
            "type": "string",
            "enum": ["architecture"],
        },
        "message": {
            "type": "string",
        },
        "questions": {
            "type": "array",
            "items": {"type": "string"},
        },
        "architecture": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "title",
                "summary",
                "difficulty",
                "estimated_build_time",
                "assumptions",
                "materials",
                "components",
                "connections",
                "workflow_steps",
                "validation_requirements",
                "safety_notes",
                "next_steps",
            ],
            "properties": {
                # Include your complete permitted definitions here.
            },
        },
    },
}

INTERFACE_KINDS = (
    "power_source",
    "power_input",
    "ground",
    "signal",
    "data",
    "control",
    "mechanical",
    "rf",
    "fluid",
    "support",
    "unknown",
)

SUPPORTED_PROTOCOLS = (
    "spi",
    "i2c",
    "uart",
    "can",
    "rs485",
    "usb",
    "pwm",
    "analog",
    "audio",
    "led_data",
    "rf",
    "mechanical",
)

ISSUE_SEVERITIES = (
    "structural_blocker",
    "verification",
    "build_time_test",
    "advisory",
    "informational",
)

ISSUE_BUCKETS = {
    "structural_blocker": "structural_blockers",
    "verification": "verification_items",
    "advisory": "advisories",
    "informational": "informational",
}

# New callers should use this complete projection.  ISSUE_BUCKETS remains the
# four-bucket legacy projection because older UI code compares its key set.
ELECTRONIC_ISSUE_BUCKETS = {
    **ISSUE_BUCKETS,
    "build_time_test": "build_time_tests",
}

ISSUE_SEVERITY_ALIASES = {
    "blocker": "structural_blocker",
    "blocking": "structural_blocker",
    "structural": "structural_blocker",
    "structural_blocker": "structural_blocker",
    "structural_blockers": "structural_blocker",
    "error": "structural_blocker",
    "critical": "structural_blocker",
    "verification": "verification",
    "verification_item": "verification",
    "verification_items": "verification",
    "warning": "verification",
    "review": "verification",
    "build_time_test": "build_time_test",
    "build_time_tests": "build_time_test",
    "pending_build_test": "build_time_test",
    "pending_test": "build_time_test",
    "measurement": "build_time_test",
    "advice": "advisory",
    "advisory": "advisory",
    "advisories": "advisory",
    "info": "informational",
    "information": "informational",
    "informational": "informational",
    "note": "informational",
}

DESIGN_STATUSES = (
    "needs_structural_fix",
    "needs_verification",
    "ready_for_build_checks",
    "buildable_draft",
    "architecture_complete",
    "architecture_has_unresolved_blockers",
)

REPAIRABILITY_CLASSES = (
    "deterministic",
    "constrained_llm",
    "topology_regeneration",
    "requires_user_decision",
    "compiler_defect",
    "needs_lookup",
    "needs_build_test",
    "not_repairable",
)

SYSTEM_MAP_DOMAINS = (
    "requirements",
    "mechanical",
    "electrical",
    "software",
)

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


SYSTEM_MODEL_SCHEMA = {
    "type": "object",
    "additionalProperties": True,
    "required": [
        "project_id", "revision", "system_revision_id", "requirements", "functions", "subsystems",
        "components", "software_elements", "interfaces", "parameters", "relationships", "decisions",
        "evidence", "verification_items", "system_revisions", "artifact_manifests",
        "artifact_revision_history", "artifact_dependency_graph", "revision_history",
    ],
    "properties": {
        "schema_version": {"oneOf": [{"type": "integer", "const": 6}, {"type": "string", "const": "7.0"}]},
        "project_id": {"type": "string"},
        "revision": {"type": "integer", "minimum": 1},
        "system_revision_id": {"type": "string"},
        "requirements": {"type": "array"},
        "functions": {"type": "array"},
        "subsystems": {"type": "array"},
        "components": {"type": "array"},
        "software_elements": {"type": "array"},
        "compute_nodes": {"type": "array"},
        "programmable_logic": {"type": "array"},
        "clock_domains": {"type": "array"},
        "reset_domains": {"type": "array"},
        "power_domains": {"type": "array"},
        "isolation_boundaries": {"type": "array"},
        "control_loops": {"type": "array"},
        "networks": {"type": "array"},
        "mechanical_constraints": {"type": "array"},
        "safety_functions": {"type": "array"},
        "redundancy_groups": {"type": "array"},
        "software_deployments": {"type": "array"},
        "real_time_constraints": {"type": "array"},
        "data_flows": {"type": "array"},
        "thermal_zones": {"type": "array"},
        "architecture_extensions": {"type": "object"},
        "interfaces": {"type": "array"},
        "parameters": {"type": "array"},
        "relationships": {"type": "array"},
        "decisions": {"type": "array"},
        "evidence": {"type": "array"},
        "verification_items": {"type": "array"},
        "system_revisions": {"type": "array"},
        "artifact_manifests": {"type": "object"},
        "artifact_revision_history": {"type": "array"},
        "artifact_dependency_graph": {"type": "object"},
        "artifact_jobs": {"type": "array"},
        "revision_history": {"type": "array"},
    },
}

SYSTEM_MAP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["version", "nodes", "relationships"],
    "properties": {
        "version": {"type": "integer", "const": 1},
        "nodes": {
            "type": "array",
            "maxItems": 24,
            "items": {
                "type": "object",
                "required": ["id", "domain", "kind", "label"],
                "properties": {
                    "id": {"type": "string"},
                    "domain": {"type": "string"},
                    "kind": {"type": "string"},
                    "label": {"type": "string"},
                    "summary": {"type": "string"},
                    "specifications": {"type": "object"},
                    "requirement_ids": {"type": "array", "items": {"type": "string"}},
                    "related_component_ids": {"type": "array", "items": {"type": "string"}},
                    "related_material_ids": {"type": "array", "items": {"type": "string"}},
                    "verification_status": {"type": "string"},
                    "unresolved_questions": {"type": "array", "items": {"type": "string"}},
                    "source": {"type": "string"},
                    "optional": {"type": "boolean"},
                    "render_in_map": {"type": "boolean"},
                    "responsibilities": {"type": "array", "items": {"type": "string"}},
                    "inputs": {"type": "array", "items": {"type": "string"}},
                    "outputs": {"type": "array", "items": {"type": "string"}},
                    "configuration_values": {"type": "object"},
                    "hardware_dependencies": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "relationships": {
            "type": "array",
            "maxItems": 36,
            "items": {
                "type": "object",
                "required": ["id", "from", "to", "type", "label"],
                "properties": {
                    "id": {"type": "string"},
                    "from": {"type": "string"},
                    "to": {"type": "string"},
                    "type": {"type": "string"},
                    "label": {"type": "string"},
                    "rationale": {"type": "string"},
                    "requirement_ids": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number"},
                    "source": {"type": "string"},
                },
            },
        },
    },
}

# The architecture schema is intentionally permissive at this boundary.  Add
# the optional multidisciplinary contract without making old responses fail.
try:
    architecture_properties = ARCHITECTURE_RESPONSE_SCHEMA["properties"]["architecture"]["properties"]
    architecture_properties["system_map"] = SYSTEM_MAP_SCHEMA
    architecture_properties["system_model"] = SYSTEM_MODEL_SCHEMA
    architecture_properties["architecture_extensions"] = {"type": "object"}
    # Legacy projection fields remain accepted for backwards compatibility.
    for scalar_name in ("title", "summary", "difficulty", "estimated_build_time"):
        architecture_properties.setdefault(scalar_name, {"type": "string"})
    for array_name in (
        "assumptions", "materials", "components", "connections", "workflow_steps",
        "validation_requirements", "safety_notes", "next_steps",
        "assumption_records", "canonical_requirements", "canonical_subsystems",
        "power_sources", "power_rails", "electrical_connections", "interfaces",
        "canonical_interfaces", "mechanical_elements", "firmware_modules",
        "software_tasks", "calculations", "verification_obligations", "risks",
        "power_states", "evidence", "change_history",
        "decisions", "lookup_requests", "verification_items",
        "traceability_paths", "architecture_decision_slots",
        "component_requirements",
    ):
        architecture_properties.setdefault(array_name, {"type": "array"})
    for object_name in (
        "architecture_class", "storage_architecture", "projection_metadata",
        "canonical_model", "canonical_completion_gate", "human_readable_projection",
    ):
        architecture_properties.setdefault(object_name, {"type": "object"})
    for extension_name in (
        "compute_nodes", "programmable_logic", "clock_domains", "reset_domains",
        "power_domains", "isolation_boundaries", "control_loops", "networks",
        "mechanical_constraints", "safety_functions", "redundancy_groups",
        "software_deployments", "real_time_constraints", "data_flows", "thermal_zones",
    ):
        architecture_properties[extension_name] = {"type": "array"}
except (KeyError, TypeError):
    pass


VIRTUAL_PROTOTYPE_PRIMITIVES = (
    "box", "rounded_box", "cylinder", "board", "plate", "sphere",
    "capsule", "cone", "ring", "connector", "sensor", "placeholder",
)

VIRTUAL_PROTOTYPE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["version", "units", "assembly", "parts", "functional_regions", "estimates", "assumptions", "verification_items"],
    "properties": {
        "version": {"type": "integer", "const": 1},
        "units": {"type": "string", "const": "mm"},
        "assembly": {"type": "object"},
        "parts": {
            "type": "array",
            "maxItems": 40,
            "items": {
                "type": "object",
                "required": ["id", "name", "category", "primitive", "transform", "dimensions"],
                "properties": {
                    "id": {"type": "string"},
                    "source_node_ids": {"type": "array", "items": {"type": "string"}},
                    "source_component_ids": {"type": "array", "items": {"type": "string"}},
                    "source_material_ids": {"type": "array", "items": {"type": "string"}},
                    "name": {"type": "string"},
                    "category": {"type": "string"},
                    "primitive": {"type": "string", "enum": list(VIRTUAL_PROTOTYPE_PRIMITIVES)},
                    "parent_id": {"type": "string"},
                    "transform": {"type": "object"},
                    "dimensions": {"type": "object"},
                    "estimated_mass_kg": {"type": ["number", "null"]},
                    "placement_mode": {"type": "string"},
                    "confidence": {"type": "number"},
                    "selectable": {"type": "boolean"},
                    "visible": {"type": "boolean"},
                    "metadata": {"type": "object"},
                    "requirement_ids": {"type": "array", "items": {"type": "string"}},
                    "assumptions": {"type": "array", "items": {"type": "string"}},
                    "verification_status": {"type": "string"},
                },
            },
        },
        "functional_regions": {"type": "array", "maxItems": 12},
        "estimates": {"type": "object"},
        "assumptions": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
        "verification_items": {"type": "array", "maxItems": 20},
        "completeness": {"type": "object"},
    },
}
