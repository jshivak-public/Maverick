import { attachCanonicalReleaseContract } from "../canonicalReleasePayload.js";

const asArray = (value) => (Array.isArray(value) ? value : []);
const asObject = (value) => (value && typeof value === "object" && !Array.isArray(value) ? value : {});
const text = (value, limit = 1600) => String(value ?? "").trim().slice(0, limit);

const COMPONENT_KEYS = [
  "id", "label", "name", "type", "layer", "role", "description", "quantity",
  "part_id", "bom_item_id", "manufacturer", "manufacturer_part_number", "mpn", "exact_part", "model", "source_kind",
  "part_search_query", "package", "package_name", "symbol_id", "footprint", "footprint_id",
  "datasheet_url", "manufacturer_product_url", "lifecycle_status", "availability_status",
  "voltage", "voltage_domain", "voltage_min_v", "voltage_max_v",
  "input_voltage_min_v", "input_voltage_max_v", "input_voltage_range_v",
  "output_voltage_v", "output_voltage_min_v", "output_voltage_max_v",
  "current_a", "max_current_a", "continuous_current_a", "peak_current_a", "power_w",
  "support_only", "mechanical_only", "verification_status", "confidence",
];

const INTERFACE_KEYS = [
  "id", "component_id", "name", "label", "pin", "pins", "kind", "interface_kind",
  "direction", "protocol", "signal_role", "signal_roles", "voltage", "voltage_domain",
  "voltage_min_v", "voltage_max_v", "current_a", "current_role", "classification",
  "role", "required", "confidence", "source_of_truth", "verification_status",
];

const CONNECTION_KEYS = [
  "id", "from", "to", "source_component_id", "target_component_id", "from_pin", "to_pin",
  "source_interface_id", "target_interface_id", "label", "short_label", "interface", "kind",
  "wire_kind", "wire", "classification", "protocol", "signal_role", "signal_roles",
  "direction", "description", "compatibility_status", "reason", "required", "confidence",
  "source_of_truth", "verification_status", "net_id", "voltage", "voltage_domain",
];

function copyScalarFields(source, keys, stringLimit = 1600) {
  const result = {};
  for (const key of keys) {
    const value = source?.[key];
    if (value === undefined || value === null || value === "") continue;
    result[key] = typeof value === "string" ? text(value, stringLimit) : value;
  }
  return result;
}

function compactPin(pin) {
  if (typeof pin === "string" || typeof pin === "number") return text(pin, 160);
  if (!pin || typeof pin !== "object") return null;
  return copyScalarFields(pin, [
    "id", "name", "label", "pin", "number", "kind", "direction", "protocol", "signal_role",
    "voltage", "voltage_domain", "voltage_min_v", "voltage_max_v", "required", "confidence",
  ], 240);
}

function compactInterface(item) {
  if (!item || typeof item !== "object") return null;
  const result = copyScalarFields(item, INTERFACE_KEYS, 360);
  if (Array.isArray(item.pins)) result.pins = item.pins.slice(0, 32).map(compactPin).filter(Boolean);
  if (Array.isArray(item.signal_roles)) result.signal_roles = item.signal_roles.slice(0, 12).map((value) => text(value, 80));
  return result;
}

