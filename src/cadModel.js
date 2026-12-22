export const CAD_MODEL_VERSION = 1;
export const CAD_FEATURE_TYPES = Object.freeze([
  "primitive_box", "primitive_cylinder", "primitive_sphere", "primitive_cone",
  "primitive_ring", "primitive_capsule", "sketch", "extrude", "revolve", "sweep",
  "loft", "hole", "fillet", "chamfer", "shell", "pattern_rectangular",
  "pattern_circular", "boolean_join", "boolean_cut", "boolean_intersect", "transform",
]);

const asArray = (value) => (Array.isArray(value) ? value : []);
const asObject = (value) => (value && typeof value === "object" && !Array.isArray(value) ? value : {});
const finite = (value, fallback = 0) => (Number.isFinite(Number(value)) ? Number(value) : fallback);
const positive = (value, fallback = 1) => (finite(value, fallback) > 0 ? finite(value, fallback) : fallback);
const cleanId = (value, fallback = "item") => String(value || "").trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || fallback;
const symbol = (value, fallback = "p") => {
  let token = String(value || "").trim().replace(/[^A-Za-z0-9_]+/g, "_").replace(/^_+|_+$/g, "") || fallback;
  if (/^\d/.test(token)) token = `p_${token}`;
  return token.slice(0, 96);
};
const unique = (value, limit = 80) => [...new Set(asArray(value).map((item) => String(item || "").trim()).filter(Boolean))].slice(0, limit);

function baseFeatureType(primitive) {
  if (["cylinder", "motor", "wheel"].includes(primitive)) return "primitive_cylinder";
  if (primitive === "sphere") return "primitive_sphere";
  if (primitive === "cone") return "primitive_cone";
  if (primitive === "ring") return "primitive_ring";
  if (primitive === "capsule") return "primitive_capsule";
  return "primitive_box";
}

function parameter(part, axis) {
  const labels = { x: "Width", y: "Depth", z: "Height" };
  return {
    id: `param_${part.id}_${axis}`,
    name: `${part.id}_${labels[axis].toLowerCase()}`,
    symbol: symbol(`${part.id}_${labels[axis].toLowerCase()}`),
    label: `${part.name || part.id} ${labels[axis]}`,
    value: positive(part?.dimensions?.[axis], 1),
    unit: "mm",
    expression: "",
    locked: false,
    target: { kind: "part_dimension", part_id: part.id, axis },
    source_component_ids: unique(part.source_component_ids),
    source_requirement_ids: unique(part.requirement_ids),
    description: `Parametric ${axis.toUpperCase()} dimension for ${part.name || part.id}.`,
  };
}

export function deriveCadModel(prototype = {}) {
  const parameters = [];
  const bodies = [];
  const features = [];
  const joints = [];
  asArray(prototype.parts).forEach((part) => {
    if (!part?.id) return;
    const bodyId = `body_${part.id}`;
    const baseId = `feature_${part.id}_base`;
    const transformId = `feature_${part.id}_transform`;
    ["x", "y", "z"].forEach((axis) => parameters.push(parameter(part, axis)));
    bodies.push({
      id: bodyId,
      name: part.name || part.id,
      part_id: part.id,
      component_id: part.source_component_ids?.[0] || "",
      material: part.metadata?.material || "",
      feature_ids: [baseId, transformId],
      visible: part.visible !== false,
      solid: true,
    });
    features.push({
      id: baseId,
      name: `Base ${part.primitive || "solid"}`,
      type: baseFeatureType(part.primitive || "box"),
      body_id: bodyId,
      part_id: part.id,
      suppressed: false,
      parameters: {
        width_parameter_id: `param_${part.id}_x`,
        depth_parameter_id: `param_${part.id}_y`,
        height_parameter_id: `param_${part.id}_z`,
        primitive: part.primitive || "box",
      },
      source_component_ids: unique(part.source_component_ids),
      source_requirement_ids: unique(part.requirement_ids),
      description: "Architecture-linked base solid.",
    });
    features.push({
      id: transformId,
      name: "Assembly placement",
      type: "transform",
      body_id: bodyId,
      part_id: part.id,
      suppressed: false,
      parameters: {
        position: { ...(part.transform?.position || { x: 0, y: 0, z: 0 }) },
        rotation_deg: { ...(part.transform?.rotation || { x: 0, y: 0, z: 0 }) },
        parent_id: part.parent_id || "root_assembly",
        transform_space: part.transform_space || "world",
      },
      source_component_ids: unique(part.source_component_ids),
      source_requirement_ids: unique(part.requirement_ids),
      description: "Editable assembly occurrence transform.",
    });
    if (part.parent_id && part.parent_id !== "root_assembly") {
      joints.push({
        id: `joint_${part.parent_id}_${part.id}`,
        name: `${part.parent_id} to ${part.id}`,
        type: "rigid",
        parent_part_id: part.parent_id,
        child_part_id: part.id,
        origin: { ...(part.transform?.position || { x: 0, y: 0, z: 0 }) },
        axis: { x: 0, y: 0, z: 1 },
        limits: {},
        source: "prototype_parent",
      });
    }
  });
  return {
    version: CAD_MODEL_VERSION,
    units: "mm",
    kernel: "maverick_parametric_ir",
    design_mode: "parametric",
    parameters,
    sketches: [],
    bodies,
    features,
    joints,
    exports: { fusion360_python: true, openscad: true, maverick_cad_json: true, step: false, native_brep: false },
    capabilities: { named_parameters: true, feature_history: true, assembly_joints: true, typed_agent_patches: true, native_kernel: false },
    revision: 1,
    history: [],
  };
}

