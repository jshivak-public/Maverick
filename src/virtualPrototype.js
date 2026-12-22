import { deriveCadModel, normalizeCadModel, validateCadModel } from "./cadModel.js";
import { resolvePrototypeCategory, resolvePrototypeVisualModel } from "./prototypeVisualProfiles.js";

export const VIRTUAL_PROTOTYPE_VERSION = 1;
export const VIRTUAL_PROTOTYPE_UNITS = "mm";
export const VIRTUAL_PROTOTYPE_PRIMITIVES = Object.freeze([
  "box", "rounded_box", "cylinder", "board", "plate", "sphere",
  "capsule", "cone", "ring", "connector", "sensor", "drone_frame", "placeholder",
]);

const DEFAULT_DIMENSIONS = Object.freeze({
  structure: { x: 320, y: 220, z: 45 },
  enclosure: { x: 180, y: 120, z: 70 },
  plate: { x: 180, y: 120, z: 6 },
  wheel: { x: 80, y: 28, z: 80 },
  motor: { x: 70, y: 42, z: 42 },
  battery: { x: 150, y: 95, z: 90 },
  board: { x: 75, y: 50, z: 12 },
  sensor: { x: 45, y: 35, z: 28 },
  connector: { x: 28, y: 18, z: 16 },
  actuator: { x: 75, y: 45, z: 45 },
  placeholder: { x: 60, y: 42, z: 32 },
});