function compactComponent(component) {
  if (!component || typeof component !== "object") return null;
  const result = copyScalarFields(component, COMPONENT_KEYS, 720);
  result.id = text(component.id || component.component_id, 160);
  result.label = text(component.label || component.name || result.id, 240);
  if (!result.id) return null;

  const pins = asArray(component.pins).slice(0, 96).map(compactPin).filter(Boolean);
  if (pins.length) result.pins = pins;

  const typedInterfaces = asArray(component.typed_interfaces || component.typedInterfaces)
    .slice(0, 96)
    .map(compactInterface)
    .filter(Boolean);
  if (typedInterfaces.length) result.typed_interfaces = typedInterfaces;

  const interfaces = asArray(component.interfaces).slice(0, 48).map((item) => {
    if (typeof item === "string") return text(item, 240);
    return compactInterface(item);
  }).filter(Boolean);
  if (interfaces.length) result.interfaces = interfaces;

  for (const key of ["capabilities", "constraints", "uncertainty", "assumptions", "verification_requirements"]) {
    const values = asArray(component[key]).slice(0, 24).map((item) => {
      if (typeof item === "string" || typeof item === "number") return text(item, 360);
      if (!item || typeof item !== "object") return null;
      return copyScalarFields(item, ["id", "code", "name", "label", "message", "description", "status", "value", "unit", "source"], 360);
    }).filter(Boolean);
    if (values.length) result[key] = values;
  }

  const parameters = asObject(component.parameters);
  if (Object.keys(parameters).length) {
    result.parameters = Object.fromEntries(Object.entries(parameters).slice(0, 48).map(([key, value]) => [
      text(key, 120),
      typeof value === "string" ? text(value, 360) : value,
    ]));
  }

  const documentation = asObject(component.documentation);
  if (Object.keys(documentation).length) {
    result.documentation = copyScalarFields(documentation, [
      "manufacturer", "mpn", "datasheet_url", "datasheet_revision", "manufacturer_product_url",
    ], 600);
  }
  const evidenceIds = asArray(component.evidence_ids || component.evidence?.evidence_ids)
    .slice(0, 24).map((value) => text(value, 200)).filter(Boolean);
  if (evidenceIds.length) result.evidence_ids = evidenceIds;
  for (const key of ["specifications", "key_ratings", "ratings"]) {
    const values = asObject(component[key]);
    if (Object.keys(values).length) {
      result[key] = Object.fromEntries(Object.entries(values).slice(0, 64).map(([name, value]) => [
        text(name, 120),
        typeof value === "string" ? text(value, 360) : value,
      ]));
    }
  }
  const candidates = asArray(component.part_candidates || component.implementation_candidates)
    .slice(0, 12)
    .map(compactSelectedPart)
    .filter(Boolean);
  if (candidates.length) result.part_candidates = candidates;
  return result;
}

function compactConnection(connection) {
  if (!connection || typeof connection !== "object") return null;
  const result = copyScalarFields(connection, CONNECTION_KEYS, 720);
  result.id = text(connection.id, 160);
  result.from = text(connection.from || connection.source_component_id, 160);
  result.to = text(connection.to || connection.target_component_id, 160);
  if (!result.id || !result.from || !result.to) return null;
  for (const key of ["assumptions", "signal_roles", "source_connection_ids"]) {
    const values = asArray(connection[key]).slice(0, 16).map((value) => text(value, 240)).filter(Boolean);
    if (values.length) result[key] = values;
  }
  return result;
}

function sourceList(architecture, keys) {
  for (const key of keys) {
    const direct = architecture?.[key];
    if (Array.isArray(direct) && direct.length) return direct;
    if (direct && typeof direct === "object" && !Array.isArray(direct)) {
      const values = Object.values(direct);
      if (values.length) return values;
    }
  }
  const model = asObject(architecture?.system_model || architecture?.model);
  for (const key of keys) {
    const nested = model[key];
    if (Array.isArray(nested) && nested.length) return nested;
    if (nested && typeof nested === "object" && !Array.isArray(nested)) {
      const values = Object.values(nested);
      if (values.length) return values;
    }
  }
  return [];
}

function compactMaterial(material) {
  if (!material || typeof material !== "object") return null;
  const result = copyScalarFields(material, [
    "id", "name", "label", "exact_part", "manufacturer", "mpn", "quantity", "unit",
    "unit_cost", "cost", "currency", "bom_item_id", "component_id", "verification_status",
    "confidence", "notes",
  ], 480);
  result.id = text(material.id || material.bom_item_id || material.name, 160);
  return result.id ? result : null;
}

function compactIssue(issue) {
  if (!issue || typeof issue !== "object") return null;
  const result = copyScalarFields(issue, [
    "id", "code", "rule_id", "severity", "category", "subject_type", "subject_id", "message",
    "blocking", "progress_blocking", "artifact_release_blocking", "verification_required", "advisory",
    "repairability", "status",
  ], 600);
  for (const key of ["affected_ids", "interface_ids", "connection_ids", "net_ids", "required_fields"]) {
    const values = asArray(issue[key]).slice(0, 24).map((value) => text(value, 160)).filter(Boolean);
    if (values.length) result[key] = values;
  }
  return Object.keys(result).length ? result : null;
}

function compactSelectedPart(part) {
  if (!part || typeof part !== "object") return null;
  const result = copyScalarFields(part, [
    "id", "component_id", "manufacturer", "mpn", "exact_part", "part_type",
    "implementation_level", "package", "symbol_id", "footprint_id", "datasheet_url",
    "datasheet_revision", "lifecycle_status", "availability_status", "selection_status",
    "source_kind", "source_provider", "source_confidence", "selection_reason",
    "hard_constraint_pass", "hard_constraint_count",
  ], 600);
  result.evidence_ids = asArray(part.evidence_ids).slice(0, 24).map((value) => text(value, 200)).filter(Boolean);
  result.rejection_reasons = asArray(part.rejection_reasons).slice(0, 12).map((value) => text(value, 320)).filter(Boolean);
  result.unverified_constraints = asArray(part.unverified_constraints).slice(0, 24).map((value) => text(value, 160)).filter(Boolean);
  return result.component_id || result.id ? result : null;
}

