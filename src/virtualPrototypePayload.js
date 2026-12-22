import { attachCanonicalReleaseContract } from "./canonicalReleasePayload.js";

const ARCHITECTURE_SCALAR_FIELDS = [
  "title",
  "summary",
  "description",
  "product_description",
  "project_summary",
  "architecture_revision",
  "system_revision",
  "revision",
  "authority_status",
  "is_authoritative",
];

const REQUIREMENT_FIELDS = [
  "id",
  "title",
  "name",
  "description",
  "subject",
  "operator",
  "value",
  "unit",
  "tolerance",
  "priority",
  "status",
  "source",
  "verification_method",
  "acceptance_criteria",
  "related_component_ids",
];

const COMPONENT_FIELDS = [
  "id",
  "label",
  "name",
  "type",
  "layer",
  "role",
  "description",
  "quantity",
  "part_id",
  "exact_part",
  "prototype_primitive",
  "prototype_dimensions",
  "dimensions",
  "estimated_mass_kg",
  "mass_kg",
  "constraints",
  "uncertainty",
  "assumptions",
  "verification_status",
  "render_in_prototype",
  "internal_subcomponent",
];

const MATERIAL_FIELDS = [
  "id",
  "name",
  "category",
  "quantity",
  "exact_part",
  "manufacturer",
  "manufacturer_part_number",
  "why",
  "notes",
  "dimensions",
  "mass_kg",
  "estimated_mass_kg",
  "cost",
  "unit_cost",
];

const CONNECTION_FIELDS = [
  "id",
  "from",
  "to",
  "from_component_id",
  "to_component_id",
  "label",
  "kind",
  "connection_kind",
  "interface",
  "direction",
  "description",
  "requirement_ids",
];

const SYSTEM_NODE_FIELDS = [
  "id",
  "domain",
  "kind",
  "label",
  "summary",
  "specifications",
  "requirement_ids",
  "related_component_ids",
  "related_material_ids",
  "verification_status",
  "unresolved_questions",
];

const SYSTEM_RELATIONSHIP_FIELDS = [
  "id",
  "from",
  "to",
  "type",
  "label",
  "rationale",
  "requirement_ids",
];

const PART_FIELDS = [
  "id",
  "source_node_ids",
  "source_component_ids",
  "source_material_ids",
  "name",
  "category",
  "primitive",
  "parent_id",
  "transform_space",
  "transform",
  "dimensions",
  "estimated_mass_kg",
  "placement_mode",
  "confidence",
  "selectable",
  "visible",
  "requirement_ids",
  "assumptions",
  "verification_status",
];

const PART_METADATA_FIELDS = [
  "visual_profile",
  "model_key",
  "product_twin_key",
  "derived_interface",
  "excluded_from_canonical_bom",
  "host_part_id",
  "axis",
  "station",
  "role",
  "mount_face",
  "sensing_normal",
  "field_of_regard",
  "constraint_contract",
  "supports_motor_station",
  "source",
];

const INTERFACE_FIELDS = [
  "id",
  "name",
  "label",
  "type",
  "kind",
  "protocol",
  "direction",
  "connector",
  "mechanical_role",
];

const MAX_REQUIREMENTS = 160;
const MAX_COMPONENTS = 128;
const MAX_MATERIALS = 160;
const MAX_CONNECTIONS = 320;
const MAX_SYSTEM_NODES = 180;
const MAX_SYSTEM_RELATIONSHIPS = 240;
const MAX_INTERFACES_PER_COMPONENT = 24;
const MAX_EXISTING_PARTS = 96;
const MAX_GENERIC_ARRAY_ITEMS = 16;
const MAX_GENERIC_OBJECT_FIELDS = 24;
const MAX_GENERIC_DEPTH = 5;
const MAX_STRING_CHARS = 600;
const MAX_PROMPT_CHARS = 12000;
const MAX_VALUES_PER_FIELD = 128;
const ARCHITECTURE_VALUE_BUDGET = 30000;
const EXISTING_PROTOTYPE_VALUE_BUDGET = 15000;
const REQUEST_VALUE_BUDGET = 60000;

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function list(value) {
  return Array.isArray(value) ? value : [];
}

function createBudget(limit) {
  return { remaining: Math.max(0, Number(limit) || 0) };
}

function consume(budget) {
  if (!budget || budget.remaining <= 0) return false;
  budget.remaining -= 1;
  return true;
}

function compactString(value, maxChars = MAX_STRING_CHARS) {
  const text = String(value ?? "");
  return text.length <= maxChars ? text : `${text.slice(0, maxChars)}…`;
}