export function normalizeCadModel(raw, prototype = {}) {
  const derived = deriveCadModel(prototype);
  const source = asObject(raw);
  if (!Object.keys(source).length) return derived;
  const partIds = new Set(asArray(prototype.parts).map((part) => part?.id).filter(Boolean));
  const parameters = new Map(derived.parameters.map((item) => [item.id, item]));
  asArray(source.parameters).forEach((item, index) => {
    const target = asObject(item?.target);
    if (target.kind === "part_dimension" && (!partIds.has(target.part_id) || !["x", "y", "z"].includes(target.axis))) return;
    const id = cleanId(item?.id, `param_${index + 1}`);
    parameters.set(id, {
      ...item,
      id,
      name: String(item?.name || id),
      symbol: symbol(item?.symbol || item?.name || id),
      label: String(item?.label || item?.name || id),
      value: target.kind === "part_dimension" ? positive(item?.value, 1) : finite(item?.value),
      unit: String(item?.unit || "mm"),
      expression: String(item?.expression || ""),
      locked: Boolean(item?.locked),
      target,
      source_component_ids: unique(item?.source_component_ids),
      source_requirement_ids: unique(item?.source_requirement_ids),
      description: String(item?.description || ""),
    });
  });
  const bodies = new Map(derived.bodies.map((item) => [item.id, item]));
  asArray(source.bodies).forEach((item, index) => {
    if (!partIds.has(item?.part_id)) return;
    const id = cleanId(item?.id, `body_${item?.part_id || index + 1}`);
    bodies.set(id, {
      ...item,
      id,
      name: String(item?.name || id),
      part_id: item.part_id,
      component_id: String(item?.component_id || ""),
      material: String(item?.material || ""),
      feature_ids: unique(item?.feature_ids, 100),
      visible: item?.visible !== false,
      solid: item?.solid !== false,
    });
  });
  const bodyIds = new Set(bodies.keys());
  const features = new Map(derived.features.map((item) => [item.id, item]));
  asArray(source.features).forEach((item, index) => {
    if (!CAD_FEATURE_TYPES.includes(item?.type) || !bodyIds.has(item?.body_id) || !partIds.has(item?.part_id)) return;
    const id = cleanId(item?.id, `feature_${index + 1}`);
    features.set(id, {
      ...item,
      id,
      name: String(item?.name || item?.type?.replaceAll("_", " ") || id),
      type: item.type,
      body_id: item.body_id,
      part_id: item.part_id,
      suppressed: Boolean(item?.suppressed),
      parameters: asObject(item?.parameters),
      source_component_ids: unique(item?.source_component_ids),
      source_requirement_ids: unique(item?.source_requirement_ids),
      description: String(item?.description || ""),
    });
  });
  const featureIds = new Set(features.keys());
  const normalizedBodies = [...bodies.values()].map((body) => ({
    ...body,
    feature_ids: unique([
      ...body.feature_ids.filter((id) => featureIds.has(id)),
      ...[...features.values()].filter((feature) => feature.body_id === body.id).map((feature) => feature.id),
    ], 100),
  }));
  const joints = [];
  const jointIds = new Set();
  [...derived.joints, ...asArray(source.joints)].forEach((item, index) => {
    if (!item || !partIds.has(item.child_part_id) || (item.parent_part_id !== "root_assembly" && !partIds.has(item.parent_part_id))) return;
    const id = cleanId(item.id, `joint_${index + 1}`);
    if (jointIds.has(id)) return;
    jointIds.add(id);
    joints.push({ ...item, id, name: String(item.name || id), type: String(item.type || "rigid") });
  });
  return {
    version: CAD_MODEL_VERSION,
    units: "mm",
    kernel: "maverick_parametric_ir",
    design_mode: "parametric",
    parameters: [...parameters.values()].slice(0, 320),
    sketches: asArray(source.sketches).slice(0, 120),
    bodies: normalizedBodies.slice(0, 120),
    features: [...features.values()].slice(0, 480),
    joints: joints.slice(0, 160),
    exports: { ...derived.exports, ...asObject(source.exports), native_brep: false },
    capabilities: { ...derived.capabilities, ...asObject(source.capabilities), native_kernel: false },
    revision: Math.max(1, Math.round(finite(source.revision, 1))),
    history: asArray(source.history).slice(-40),
  };
}