function compactPhysicalTerminal(terminal) {
  if (!terminal || typeof terminal !== "object") return null;
  const result = copyScalarFields(terminal, [
    "id", "component_id", "part_id", "terminal", "physical_pin_number", "pad_number",
    "pin_name", "electrical_type", "direction", "power_domain", "logic_domain",
    "status", "evidence_id", "confidence", "required", "nc", "exclusive", "connector_id",
  ], 320);
  result.alternate_functions = asArray(terminal.alternate_functions).slice(0, 32).map((value) => text(value, 120)).filter(Boolean);
  result.logical_roles = asArray(terminal.logical_roles).slice(0, 24).map((value) => text(value, 120)).filter(Boolean);
  result.evidence_ids = asArray(terminal.evidence_ids).slice(0, 16).map((value) => text(value, 200)).filter(Boolean);
  return result.id ? result : null;
}

function compactSemanticNet(net) {
  if (!net || typeof net !== "object") return null;
  const result = copyScalarFields(net, [
    "id", "name", "net_class", "voltage_domain", "signal_type", "protocol",
    "dependency_phase", "dependency_order", "realization_status",
  ], 320);
  result.endpoints = asArray(net.endpoints).slice(0, 64).map((endpoint) => copyScalarFields(endpoint, [
    "part_id", "component_id", "physical_terminal_id", "physical_pin_number",
    "pad_number", "pin_name", "circuit_terminal_id",
  ], 240)).filter((endpoint) => endpoint.part_id || endpoint.component_id);
  for (const key of ["architecture_interface_ids", "architecture_intent_ids", "circuit_block_ids", "calculation_ids", "evidence_ids", "logical_roles"]) {
    const values = asArray(net[key]).slice(0, 32).map((value) => text(value, 180)).filter(Boolean);
    if (values.length) result[key] = values;
  }
  return result.id ? result : null;
}

function compactElectricalDesign(design) {
  const source = asObject(design);
  if (!Object.keys(source).length) return null;
  return {
    schema_version: text(source.schema_version, 32),
    project_id: text(source.project_id, 160),
    architecture_revision: Number(source.architecture_revision || 0),
    architecture_revision_id: text(source.architecture_revision_id, 240),
    revision: Number(source.revision || 0),
    electrical_design_revision_id: text(source.electrical_design_revision_id, 240),
    content_hash: text(source.content_hash, 160),
    part_resolution_status: text(source.part_resolution_status, 80),
    parts_ready: source.parts_ready === true,
    terminal_resolution_status: text(source.terminal_resolution_status, 80),
    support_synthesis_status: text(source.support_synthesis_status, 80),
    support_ready: source.support_ready === true,
    support_netlist_ready: source.support_netlist_ready === true,
    semantic_netlist_status: text(source.semantic_netlist_status, 80),
    semantic_netlist_ready: source.semantic_netlist_ready === true,
    wiring_ready: source.wiring_ready === true,
    erc_status: text(source.erc_status, 80),
    complete_reviewable: source.complete_reviewable === true,
    identity_ready: source.identity_ready === true,
    schematic_contract_ready: source.schematic_contract_ready === true,
    physical_terminals_ready: source.physical_terminals_ready === true,
    bom_verification_ready: source.bom_verification_ready === true,
    canonical_release_ready: source.canonical_release_ready === true,
    selected_parts: asArray(source.selected_parts).slice(0, 512).map(compactSelectedPart).filter(Boolean),
    physical_terminals: asArray(source.physical_terminals).slice(0, 4096).map(compactPhysicalTerminal).filter(Boolean),
    semantic_nets: asArray(source.semantic_nets).slice(0, 2048).map(compactSemanticNet).filter(Boolean),
    implementation_roles: asArray(source.implementation_roles).slice(0, 512).map((item) => copyScalarFields(item, [
      "component_id", "implementation_class", "included_in_electrical_realization", "classification_reason",
    ], 320)).filter((item) => item.component_id),
    findings: asArray(source.findings).slice(0, 256).map(compactIssue).filter(Boolean),
    deterministic_gates: asArray(source.deterministic_gates).slice(0, 64).map((gate) => copyScalarFields(gate, [
      "gate_id", "status", "description", "blocking",
    ], 480)).filter((gate) => gate.gate_id),
    part_resolution_summary: asObject(source.part_resolution_summary),
    terminal_resolution_summary: asObject(source.terminal_resolution_summary),
    support_synthesis_summary: asObject(source.support_synthesis_summary),
    semantic_netlist_summary: asObject(source.semantic_netlist_summary),
    electrical_analysis_summary: asObject(source.electrical_analysis_summary),
    readiness_report: asObject(source.readiness_report),
    realization_readiness: asObject(source.realization_readiness),
    realization_dependency_graph: asObject(source.realization_dependency_graph),
    realization_resume_checkpoint: asObject(source.realization_resume_checkpoint),
    realization_checkpoint_history: asArray(source.realization_checkpoint_history).slice(-16).map((item) => asObject(item)),
  };
}