function boundedField(value, budget, limit = MAX_VALUES_PER_FIELD) {
  const available = Math.min(budget.remaining, Math.max(1, Number(limit) || MAX_VALUES_PER_FIELD));
  if (available <= 0) return undefined;
  const localBudget = createBudget(available);
  const cleaned = boundedSerializable(value, localBudget);
  budget.remaining -= available - localBudget.remaining;
  return cleaned;
}

function boundedSerializable(value, budget, seen = new WeakSet(), depth = 0) {
  if (!consume(budget)) return undefined;
  if (value == null) return value;
  if (typeof value === "string") return compactString(value);
  if (typeof value === "number") return Number.isFinite(value) ? value : undefined;
  if (typeof value === "boolean") return value;
  if (typeof value !== "object" || depth >= MAX_GENERIC_DEPTH || seen.has(value)) return undefined;

  seen.add(value);
  if (Array.isArray(value)) {
    const next = [];
    const limit = Math.min(value.length, MAX_GENERIC_ARRAY_ITEMS);
    for (let index = 0; index < limit && budget.remaining > 0; index += 1) {
      const cleaned = boundedSerializable(value[index], budget, seen, depth + 1);
      if (cleaned !== undefined) next.push(cleaned);
    }
    seen.delete(value);
    return next;
  }

  const next = {};
  const entries = Object.entries(value).slice(0, MAX_GENERIC_OBJECT_FIELDS);
  for (const [key, item] of entries) {
    if (budget.remaining <= 0) break;
    if (typeof item === "function") continue;
    const cleaned = boundedSerializable(item, budget, seen, depth + 1);
    if (cleaned !== undefined) next[String(key).slice(0, 128)] = cleaned;
  }
  seen.delete(value);
  return next;
}

function selectFields(value, fields, budget) {
  const source = object(value);
  const next = {};
  for (const key of fields) {
    if (budget.remaining <= 0) break;
    if (!Object.prototype.hasOwnProperty.call(source, key)) continue;
    const cleaned = boundedField(source[key], budget);
    if (cleaned !== undefined) next[key] = cleaned;
  }
  return next;
}

function compactInterface(value, budget) {
  return selectFields(value, INTERFACE_FIELDS, budget);
}

function compactComponent(value, budget) {
  const source = object(value);
  const next = selectFields(source, COMPONENT_FIELDS, budget);
  const interfaces = [];
  for (const item of list(source.interfaces || source.typed_interfaces).slice(0, MAX_INTERFACES_PER_COMPONENT)) {
    if (budget.remaining <= 0) break;
    const compact = compactInterface(item, budget);
    if (Object.keys(compact).length) interfaces.push(compact);
  }
  if (interfaces.length) next.interfaces = interfaces;
  return next;
}

function compactSystemMap(value, budget) {
  const source = object(value);
  const nodes = [];
  const prioritizedNodes = list(source.nodes)
    .map((node, index) => ({ node, index }))
    .sort((left, right) => {
      const priority = (item) => {
        const domain = String(item?.node?.domain || "").toLowerCase();
        return ["mechanical", "physical", "requirements", "electrical"].includes(domain) ? 0 : 1;
      };
      return priority(left) - priority(right) || left.index - right.index;
    })
    .slice(0, MAX_SYSTEM_NODES);
  for (const { node } of prioritizedNodes) {
    if (budget.remaining <= 0) break;
    const compact = selectFields(node, SYSTEM_NODE_FIELDS, budget);
    if (Object.keys(compact).length) nodes.push(compact);
  }

  const relationships = [];
  for (const item of list(source.relationships).slice(0, MAX_SYSTEM_RELATIONSHIPS)) {
    if (budget.remaining <= 0) break;
    const compact = selectFields(item, SYSTEM_RELATIONSHIP_FIELDS, budget);
    if (Object.keys(compact).length) relationships.push(compact);
  }
  return { nodes, relationships };
}

function appendBoundedList(target, key, values, maxItems, mapper, budget) {
  const next = [];
  for (const item of list(values).slice(0, maxItems)) {
    if (budget.remaining <= 0) break;
    const compact = mapper(item, budget);
    if (compact !== undefined && (typeof compact !== "object" || compact === null || Object.keys(compact).length)) next.push(compact);
  }
  if (next.length) target[key] = next;
}

/**
 * Return the canonical physical-system projection consumed by the Virtual
 * Prototype endpoint. Every recursive field is bounded by depth, width,
 * string length, and a shared value budget so an old or unusually large saved
 * project cannot recreate the request-amplification failure.
 */