function asArray(value) {
  if (Array.isArray(value)) return value;
  if (value == null) return [];
  return [value];
}

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function finite(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function positive(value, fallback = 1) {
  const number = finite(value, fallback);
  return number > 0 ? number : fallback;
}

function cleanId(value, fallback = "item") {
  const token = String(value || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return token || fallback;
}

function uniqueStrings(value, limit = 40) {
  const output = [];
  const seen = new Set();
  asArray(value).forEach((item) => {
    const text = String(item || "").trim();
    if (!text || seen.has(text) || output.length >= limit) return;
    seen.add(text);
    output.push(text);
  });
  return output;
}

function normalizedDimensions(value, fallback = DEFAULT_DIMENSIONS.placeholder) {
  const source = asObject(value);
  return {
    x: positive(source.x ?? source.width ?? source.length, fallback.x),
    y: positive(source.y ?? source.depth ?? source.width, fallback.y),
    z: positive(source.z ?? source.height ?? source.thickness, fallback.z),
  };
}

function normalizedVector(value, fallback = { x: 0, y: 0, z: 0 }) {
  const source = asObject(value);
  return {
    x: finite(source.x, fallback.x),
    y: finite(source.y, fallback.y),
    z: finite(source.z, fallback.z),
  };
}


function rotateVector(point, rotation = {}) {
  let { x, y, z } = normalizedVector(point);
  const rx = finite(rotation.x) * Math.PI / 180;
  const ry = finite(rotation.y) * Math.PI / 180;
  const rz = finite(rotation.z) * Math.PI / 180;
  if (rx) {
    const c = Math.cos(rx); const s = Math.sin(rx);
    [y, z] = [y * c - z * s, y * s + z * c];
  }
  if (ry) {
    const c = Math.cos(ry); const s = Math.sin(ry);
    [x, z] = [x * c + z * s, -x * s + z * c];
  }
  if (rz) {
    const c = Math.cos(rz); const s = Math.sin(rz);
    [x, y] = [x * c - y * s, x * s + y * c];
  }
  return { x, y, z };
}

function explicitTransformSpace(part) {
  const value = String(part?.transform_space || part?.metadata?.transform_space || "").toLowerCase();
  return value === "local" || value === "world" ? value : "";
}

function inferLegacyTransformSpace(part, parent) {
  const explicit = explicitTransformSpace(part);
  if (explicit) return explicit;
  const local = normalizedVector(part?.transform?.position);
  const parentPosition = normalizedVector(parent?.transform?.position);
  const parentDimensions = normalizedDimensions(parent?.dimensions);
  const childDimensions = normalizedDimensions(part?.dimensions);
  const parentOffset = Math.hypot(parentPosition.x, parentPosition.y, parentPosition.z);
  const xyDistanceToParent = Math.hypot(local.x - parentPosition.x, local.y - parentPosition.y);
  const zDistanceToParent = Math.abs(local.z - parentPosition.z);
  const xyTolerance = Math.max(14, Math.max(parentDimensions.x, parentDimensions.y) * 0.85);
  const zTolerance = Math.max(14, parentDimensions.z + childDimensions.z);
  // Older model output occasionally supplied world coordinates while still setting parent_id.
  // A child centered on its parent's world position is almost certainly already world-space.
  if (parentOffset > 1 && xyDistanceToParent <= xyTolerance && zDistanceToParent <= zTolerance) return "world";
  return "local";
}

export function resolvePrototypeHierarchy(inputParts = []) {
  const parts = asArray(inputParts).filter(Boolean);
  const byId = new Map(parts.map((part) => [String(part.id || ""), part]));
  const resolved = new Map();
  const resolving = new Set();

  const resolvePart = (part) => {
    const id = String(part?.id || "");
    if (resolved.has(id)) return resolved.get(id);
    if (!id || resolving.has(id)) {
      const fallback = { ...part, transform_space: "world", transform: {
        ...part?.transform,
        position: normalizedVector(part?.transform?.position),
        rotation: normalizedVector(part?.transform?.rotation),
        scale: normalizedVector(part?.transform?.scale, { x: 1, y: 1, z: 1 }),
      } };
      if (id) resolved.set(id, fallback);
      return fallback;
    }

    resolving.add(id);
    const parentId = String(part?.parent_id || "root_assembly");
    const parent = parentId !== "root_assembly" ? byId.get(parentId) : null;
    const localTransform = {
      position: normalizedVector(part?.transform?.position),
      rotation: normalizedVector(part?.transform?.rotation),
      scale: normalizedVector(part?.transform?.scale, { x: 1, y: 1, z: 1 }),
    };
    let worldTransform = localTransform;
    let transformSpace = parent ? inferLegacyTransformSpace(part, resolvePart(parent)) : "world";

    if (parent && transformSpace === "local") {
      const worldParent = resolvePart(parent);
      const parentTransform = worldParent.transform || {};
      const parentScale = normalizedVector(parentTransform.scale, { x: 1, y: 1, z: 1 });
      const scaledLocalPosition = {
        x: localTransform.position.x * parentScale.x,
        y: localTransform.position.y * parentScale.y,
        z: localTransform.position.z * parentScale.z,
      };
      const rotatedLocalPosition = rotateVector(scaledLocalPosition, parentTransform.rotation);
      const parentPosition = normalizedVector(parentTransform.position);
      const parentRotation = normalizedVector(parentTransform.rotation);
      worldTransform = {
        position: {
          x: parentPosition.x + rotatedLocalPosition.x,
          y: parentPosition.y + rotatedLocalPosition.y,
          z: parentPosition.z + rotatedLocalPosition.z,
        },
        rotation: {
          x: parentRotation.x + localTransform.rotation.x,
          y: parentRotation.y + localTransform.rotation.y,
          z: parentRotation.z + localTransform.rotation.z,
        },
        scale: {
          x: parentScale.x * localTransform.scale.x,
          y: parentScale.y * localTransform.scale.y,
          z: parentScale.z * localTransform.scale.z,
        },
      };
    }

    const output = {
      ...part,
      transform_space: "world",
      local_transform: localTransform,
      resolved_parent_id: parent ? parentId : "root_assembly",
      transform: worldTransform,
    };
    resolving.delete(id);
    resolved.set(id, output);
    return output;
  };

  return parts.map(resolvePart);
}


function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function applyDroneRenderAudit(parts, frame, metadata) {
  const output = [...parts];
  const frameIndex = output.findIndex((part) => part?.id === frame?.id);
  const mountPositions = Array.isArray(metadata.motor_mount_positions) ? metadata.motor_mount_positions : [];
  if (frameIndex >= 0) output[frameIndex] = { ...frame, metadata };
  if (!mountPositions.length) return output;
  const frontY = Math.max(...mountPositions.map((mount) => finite(mount.y)));
  const rearY = Math.min(...mountPositions.map((mount) => finite(mount.y)));
  const leftX = Math.min(...mountPositions.map((mount) => finite(mount.x)));
  const rightX = Math.max(...mountPositions.map((mount) => finite(mount.x)));
  const dims = normalizedDimensions(frame?.dimensions, { x: 220, y: 220, z: 36 });
  const framePosition = normalizedVector(frame?.transform?.position);
  const frameRotation = frame?.transform?.rotation || {};
  const worldFromLocal = (local) => {
    const rotated = rotateVector(local, frameRotation);
    return { x: framePosition.x + rotated.x, y: framePosition.y + rotated.y, z: framePosition.z + rotated.z };
  };
  const cameraIndex = output.findIndex((part) => resolvePrototypeVisualModel(part) === "fpv_camera");
  if (cameraIndex >= 0) {
    const camera = output[cameraIndex];
    const local = inverseYawPoint(camera?.transform?.position, frame);
    const desired = { x: clamp(local.x, -18, 18), y: frontY * 0.72, z: Math.max(dims.z * 0.26, 14) };
    output[cameraIndex] = {
      ...camera,
      metadata: { ...(camera.metadata || {}), sensing_normal: "+Y", render_audited: true },
      transform: {
        ...(camera.transform || {}),
        position: worldFromLocal(desired),
        rotation: { ...(camera.transform?.rotation || {}), x: 18, y: 0, z: finite(frameRotation.z) },
      },
    };
    metadata.render_camera_mount_position = desired;
  }
  const antennaIndex = output.findIndex((part) => ["lollipop_antenna", "elrs_antenna"].includes(resolvePrototypeVisualModel(part)));
  if (antennaIndex >= 0) {
    const antenna = output[antennaIndex];
    const model = resolvePrototypeVisualModel(antenna);
    const desired = model === "lollipop_antenna"
      ? { x: 0, y: rearY * 0.84, z: Math.max(42, dims.z * 1.55) }
      : { x: rightX * 0.72, y: rearY * 0.55, z: Math.max(24, dims.z * 0.95) };
    output[antennaIndex] = {
      ...antenna,
      metadata: { ...(antenna.metadata || {}), render_audited: true },
      transform: {
        ...(antenna.transform || {}),
        position: worldFromLocal(desired),
        rotation: { ...(antenna.transform?.rotation || {}), x: model === "lollipop_antenna" ? 0 : 22, y: 0, z: finite(frameRotation.z) + (model === "elrs_antenna" ? 24 : 0) },
      },
    };
  }
  return output;
}

function inverseYawPoint(position = {}, parent = {}) {
  const parentPosition = normalizedVector(parent?.transform?.position);
  const yaw = -(finite(parent?.transform?.rotation?.z) * Math.PI) / 180;
  const dx = finite(position?.x) - parentPosition.x;
  const dy = finite(position?.y) - parentPosition.y;
  const cosine = Math.cos(yaw);
  const sine = Math.sin(yaw);
  return {
    x: dx * cosine - dy * sine,
    y: dx * sine + dy * cosine,
    z: finite(position?.z) - parentPosition.z,
  };
}

/**
 * Add renderer-only attachment datums derived from the already resolved model.
 * This never moves or creates a physical part; it makes frame arms, camera
 * plates, and battery support use the same authored centers as their real hosts.
 */
export function preparePrototypePartsForRendering(inputParts = []) {
  const parts = asArray(inputParts).filter(Boolean);
  const frameIndex = parts.findIndex((part) => String(part?.primitive || "").toLowerCase() === "drone_frame");
  if (frameIndex < 0) return parts;

  const frame = parts[frameIndex];
  const motors = parts.filter((part) => resolvePrototypeVisualModel(part) === "brushless_motor");
  const camera = parts.find((part) => resolvePrototypeVisualModel(part) === "fpv_camera");
  const battery = parts.find((part) => resolvePrototypeVisualModel(part) === "lipo_battery");
  if (!motors.length && !camera && !battery) return parts;

  const metadata = { ...(frame.metadata || {}) };
  if (motors.length >= 4) {
    const stationOrder = new Map([["front_right", 0], ["rear_right", 1], ["rear_left", 2], ["front_left", 3]]);
    const mountPositions = motors.slice(0, 4).map((motor) => {
      const local = inverseYawPoint(motor?.transform?.position, frame);
      const slot = String(motor?.metadata?.station || motor?.metadata?.mount_slot || motor?.id || "motor");
      return { slot, x: local.x, y: local.y };
    }).sort((a, b) => (stationOrder.get(a.slot) ?? 99) - (stationOrder.get(b.slot) ?? 99) || a.slot.localeCompare(b.slot));
    metadata.motor_mount_positions = mountPositions;
    metadata.motor_mount_source = "resolved_authored_motor_centers";
    let diagonal = 0;
    mountPositions.forEach((first, index) => mountPositions.slice(index + 1).forEach((second) => {
      diagonal = Math.max(diagonal, Math.hypot(first.x - second.x, first.y - second.y));
    }));
    if (diagonal > 0) {
      metadata.motor_diagonal_mm = finite(metadata.motor_diagonal_mm, diagonal);
      metadata.wheelbase_mm = finite(metadata.wheelbase_mm, diagonal);
    }
  }

  if (camera) metadata.camera_mount_position = inverseYawPoint(camera?.transform?.position, frame);
  if (battery) metadata.battery_mount_envelope = {
    position: inverseYawPoint(battery?.transform?.position, frame),
    dimensions: normalizedDimensions(battery?.dimensions),
  };

  return applyDroneRenderAudit(parts, frame, metadata);
}

function architectureLooksLikeMultirotor(architecture = {}) {
  const values = [architecture.title, architecture.summary];
  asArray(architecture.components).forEach((component) => {
    values.push(component?.label, component?.type, component?.role);
  });
  return /\b(?:fpv|quadcopter|multirotor|drone|aircraft)\b/i.test(values.filter(Boolean).join(" "));
}

function componentIsOffProductExternal(component = {}, material = {}) {
  if (component?.render_in_prototype === false) return true;
  const status = `${component?.selected_status || ""} ${component?.status || ""}`.toLowerCase();
  if (/\b(?:external|user[_ -]?supplied|off[_ -]?product)\b/.test(status)) return true;
  const identity = [
    component?.label, component?.type, component?.layer, component?.role, component?.description,
    material?.name, material?.category, material?.exact_part, material?.why, material?.notes,
  ].filter(Boolean).join(" ").toLowerCase();
  if (/\b(?:rover|vehicle|aircraft|product|chassis|frame)[ -]?mounted\b|\bonboard\b|\bon-vehicle\b/.test(identity)) return false;
  return /\b(?:setup laptop|user-owned laptop|external development|service-only|smoke stopper|battery charger|charging equipment|programmer|facility marker|apriltag marker|qr marker|handheld operator|operator handheld|external handheld|operator remote-control transmitter|operator remote control transmitter|pilot radio transmitter|ground station|ground monitor|external operator transmitter|external operator control|user-operated external device)\b/.test(identity);
}

export function categoryProfile(component = {}, material = {}) {
  const text = [
    component.label, component.type, component.layer, component.role, component.description,
    material.name, material.category, material.exact_part,
  ].join(" ").toLowerCase();
  if (/external tool|setup laptop|user-owned laptop|smoke stopper|charger|programmer/.test(text)) return { category: "external", primitive: "placeholder" };
  if (/\b(?:wheel|roller|pulley|tire)s?\b/.test(text)) return { category: "wheel", primitive: "cylinder" };
  if (/(motor|pump|linear actuator|solenoid|servo|actuator)/.test(text) && !/driver/.test(text)) return { category: "motor", primitive: "cylinder" };
  if (/(?:drone|quadcopter|fpv|5[ -]?inch).*(?:airframe|frame|chassis)|(?:airframe|frame|chassis).*(?:drone|quadcopter|fpv|5[ -]?inch)/.test(text)) return { category: "structure", primitive: "drone_frame" };
  if (/chassis|frame|platform|cargo tray|payload tray|deck|structure/.test(text)) return { category: "structure", primitive: /tray|deck|plate/.test(text) ? "plate" : "rounded_box" };
  if (/enclosure|housing|case|cabinet/.test(text)) return { category: "enclosure", primitive: "rounded_box" };
  if (/battery|power supply|transformer/.test(text)) return { category: "battery", primitive: "box" };
  if (/sensor|camera|lidar|receiver|emitter|microphone/.test(text)) return { category: "sensor", primitive: "sensor" };
  if (/connector|terminal|port|busbar|distribution/.test(text)) return { category: "connector", primitive: "connector" };
  if (/controller|computer|processor|mcu|pcb|board|driver|regulator|converter|esp32|raspberry/.test(text)) return { category: "board", primitive: "board" };
  if (/speaker|fan|rotor|propeller|impeller/.test(text)) return { category: "actuator", primitive: /fan|rotor|propeller|impeller/.test(text) ? "ring" : "cylinder" };
  if (/tank|reservoir/.test(text)) return { category: "structure", primitive: "capsule" };
  if (/switch|button|knob|display|interface/.test(text)) return { category: "connector", primitive: "connector" };
  return { category: "placeholder", primitive: "placeholder" };
}

function materialMap(architecture = {}) {
  return new Map(asArray(architecture.materials).filter(Boolean).map((item) => [String(item.id || ""), item]));
}

function systemNodeMap(architecture = {}) {
  const output = new Map();
  asArray(architecture?.system_map?.nodes).forEach((node) => {
    asArray(node?.related_component_ids).forEach((componentId) => {
      const key = String(componentId || "");
      if (!key) return;
      output.set(key, [...(output.get(key) || []), String(node.id || "")].filter(Boolean));
    });
  });
  return output;
}

function estimatedMass(category) {
  return ({ structure: 2, enclosure: 0.45, wheel: 0.45, motor: 1.25, battery: 3.8, board: 0.12, sensor: 0.08, connector: 0.04, actuator: 0.4 })[category] ?? null;
}

function makePart(component, material, nodes, index, quantity) {
  const profile = categoryProfile(component, material);
  const dimensions = normalizedDimensions(component.prototype_dimensions || component.dimensions, DEFAULT_DIMENSIONS[profile.category] || DEFAULT_DIMENSIONS.placeholder);
  const suffix = quantity > 1 ? `_${index + 1}` : "";
  return {
    id: cleanId(`prototype_${component.id}${suffix}`, `prototype_part_${index + 1}`),
    source_node_ids: nodes,
    source_component_ids: [String(component.id)],
    source_material_ids: component.part_id ? [String(component.part_id)] : [],
    name: `${component.label || material.name || component.id}${quantity > 1 ? ` ${index + 1}` : ""}`,
    category: profile.category,
    primitive: VIRTUAL_PROTOTYPE_PRIMITIVES.includes(component.prototype_primitive) ? component.prototype_primitive : profile.primitive,
    parent_id: "root_assembly",
    transform: {
      position: { x: 0, y: 0, z: dimensions.z / 2 },
      rotation: { x: 0, y: 0, z: 0 },
      scale: { x: 1, y: 1, z: 1 },
    },
    dimensions,
    dimension_source: "estimated",
    estimated_mass_kg: estimatedMass(profile.category),
    mass_source: estimatedMass(profile.category) == null ? "unknown" : "estimated",
    placement_mode: "estimated",
    confidence: 0.45,
    selectable: true,
    visible: true,
    metadata: {
      role: component.role || component.description || "",
      type: component.type || "",
      layer: component.layer || "",
      verification_status: component.verification_status || "unverified",
      quantity,
      instance_index: index,
    },
    requirement_ids: uniqueStrings(component.requirement_ids),
    assumptions: ["Exact dimensions, mass, and placement require selected-part physical data."],
    verification_status: component.verification_status || "unverified",
  };
}

function setPosition(part, x, y, z, rotation = null) {
  part.transform.position = { x, y, z };
  if (rotation) part.transform.rotation = rotation;
}

export function layoutPrototypeParts(inputParts = []) {
  const priority = { structure: 0, enclosure: 1, battery: 2, motor: 3, wheel: 4, board: 5, sensor: 6, connector: 7, actuator: 7, placeholder: 8 };
  const parts = inputParts.map((part) => ({ ...part, transform: { ...part.transform, position: { ...part.transform.position }, rotation: { ...part.transform.rotation }, scale: { ...part.transform.scale } } }));
  const ordered = [...parts].sort((a, b) => (priority[a.category] ?? 9) - (priority[b.category] ?? 9) || a.id.localeCompare(b.id));
  const body = ordered.find((part) => ["structure", "enclosure"].includes(part.category)) || ordered[0];
  if (!body) return [];
  const bd = body.dimensions;
  setPosition(body, 0, 0, bd.z / 2);
  body.placement_mode = "primary_body";
  const counters = {};
  ordered.forEach((part) => {
    if (part === body) return;
    const category = part.category || "placeholder";
    const index = counters[category] || 0;
    counters[category] = index + 1;
    const d = part.dimensions;
    let x = 0;
    let y = 0;
    let z = bd.z + d.z / 2 + 8;
    let rotation = { x: 0, y: 0, z: 0 };
    if (category === "wheel") {
      const side = index % 2 === 0 ? -1 : 1;
      const row = Math.floor(index / 2);
      x = side * (bd.x / 2 + d.y / 2 + 5);
      y = (row - 0.5) * Math.min(bd.y * 0.42, 95);
      z = Math.max(d.z / 2, bd.z * 0.45);
      rotation = { x: 90, y: 0, z: 0 };
    } else if (category === "motor") {
      const side = index % 2 === 0 ? -1 : 1;
      x = side * Math.max(25, bd.x / 2 - d.x / 2 - 12);
      y = (Math.floor(index / 2) - 0.5) * Math.min(bd.y * 0.35, 75);
      z = bd.z + d.z / 2 + 4;
      rotation = { x: 0, y: 90, z: 0 };
    } else if (category === "battery") {
      x = -bd.x * 0.18 + (index % 2) * (d.x + 12);
      y = bd.y * 0.08;
    } else if (["board", "connector"].includes(category)) {
      x = ((index % 3) - 1) * Math.min(90, bd.x / 3.2);
      y = -bd.y * 0.18 + Math.floor(index / 3) * 65;
      z = bd.z + d.z / 2 + 12;
    } else if (category === "sensor") {
      x = ((index % 3) - 1) * Math.min(95, bd.x / 3);
      y = bd.y / 2 - d.y / 2 - 8 - Math.floor(index / 3) * (d.y + 10);
      z = bd.z + d.z / 2 + 28;
    } else if (["structure", "enclosure"].includes(category)) {
      z = bd.z + d.z / 2 + 14 + index * 8;
    } else {
      const angle = (index % 8) * Math.PI / 4;
      const ring = Math.floor(index / 8) + 1;
      x = Math.cos(angle) * (bd.x / 2 + 45 * ring);
      y = Math.sin(angle) * (bd.y / 2 + 35 * ring);
    }
    setPosition(part, x, y, z, rotation);
  });
  return ordered.sort((a, b) => a.id.localeCompare(b.id));
}

export function prototypeBounds(parts = [], regions = []) {
  const worldParts = resolvePrototypeHierarchy(parts);
  const items = [...worldParts, ...regions].filter((item) => item?.visible !== false);
  if (!items.length) return { dimensions: { x: 0, y: 0, z: 0 }, min: { x: 0, y: 0, z: 0 }, max: { x: 0, y: 0, z: 0 } };
  const min = { x: Infinity, y: Infinity, z: Infinity };
  const max = { x: -Infinity, y: -Infinity, z: -Infinity };
  items.forEach((item) => {
    const p = normalizedVector(item?.transform?.position);
    const d = normalizedDimensions(item?.dimensions);
    ["x", "y", "z"].forEach((axis) => {
      min[axis] = Math.min(min[axis], p[axis] - d[axis] / 2);
      max[axis] = Math.max(max[axis], p[axis] + d[axis] / 2);
    });
  });
  return {
    dimensions: Object.fromEntries(["x", "y", "z"].map((axis) => [axis, max[axis] - min[axis]])),
    min,
    max,
  };
}

export function prototypeMassEstimate(parts = []) {
  const worldParts = resolvePrototypeHierarchy(parts);
  let known = 0;
  let estimated = 0;
  let missing = 0;
  let used = 0;
  const weighted = { x: 0, y: 0, z: 0 };
  worldParts.forEach((part) => {
    const mass = Number(part?.estimated_mass_kg);
    if (!Number.isFinite(mass) || mass < 0) {
      missing += 1;
      return;
    }
    if (["explicit", "datasheet", "text"].includes(part.mass_source)) known += mass;
    else estimated += mass;
    const p = normalizedVector(part?.transform?.position);
    ["x", "y", "z"].forEach((axis) => { weighted[axis] += p[axis] * mass; });
    used += 1;
  });
  const total = known + estimated;
  return {
    known_mass_kg: known,
    estimated_mass_kg: estimated,
    total_mass_kg: total || null,
    missing_mass_parts: missing,
    parts_included: used,
    completeness: used / Math.max(1, worldParts.length),
    center_of_gravity_mm: total ? Object.fromEntries(["x", "y", "z"].map((axis) => [axis, weighted[axis] / total])) : null,
    center_of_gravity_status: missing ? "partial" : "estimated",
  };
}

function functionalRegions(architecture, parts) {
  const body = parts.find((part) => part.placement_mode === "primary_body") || parts[0];
  const bd = body?.dimensions || DEFAULT_DIMENSIONS.structure;
  const regions = [];
  asArray(architecture?.system_map?.nodes).forEach((node) => {
    const text = `${node?.label || ""} ${node?.summary || ""} ${node?.kind || ""}`.toLowerCase();
    let kind = "";
    if (/payload|cargo|storage/.test(text)) kind = "payload_area";
    else if (/sense|sensor|obstacle|scan|camera/.test(text)) kind = "sensing_volume";
    else if (/working area|working envelope|workspace/.test(text)) kind = "working_envelope";
    if (!kind || regions.some((region) => region.kind === kind)) return;
    const dimensions = kind === "payload_area"
      ? { x: bd.x * 0.68, y: bd.y * 0.66, z: Math.max(60, bd.z * 1.4) }
      : { x: bd.x * 1.4, y: bd.y * 0.9, z: Math.max(80, bd.z * 1.5) };
    const position = kind === "payload_area"
      ? { x: 0, y: 0, z: bd.z + dimensions.z / 2 + 10 }
      : { x: 0, y: bd.y / 2 + dimensions.y / 2, z: bd.z + dimensions.z / 2 };
    regions.push({
      id: cleanId(`prototype_region_${node.id}`, `prototype_region_${regions.length + 1}`),
      label: node.label || kind.replaceAll("_", " "),
      kind,
      source_node_ids: [String(node.id || "")].filter(Boolean),
      source_requirement_ids: uniqueStrings(node.requirement_ids),
      transform: { position, rotation: { x: 0, y: 0, z: 0 } },
      dimensions,
      visible: true,
      confidence: 0.5,
      assumptions: ["Functional-region bounds are illustrative and require physical validation."],
    });
  });
  return regions.slice(0, 12);
}

export function deriveVirtualPrototype(architecture = {}) {
  const materials = materialMap(architecture);
  const nodes = systemNodeMap(architecture);
  const parts = [];
  const allowDetachedGroundContext = architectureLooksLikeMultirotor(architecture);
  asArray(architecture.components).forEach((component) => {
    if (!component?.id || component.internal_subcomponent || component.render_in_prototype === false) return;
    const material = materials.get(String(component.part_id || "")) || {};
    const profile = categoryProfile(component, material);
    if ((!allowDetachedGroundContext && componentIsOffProductExternal(component, material))
      || profile.category === "external"
      || /software module|firmware|requirement/i.test(`${component.type || ""} ${component.layer || ""}`)) return;
    const quantity = Math.max(1, Math.min(8, Math.round(finite(component.quantity, 1))));
    for (let index = 0; index < quantity && parts.length < 40; index += 1) {
      parts.push(makePart(component, material, nodes.get(String(component.id)) || [], index, quantity));
    }
  });
  const laidOut = layoutPrototypeParts(parts);
  const regions = functionalRegions(architecture, laidOut);
  const bounds = prototypeBounds(laidOut, regions);
  const mass = prototypeMassEstimate(laidOut);
  const output = {
    version: 1,
    units: "mm",
    assembly: {
      id: "root_assembly",
      name: architecture.title || "Product assembly",
      dimensions: bounds.dimensions,
      estimated_mass_kg: mass.total_mass_kg,
      source: "derived",
    },
    parts: laidOut,
    functional_regions: regions,
    estimates: {
      overall_dimensions_mm: bounds.dimensions,
      bounds,
      mass,
      estimated_center_of_gravity_mm: mass.center_of_gravity_mm,
      center_of_gravity_status: mass.center_of_gravity_status,
      energy: { battery_energy_wh: null, estimated_load_w: null, estimated_runtime_hours: null, status: "insufficient_data", assumptions: [] },
      clearances: [],
    },
    assumptions: uniqueStrings(laidOut.flatMap((part) => part.assumptions), 20),
    verification_items: laidOut.slice(0, 20).map((part) => ({
      id: `verify_${part.id}`,
      part_ids: [part.id],
      title: `Confirm physical data for ${part.name}`,
      status: "requires_review",
      reason: "Dimensions, mass, or placement are estimated from the architecture.",
    })),
    completeness: {
      status: laidOut.length ? "estimated" : "empty",
      rendered_part_count: laidOut.length,
      source_component_count: asArray(architecture.components).length,
      confidence: laidOut.length ? laidOut.reduce((sum, part) => sum + finite(part.confidence, 0.45), 0) / laidOut.length : 0,
    },
  };
  output.cad_model = deriveCadModel(output);
  return output;
}

function normalizePart(item, index, architectureIds, systemNodeIds) {
  const rawCategory = cleanId(item.category, "placeholder");
  const category = cleanId(resolvePrototypeCategory(item), rawCategory);
  const dimensions = normalizedDimensions(item.dimensions, DEFAULT_DIMENSIONS[category] || DEFAULT_DIMENSIONS.placeholder);
  const requestedPrimitive = String(item.primitive || "").toLowerCase();
  const primitive = category === "wheel" || category === "motor"
    ? "cylinder"
    : VIRTUAL_PROTOTYPE_PRIMITIVES.includes(requestedPrimitive) ? requestedPrimitive : "placeholder";
  const metadata = asObject(item.metadata);
  return {
    ...item,
    id: cleanId(item.id, `prototype_part_${index + 1}`),
    name: String(item.name || item.label || item.id || `Part ${index + 1}`),
    category,
    primitive,
    parent_id: String(item.parent_id || "root_assembly"),
    transform_space: ["local", "world"].includes(String(item.transform_space || item?.metadata?.transform_space || "").toLowerCase())
      ? String(item.transform_space || item?.metadata?.transform_space).toLowerCase()
      : (String(item.parent_id || "root_assembly") === "root_assembly" ? "world" : "auto"),
    source_component_ids: uniqueStrings(item.source_component_ids).filter((id) => !architectureIds.size || architectureIds.has(id)),
    source_node_ids: uniqueStrings(item.source_node_ids).filter((id) => !systemNodeIds.size || systemNodeIds.has(id)),
    source_material_ids: uniqueStrings(item.source_material_ids),
    transform: {
      position: normalizedVector(item?.transform?.position, { x: 0, y: 0, z: dimensions.z / 2 }),
      rotation: normalizedVector(item?.transform?.rotation),
      scale: normalizedVector(item?.transform?.scale, { x: 1, y: 1, z: 1 }),
    },
    dimensions,
    estimated_mass_kg: item.estimated_mass_kg == null ? null : Math.max(0, finite(item.estimated_mass_kg)),
    placement_mode: item.placement_mode || "estimated",
    confidence: Math.max(0, Math.min(1, finite(item.confidence, 0.55))),
    selectable: item.selectable !== false,
    visible: item.visible !== false,
    metadata: {
      ...metadata,
      ...(rawCategory !== category ? { source_category: rawCategory, category_normalized: true } : {}),
      ...(category === "wheel" && !metadata.visual_profile ? { visual_profile: "drive_wheel" } : {}),
    },
    requirement_ids: uniqueStrings(item.requirement_ids),
    assumptions: uniqueStrings(item.assumptions, 8),
    verification_status: item.verification_status || item?.metadata?.verification_status || "unverified",
  };
}


function repairMultirotorRenderParts(inputParts = [], architecture = {}) {
  const source = Array.isArray(inputParts) ? inputParts.map((part) => ({
    ...part,
    metadata: { ...asObject(part?.metadata) },
    transform: {
      ...asObject(part?.transform),
      position: { ...normalizedVector(part?.transform?.position) },
      rotation: { ...normalizedVector(part?.transform?.rotation) },
      scale: { ...normalizedVector(part?.transform?.scale, { x: 1, y: 1, z: 1 }) },
    },
  })) : [];
  const assemblyIdentity = `${architecture?.title || ""} ${architecture?.summary || ""} ${source.map((part) => `${part?.id || ""} ${part?.name || ""}`).join(" ")}`.toLowerCase();
  if (!architectureLooksLikeMultirotor(architecture) && !/\b(?:fpv|quadcopter|multirotor|drone)\b/.test(assemblyIdentity)) return source;

  const directIdentity = (part) => [
    part?.id,
    part?.name,
    part?.metadata?.type,
    part?.metadata?.role,
    part?.metadata?.material_name,
    part?.metadata?.exact_part,
  ].filter(Boolean).join(" ").toLowerCase();
  const visualIdentity = (part) => `${directIdentity(part)} ${part?.primitive || ""} ${part?.metadata?.visual_profile || ""} ${part?.metadata?.model_key || ""}`.toLowerCase();
  const frameIndices = source.map((part, index) => ({ part, index })).filter(({ part }) => /drone_frame|aos_5_v5_frame/.test(visualIdentity(part)) || part?.primitive === "drone_frame");
  let primaryFrameIndex = frameIndices.find(({ part }) => /\b(?:frame|airframe|chassis)\b/.test(directIdentity(part)) && !/\b(?:propeller|prop|rotor|motor)\b/.test(directIdentity(part)))?.index;
  if (!Number.isInteger(primaryFrameIndex)) primaryFrameIndex = frameIndices[0]?.index;

  frameIndices.forEach(({ part, index }) => {
    if (index === primaryFrameIndex) return;
    const identity = directIdentity(part);
    if (/\b(?:propeller|prop|rotor|tri[ -]?blade)\b/.test(identity)) {
      source[index] = {
        ...part,
        category: "actuator",
        primitive: "ring",
        dimensions: normalizedDimensions(part?.dimensions, { x: 127, y: 127, z: 5 }),
        metadata: {
          ...part.metadata,
          visual_profile: "fpv_tri_blade_propeller",
          model_key: "fpv_tri_blade_propeller",
          duplicate_frame_reclassified: true,
        },
      };
    } else if (/\b(?:brushless|22(?:0)?7|23(?:0)?6|motor)\b/.test(identity) && !/driver/.test(identity)) {
      source[index] = {
        ...part,
        category: "motor",
        primitive: "cylinder",
        dimensions: normalizedDimensions(part?.dimensions, { x: 28, y: 28, z: 17 }),
        metadata: {
          ...part.metadata,
          visual_profile: "fpv_brushless_motor",
          model_key: "fpv_brushless_motor",
          duplicate_frame_reclassified: true,
        },
      };
    } else {
      source[index] = {
        ...part,
        visible: false,
        selectable: false,
        metadata: { ...part.metadata, duplicate_frame_suppressed: true },
      };
    }
  });

  const motors = source.filter((part) => part?.visible !== false && (/fpv_brushless_motor|brushless_motor/.test(visualIdentity(part)) || (part?.category === "motor" && !/driver/.test(directIdentity(part))))).slice(0, 4);
  let propellers = source.filter((part) => part?.visible !== false && (/fpv_tri_blade_propeller|tri_blade_propeller/.test(visualIdentity(part)) || /\b(?:propeller|prop|rotor|tri[ -]?blade)\b/.test(directIdentity(part)))).slice(0, 4);
  const usedIds = new Set(source.map((part) => String(part?.id || "")));

  while (motors.length >= 4 && propellers.length < 4) {
    const index = propellers.length;
    const motor = motors[index];
    let id = cleanId(`prototype_propeller_${index + 1}`, `prototype_propeller_${index + 1}`);
    while (usedIds.has(id)) id = `${id}_generated`;
    usedIds.add(id);
    const propeller = {
      id,
      name: `Propeller ${index + 1}`,
      category: "actuator",
      primitive: "ring",
      parent_id: motor.id,
      transform_space: "local",
      source_component_ids: uniqueStrings(motor.source_component_ids),
      source_node_ids: uniqueStrings(motor.source_node_ids),
      source_material_ids: [],
      transform: {
        position: { x: 0, y: 0, z: Math.max(12, finite(motor?.dimensions?.z, 17) / 2 + 5) },
        rotation: { x: 0, y: 0, z: 0 },
        scale: { x: 1, y: 1, z: 1 },
      },
      dimensions: { x: 127, y: 127, z: 5 },
      estimated_mass_kg: null,
      placement_mode: "multirotor_topology_repair",
      confidence: 0.78,
      selectable: true,
      visible: true,
      metadata: {
        visual_profile: "fpv_tri_blade_propeller",
        model_key: "fpv_tri_blade_propeller",
        blade_count: 3,
        shaft_mounted: true,
        generated_for_missing_rotor: true,
      },
      requirement_ids: [],
      assumptions: ["Propeller geometry was reconstructed from the four-motor multirotor topology."],
      verification_status: "unverified",
    };
    source.push(propeller);
    propellers.push(propeller);
  }

  propellers.slice(0, 4).forEach((propeller, index) => {
    const motor = motors[index];
    if (!motor) return;
    propeller.parent_id = motor.id;
    propeller.transform_space = "local";
    propeller.transform = {
      ...propeller.transform,
      position: {
        x: 0,
        y: 0,
        z: finite(motor?.dimensions?.z, 17) / 2 + finite(propeller?.dimensions?.z, 5) / 2 + 1.5,
      },
      rotation: { x: 0, y: 0, z: 0 },
      scale: { x: 1, y: 1, z: 1 },
    };
    propeller.category = "actuator";
    propeller.primitive = "ring";
    propeller.metadata = {
      ...propeller.metadata,
      visual_profile: "fpv_tri_blade_propeller",
      model_key: "fpv_tri_blade_propeller",
      blade_count: 3,
      shaft_mounted: true,
    };
  });

  return source;
}

export function normalizeVirtualPrototype(raw, architecture = {}, { deriveFallback = true } = {}) {
  const source = asObject(raw);
  const architectureComponents = asArray(architecture.components).filter(Boolean);
  const architectureIds = new Set(architectureComponents.map((item) => String(item?.id || "")).filter(Boolean));
  const materials = materialMap(architecture);
  const allowDetachedGroundContext = architectureLooksLikeMultirotor(architecture);
  const offProductIds = new Set(architectureComponents.filter((component) => {
    const material = materials.get(String(component?.part_id || "")) || {};
    return !allowDetachedGroundContext && componentIsOffProductExternal(component, material);
  }).map((component) => String(component.id)));
  const systemNodeIds = new Set(asArray(architecture?.system_map?.nodes).map((item) => String(item?.id || "")).filter(Boolean));
  const seen = new Set();
  let parts = asArray(source.parts).slice(0, 80).map((item, index) => normalizePart(asObject(item), index, architectureIds, systemNodeIds)).filter((part) => {
    if (seen.has(part.id)) return false;
    const sourceIds = uniqueStrings(part.source_component_ids);
    if (sourceIds.length && sourceIds.every((id) => offProductIds.has(id))) return false;
    if (!sourceIds.length && !allowDetachedGroundContext && componentIsOffProductExternal({
      label: part.name, type: part.category, role: part?.metadata?.role, description: part?.metadata?.description,
    })) return false;
    seen.add(part.id);
    return true;
  }).slice(0, 40);
  parts = repairMultirotorRenderParts(parts, architecture).slice(0, 44);
  if (!parts.length) {
    if (deriveFallback) return deriveVirtualPrototype(architecture);
    return {
      version: VIRTUAL_PROTOTYPE_VERSION,
      units: VIRTUAL_PROTOTYPE_UNITS,
      assembly: { id: "root_assembly", name: architecture.title || "Product assembly", dimensions: { x: 0, y: 0, z: 0 }, estimated_mass_kg: null, source: "empty" },
      parts: [],
      functional_regions: [],
      estimates: { overall_dimensions_mm: { x: 0, y: 0, z: 0 }, mass: {}, energy: { status: "not_generated" }, clearances: [] },
      assumptions: [],
      verification_items: [],
      completeness: { status: "not_generated", rendered_part_count: 0, source_component_count: asArray(architecture.components).length, confidence: 0 },
      cad_model: deriveCadModel({ parts: [] }),
    };
  }
  // Existing schema positions are authoritative. Derivation performs fallback
  // layout, but loading or synchronizing a prototype must preserve its stable
  // model-authored and previously generated coordinates.
  const laidOut = parts;
  const regions = asArray(source.functional_regions).slice(0, 12).map((item, index) => {
    const dimensions = normalizedDimensions(item?.dimensions);
    return {
      ...item,
      id: cleanId(item?.id, `prototype_region_${index + 1}`),
      label: String(item?.label || `Functional region ${index + 1}`),
      kind: cleanId(item?.kind, "functional_region"),
      source_node_ids: uniqueStrings(item?.source_node_ids),
      source_requirement_ids: uniqueStrings(item?.source_requirement_ids),
      transform: { position: normalizedVector(item?.transform?.position), rotation: normalizedVector(item?.transform?.rotation) },
      dimensions,
      visible: item?.visible !== false,
      confidence: Math.max(0, Math.min(1, finite(item?.confidence, 0.5))),
      metadata: asObject(item?.metadata),
      verification_status: String(item?.verification_status || "unverified"),
      assumptions: uniqueStrings(item?.assumptions, 8),
    };
  });
  const bounds = prototypeBounds(laidOut, regions);
  const mass = prototypeMassEstimate(laidOut);
  const output = {
    version: 1,
    units: "mm",
    assembly: {
      id: "root_assembly",
      name: source?.assembly?.name || architecture.title || "Product assembly",
      dimensions: bounds.dimensions,
      estimated_mass_kg: mass.total_mass_kg,
      source: source?.assembly?.source || "normalized",
    },
    parts: laidOut,
    functional_regions: regions,
    estimates: {
      ...asObject(source.estimates),
      overall_dimensions_mm: bounds.dimensions,
      bounds,
      mass,
      estimated_center_of_gravity_mm: mass.center_of_gravity_mm,
      center_of_gravity_status: mass.center_of_gravity_status,
      energy: asObject(source?.estimates?.energy),
      clearances: asArray(source?.estimates?.clearances),
    },
    assumptions: uniqueStrings(source.assumptions, 20),
    verification_items: asArray(source.verification_items).slice(0, 20),
    completeness: {
      ...asObject(source.completeness),
      rendered_part_count: laidOut.length,
      confidence: laidOut.length ? laidOut.reduce((sum, part) => sum + part.confidence, 0) / laidOut.length : 0,
    },
  };
  output.cad_model = normalizeCadModel(source.cad_model, output);
  return output;
}

export function validateVirtualPrototype(prototype, architecture = {}) {
  const source = asObject(prototype);
  const errors = [];
  const warnings = [];
  const advisories = [];
  if (Number(source.version) !== 1) errors.push({ code: "PROTOTYPE.UNSUPPORTED_VERSION", message: "Unsupported Virtual Prototype version." });
  if (source.units !== "mm") errors.push({ code: "PROTOTYPE.INVALID_UNITS", message: "Virtual Prototype units must be mm." });
  const ids = new Set();
  const architectureIds = new Set(asArray(architecture.components).map((item) => String(item?.id || "")).filter(Boolean));
  asArray(source.parts).forEach((part) => {
    if (!part?.id) errors.push({ code: "PROTOTYPE.MISSING_PART_ID", message: "A prototype part has no ID." });
    else if (ids.has(part.id)) errors.push({ code: "PROTOTYPE.DUPLICATE_PART_ID", part_id: part.id, message: `Duplicate part ID ${part.id}.` });
    else ids.add(part.id);
    if (!VIRTUAL_PROTOTYPE_PRIMITIVES.includes(part?.primitive)) errors.push({ code: "PROTOTYPE.INVALID_PRIMITIVE", part_id: part?.id });
    ["x", "y", "z"].forEach((axis) => {
      if (!(Number(part?.dimensions?.[axis]) > 0)) errors.push({ code: "PROTOTYPE.INVALID_DIMENSION", part_id: part?.id, axis });
      ["position", "rotation", "scale"].forEach((group) => {
        if (!Number.isFinite(Number(part?.transform?.[group]?.[axis]))) errors.push({ code: "PROTOTYPE.INVALID_TRANSFORM", part_id: part?.id, path: `${group}.${axis}` });
      });
    });
    const missing = uniqueStrings(part?.source_component_ids).filter((id) => architectureIds.size && !architectureIds.has(id));
    if (missing.length) warnings.push({ code: "PROTOTYPE.MISSING_SOURCE_REFERENCE", part_id: part?.id, ids: missing });
    if (["estimated", "unresolved"].includes(part?.placement_mode)) advisories.push({ code: "PROTOTYPE.ESTIMATED_PLACEMENT", part_id: part?.id });
  });
  if (asArray(source.parts).length) {
    const cadValidation = validateCadModel(source.cad_model || deriveCadModel(source), source);
    errors.push(...cadValidation.errors);
    warnings.push(...cadValidation.warnings);
    advisories.push(...cadValidation.advisories);
  }
  return { valid: errors.length === 0, errors, warnings, advisories, counts: { errors: errors.length, warnings: warnings.length, advisories: advisories.length } };
}

export function mergePrototypeWithOverrides(prototype, overrides = {}) {
  const hidden = new Set(asArray(overrides.hiddenPartIds));
  const placements = asObject(overrides.placementOverrides);
  return {
    ...prototype,
    parts: asArray(prototype?.parts).map((part) => {
      const placement = asObject(placements[part.id]);
      return {
        ...part,
        visible: hidden.has(part.id) ? false : part.visible !== false,
        transform: {
          ...part.transform,
          position: placement.position ? normalizedVector(placement.position, part.transform.position) : part.transform.position,
          rotation: placement.rotation ? normalizedVector(placement.rotation, part.transform.rotation) : part.transform.rotation,
        },
      };
    }),
  };
}

export function prototypeSceneProfile(prototype = {}) {
  const parts = asArray(prototype?.parts).filter(Boolean);
  if (!parts.length) return null;
  const assemblyText = String(prototype?.assembly?.name || "").toLowerCase();
  const partText = parts.map((part) => `${part?.id || ""} ${part?.name || ""} ${part?.category || ""}`).join(" ").toLowerCase();
  const motorCount = parts.filter((part) => /\bmotor\b/.test(`${part?.id || ""} ${part?.name || ""}`.toLowerCase())).length;
  const propellerCount = parts.filter((part) => /propeller|rotor/.test(`${part?.id || ""} ${part?.name || ""}`.toLowerCase())).length;
  const hasDroneIdentity = /fpv|quadcopter|drone|5[ -]?inch/.test(`${assemblyText} ${partText}`);
  if (!hasDroneIdentity || motorCount < 4 || propellerCount < 4) return null;

  const groundPattern = /ground[ _-]?(?:monitor|station|antenna)|monitor(?:[ _-]battery|[ _-]antenna)?|pilot[ _-]?(?:elrs[ _-]?)?radio|radio[ _-]transmitter|transmitter[ _-]battery|boxer|lcd5802|diversity[ _-]monitor/;
  const groundPartIds = uniqueStrings(parts.filter((part) => {
    const text = `${part?.id || ""} ${part?.name || ""} ${part?.category || ""}`.toLowerCase();
    return part?.category === "ground_equipment" || groundPattern.test(text);
  }).map((part) => part.id), 80);
  const groundSet = new Set(groundPartIds);
  const aircraftPartIds = uniqueStrings(parts.filter((part) => !groundSet.has(part.id)).map((part) => part.id), 80);
  const voltage = /\b6s\b/.test(assemblyText) ? "6S " : /\b4s\b/.test(assemblyText) ? "4S " : "";
  return {
    id: "fpv_drone",
    label: `${voltage}5-inch FPV Drone`,
    description: "Aircraft assembly and detached ground station are separated into focused design views.",
    aircraftPartIds,
    groundPartIds,
    allPartIds: uniqueStrings(parts.map((part) => part.id), 80),
  };
}

export function fittedPrototypeCamera(prototype = {}, currentCamera = {}, options = {}) {
  const hiddenPartIds = new Set(uniqueStrings(options.hiddenPartIds));
  const visibleParts = asArray(prototype?.parts)
    .filter((part) => part && part.visible !== false && !hiddenPartIds.has(String(part.id || "")))
    .map((part) => ({ ...part, visible: true }));
  const visibleRegions = options.includeRegions === true
    ? asArray(prototype?.functional_regions).filter((region) => region?.visible !== false)
    : [];
  const fallback = defaultPrototypeViewState({ camera: currentCamera }).camera;
  if (!visibleParts.length && !visibleRegions.length) return fallback;

  const bounds = prototypeBounds(visibleParts, visibleRegions);
  const extent = Math.max(bounds.dimensions.x, bounds.dimensions.y, bounds.dimensions.z, 200);
  const distanceFactor = positive(options.distanceFactor, 1.66);
  const minimumDistance = positive(options.minimumDistance, 280);
  const maximumDistance = positive(options.maximumDistance, 4200);
  const distance = Math.min(maximumDistance, Math.max(minimumDistance, extent * distanceFactor));
  const resetOrientation = options.resetOrientation === true;

  return {
    yaw: resetOrientation ? -0.82 : finite(currentCamera?.yaw, fallback.yaw),
    pitch: resetOrientation ? 0.58 : finite(currentCamera?.pitch, fallback.pitch),
    distance,
    target: {
      x: (bounds.min.x + bounds.max.x) / 2,
      y: (bounds.min.y + bounds.max.y) / 2,
      z: (bounds.min.z + bounds.max.z) / 2 + bounds.dimensions.z * 0.06,
    },
    projection: currentCamera?.projection === "orthographic" ? "orthographic" : "perspective",
  };
}

export function defaultPrototypeViewState(raw = {}) {
  const source = asObject(raw);
  return {
    camera: {
      yaw: finite(source?.camera?.yaw, -0.72),
      pitch: finite(source?.camera?.pitch, 0.48),
      distance: positive(source?.camera?.distance, 850),
      target: normalizedVector(source?.camera?.target),
      projection: source?.camera?.projection === "orthographic" ? "orthographic" : "perspective",
    },
    showGrid: source.showGrid !== false,
    showLabels: source.showLabels === true,
    showRegions: source.showRegions === true,
    showAssemblyLinks: source.showAssemblyLinks === true,
    activeScene: ["aircraft", "ground", "all"].includes(source.activeScene) ? source.activeScene : "all",
    interactionMode: source.interactionMode === "pan" ? "pan" : "orbit",
    selectedPartId: String(source.selectedPartId || ""),
    hiddenPartIds: uniqueStrings(source.hiddenPartIds),
    placementOverrides: asObject(source.placementOverrides),
  };
}