export function compactArchitectureForSchematicRequest(architecture = {}) {
  const source = asObject(architecture);
  const components = sourceList(source, ["components", "component_map"])
    .slice(0, 512)
    .map(compactComponent)
    .filter(Boolean);
  const connections = sourceList(source, ["connections", "electrical_connections", "connection_map"])
    .slice(0, 2048)
    .map(compactConnection)
    .filter(Boolean);
  const materials = sourceList(source, ["materials", "bom", "bom_items"])
    .slice(0, 512)
    .map(compactMaterial)
    .filter(Boolean);
  const rawIssues = [
    ...asArray(source.structural_blockers),
    ...asArray(source.architecture_blockers),
    ...asArray(source.validation_summary?.issues),
    ...asArray(source.validation?.issues),
  ];
  const issues = rawIssues.slice(0, 160).map(compactIssue).filter(Boolean);
  const model = asObject(source.system_model || source.canonical_model || source.model);
  const electricalDesign = compactElectricalDesign(source.electrical_design || model.electrical_design);

  return attachCanonicalReleaseContract({
    title: text(source.title || source.name || "Current architecture", 240),
    summary: text(source.summary || source.description, 1200),
    project_id: text(source.project_id, 160),
    system_revision_id: text(source.system_revision_id || source.current_system_revision_id, 200),
    architecture_revision: Number(source.architecture_revision || source.revision || 1),
    components,
    connections,
    materials,
    assumptions: asArray(source.assumptions).slice(0, 40).map((value) => text(typeof value === "string" ? value : JSON.stringify(value), 600)),
    validation_requirements: asArray(source.validation_requirements).slice(0, 64).map((value) => text(typeof value === "string" ? value : JSON.stringify(value), 600)),
    safety_notes: asArray(source.safety_notes).slice(0, 40).map((value) => text(typeof value === "string" ? value : JSON.stringify(value), 600)),
    structural_blockers: issues,
    architecture_blockers: issues,
    electrical_design: electricalDesign || undefined,
  }, source);
}

export function buildSchematicGenerationPayload({
  requestId,
  workspaceId,
  userRequest,
  architecture,
  architectureRevision,
  resumeRequested = false,
  resumeCheckpointId = "",
  allowWorkingArchitecture = false,
  userConfirmedBlockerOverride = false,
} = {}) {
  const compactArchitecture = compactArchitectureForSchematicRequest(architecture);
  const revision = Number(
    architectureRevision
      || compactArchitecture.architecture_revision
      || architecture?.architecture_revision
      || 1,
  );
  compactArchitecture.architecture_revision = revision;
  // Physical ElectricalDesign state is never accepted from frontend workspace
  // rendering state. Explicit recovery carries only an opaque server checkpoint
  // identifier; the backend loads and fingerprint-validates the full revision.
  delete compactArchitecture.electrical_design;
  return {
    request_id: text(requestId, 96),
    workspace_id: text(workspaceId, 128),
    user_request: text(userRequest, 12000),
    architecture: compactArchitecture,
    architecture_revision: revision,
    system_revision_id: compactArchitecture.system_revision_id || undefined,
    resume_requested: Boolean(resumeRequested && text(resumeCheckpointId, 240)),
    resume_checkpoint_id: resumeRequested ? text(resumeCheckpointId, 240) : undefined,
    payload_profile: "schematic_generation_compact_v1",
    allow_working_architecture: Boolean(allowWorkingArchitecture),
    user_confirmed_blocker_override: Boolean(userConfirmedBlockerOverride),
    conversion_mode: allowWorkingArchitecture ? "working_architecture_draft" : "canonical_release",
  };
}