export function validateCadModel(raw, prototype = {}) {
  const source = Object.keys(asObject(raw)).length ? asObject(raw) : deriveCadModel(prototype);
  const errors = [];
  const warnings = [];
  const advisories = [];
  const partIds = new Set(asArray(prototype.parts).map((part) => part?.id).filter(Boolean));
  if (Number(source.version) !== CAD_MODEL_VERSION) errors.push({ code: "CAD.UNSUPPORTED_VERSION" });
  if (source.units !== "mm") errors.push({ code: "CAD.INVALID_UNITS" });
  const ids = { parameters: new Set(), bodies: new Set(), features: new Set() };
  const symbols = new Set();
  asArray(source.parameters).forEach((item) => {
    if (!item?.id || ids.parameters.has(item.id)) errors.push({ code: "CAD.DUPLICATE_PARAMETER", parameter_id: item?.id });
    ids.parameters.add(item?.id);
    if (!item?.symbol || symbols.has(item.symbol)) errors.push({ code: "CAD.DUPLICATE_SYMBOL", parameter_id: item?.id });
    symbols.add(item?.symbol);
    if (!Number.isFinite(Number(item?.value))) errors.push({ code: "CAD.NONFINITE_PARAMETER", parameter_id: item?.id });
    if (item?.target?.kind === "part_dimension") {
      if (!partIds.has(item.target.part_id) || !["x", "y", "z"].includes(item.target.axis)) errors.push({ code: "CAD.INVALID_PARAMETER_TARGET", parameter_id: item?.id });
      else if (!(Number(item.value) > 0)) errors.push({ code: "CAD.NONPOSITIVE_DIMENSION", parameter_id: item?.id });
    }
  });
  asArray(source.bodies).forEach((body) => {
    if (!body?.id || ids.bodies.has(body.id)) errors.push({ code: "CAD.DUPLICATE_BODY", body_id: body?.id });
    ids.bodies.add(body?.id);
    if (!partIds.has(body?.part_id)) errors.push({ code: "CAD.MISSING_PART", body_id: body?.id });
  });
  asArray(source.features).forEach((feature) => {
    if (!feature?.id || ids.features.has(feature.id)) errors.push({ code: "CAD.DUPLICATE_FEATURE", feature_id: feature?.id });
    ids.features.add(feature?.id);
    if (!CAD_FEATURE_TYPES.includes(feature?.type)) errors.push({ code: "CAD.INVALID_FEATURE_TYPE", feature_id: feature?.id });
    if (!ids.bodies.has(feature?.body_id)) errors.push({ code: "CAD.MISSING_BODY", feature_id: feature?.id });
    if (!partIds.has(feature?.part_id)) errors.push({ code: "CAD.MISSING_FEATURE_PART", feature_id: feature?.id });
    if (["fillet", "chamfer", "shell", "loft", "sweep"].includes(feature?.type)) advisories.push({ code: "CAD.EXPORT_KERNEL_REVIEW", feature_id: feature?.id });
  });
  asArray(source.bodies).forEach((body) => {
    const missing = asArray(body?.feature_ids).filter((id) => !ids.features.has(id));
    if (missing.length) errors.push({ code: "CAD.BODY_FEATURE_MISSING", body_id: body?.id, feature_ids: missing });
  });
  asArray(source.joints).forEach((joint) => {
    const parent = joint?.parent_part_id || "root_assembly";
    if (!joint?.child_part_id || !partIds.has(joint.child_part_id) || (parent !== "root_assembly" && !partIds.has(parent))) errors.push({ code: "CAD.INVALID_JOINT_PART", joint_id: joint?.id });
  });
  if (!source?.capabilities?.native_kernel) advisories.push({ code: "CAD.NO_NATIVE_BREP_KERNEL", message: "Native B-Rep regeneration occurs after export." });
  return { valid: errors.length === 0, errors, warnings, advisories, counts: { errors: errors.length, warnings: warnings.length, advisories: advisories.length } };
}

export const cadParametersForPart = (model, partId) => asArray(model?.parameters).filter((item) => item?.target?.part_id === partId);
export const cadFeaturesForPart = (model, partId) => asArray(model?.features).filter((item) => item?.part_id === partId);