export function compactArchitectureForVirtualPrototype(value) {
  const source = object(value);
  const budget = createBudget(ARCHITECTURE_VALUE_BUDGET);
  const next = attachCanonicalReleaseContract(
    selectFields(source, ARCHITECTURE_SCALAR_FIELDS, budget),
    source,
  );

  // Physical identity and placement inputs are prioritized before verbose
  // requirement prose so malformed legacy acceptance criteria cannot consume
  // the entire request budget.
  appendBoundedList(next, "components", source.components, MAX_COMPONENTS, compactComponent, budget);
  appendBoundedList(next, "materials", source.materials, MAX_MATERIALS, (item, activeBudget) => selectFields(item, MATERIAL_FIELDS, activeBudget), budget);
  appendBoundedList(next, "requirements", source.requirements, MAX_REQUIREMENTS, (item, activeBudget) => selectFields(item, REQUIREMENT_FIELDS, activeBudget), budget);
  appendBoundedList(next, "connections", source.connections, MAX_CONNECTIONS, (item, activeBudget) => selectFields(item, CONNECTION_FIELDS, activeBudget), budget);
  if (budget.remaining > 0) next.system_map = compactSystemMap(source.system_map, budget);

  appendBoundedList(next, "assumptions", source.assumptions, 40, (item, activeBudget) => boundedField(item, activeBudget), budget);
  appendBoundedList(next, "validation_requirements", source.validation_requirements, 60, (item, activeBudget) => boundedField(item, activeBudget), budget);

  return next;
}

function compactPart(value, budget) {
  const source = object(value);
  const next = selectFields(source, PART_FIELDS, budget);
  const metadata = selectFields(source.metadata, PART_METADATA_FIELDS, budget);
  if (Object.keys(metadata).length) next.metadata = metadata;
  return next;
}

/**
 * Keep stable part identities and transforms while excluding CAD history,
 * meshes, render caches, validation logs, and other derived payloads.
 */
export function compactExistingVirtualPrototype(value) {
  const source = object(value);
  if (!list(source.parts).length) return null;
  const budget = createBudget(EXISTING_PROTOTYPE_VALUE_BUDGET);
  const next = {
    version: Number(source.version) || 1,
    units: compactString(source.units || "mm"),
    assembly: selectFields(source.assembly, ["id", "name", "dimensions", "coordinate_system", "primary_datum"], budget),
  };

  appendBoundedList(next, "parts", source.parts, MAX_EXISTING_PARTS, compactPart, budget);
  appendBoundedList(next, "functional_regions", source.functional_regions, 12, (item, activeBudget) => boundedField(item, activeBudget), budget);
  appendBoundedList(next, "assumptions", source.assumptions, 20, (item, activeBudget) => boundedField(item, activeBudget), budget);
  appendBoundedList(next, "verification_items", source.verification_items, 20, (item, activeBudget) => boundedField(item, activeBudget), budget);
  if (source.architecture_revision != null) next.architecture_revision = source.architecture_revision;
  return next;
}

export function compactVirtualPrototypeAttachments(value) {
  const budget = createBudget(1000);
  const next = [];
  for (const attachment of list(value).slice(0, 12)) {
    const compact = selectFields(attachment, [
      "attachment_id",
      "filename",
      "content_type",
      "size_bytes",
      "page_count",
      "scope",
      "owner_id",
    ], budget);
    if (compact.attachment_id) next.push(compact);
  }
  return next;
}

export function countJsonValues(value) {
  const stack = [value];
  let count = 0;
  while (stack.length) {
    const current = stack.pop();
    count += 1;
    if (Array.isArray(current)) stack.push(...current);
    else if (current && typeof current === "object") stack.push(...Object.values(current));
  }
  return count;
}

function copyWithinValueBudget(value, limit) {
  const budget = createBudget(limit);
  return boundedSerializable(value, budget, new WeakSet(), 0);
}

/**
 * Build the exact network body and apply one final total-value circuit breaker.
 * The fallback is intentionally client-side so the user never has to discover
 * a backend JSON-complexity limit through the chat UI again.
 */
export function buildVirtualPrototypeGenerationPayload({
  architecture,
  prototype,
  userRequest,
  attachments,
  allowWorkingArchitecture = false,
  userConfirmedBlockerOverride = false,
}) {
  const payload = {
    architecture: compactArchitectureForVirtualPrototype(architecture),
    existing_virtual_prototype: compactExistingVirtualPrototype(prototype),
    user_request: compactString(userRequest || "", MAX_PROMPT_CHARS),
    attachments: compactVirtualPrototypeAttachments(attachments),
    allow_working_architecture: Boolean(allowWorkingArchitecture),
    user_confirmed_blocker_override: Boolean(userConfirmedBlockerOverride),
  };
  if (countJsonValues(payload) <= REQUEST_VALUE_BUDGET) return payload;
  return copyWithinValueBudget(payload, REQUEST_VALUE_BUDGET);
}
