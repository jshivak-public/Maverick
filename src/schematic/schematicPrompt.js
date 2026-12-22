const normalize = (value) => String(value || "").trim().toLowerCase();
const asArray = (value) => (Array.isArray(value) ? value : []);

const NON_ELECTRICAL_TYPES = new Set([
  "mechanical structure",
  "mechanical load",
  "mechanical support",
  "tool",
  "support",
  "safety tool",
  "external tool",
  "setup interface",
  "enclosure",
]);

const NON_ELECTRICAL_LAYERS = new Set(["mechanical", "structure", "support", "software", "requirements"]);

function componentIdentity(component) {
  return [component?.id, component?.label, component?.name, component?.type, component?.layer]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

export function isSchematicElectricalComponent(component) {
  const id = String(component?.id || "").trim();
  const type = normalize(component?.type);
  const layer = normalize(component?.layer);
  if (!id || component?.support_only === true || component?.mechanical_only === true) return false;
  if (NON_ELECTRICAL_TYPES.has(type) || NON_ELECTRICAL_LAYERS.has(layer)) return false;
  if (/\b(mechanical structure|mechanical load|frame|airframe|chassis|propeller|mount|enclosure)\b/.test(`${type} ${layer}`)) return false;
  return true;
}

function componentLabel(component) {
  return String(component?.label || component?.name || component?.id || "").trim();
}

function matchesCategory(component, category) {
  const type = normalize(component?.type);
  const layer = normalize(component?.layer);
  const identity = componentIdentity(component);
  const weakIdentity = !type || ["other", "module", "component", "device"].includes(type);

  if (category === "power") {
    return (
      /\b(power source|battery|cell|regulator|converter|power distribution|protection|fuse)\b/.test(type)
      || ["power", "power_distribution", "regulation", "protection"].includes(layer)
      || (weakIdentity && /\b(battery|power source|regulator|converter|fuse)\b/.test(identity))
    );
  }
  if (category === "control") {
    return (
      /\b(controller|computer|processor|mcu|microcontroller|flight controller)\b/.test(type)
      || ["compute", "control", "controller"].includes(layer)
      || (weakIdentity && /\b(controller|processor|mcu|microcontroller)\b/.test(identity))
    );
  }
  if (category === "sensor") {
    return (
      /\b(sensor|input|camera|encoder)\b/.test(type)
      || ["sensor", "input", "sensing"].includes(layer)
      || (weakIdentity && /\b(sensor|camera|encoder|input)\b/.test(identity))
    );
  }
  if (category === "load") {
    return (
      /\b(driver|actuator|motor|relay|solenoid|load)\b/.test(type)
      || ["actuator", "driver", "load"].includes(layer)
      || (weakIdentity && /\b(driver|actuator|motor|relay|solenoid|load)\b/.test(identity))
    );
  }
  return false;
}

function labelsFor(components, category) {
  return components
    .filter((component) => matchesCategory(component, category))
    .map(componentLabel)
    .filter(Boolean)
    .slice(0, 10);
}

export function buildArchitectureSchematicPrompt({ architecture, fallbackTitle = "this hardware system", validationIssues = [] } = {}) {
  const safeArchitecture = architecture && typeof architecture === "object" ? architecture : {};
  const electricalComponents = asArray(safeArchitecture.components).filter(isSchematicElectricalComponent);
  const powerParts = labelsFor(electricalComponents, "power");
  const controlParts = labelsFor(electricalComponents, "control");
  const sensorParts = labelsFor(electricalComponents, "sensor");
  const loadParts = labelsFor(electricalComponents, "load");
  const blockers = asArray(validationIssues)
    .filter((issue) => issue?.blocking || /blocker/i.test(String(issue?.severity || "")))
    .slice(0, 6);
  const blockerText = blockers.length
    ? ` The current architecture has these blockers that must be corrected or explicitly surfaced with redesign proposals: ${blockers.map((issue) => `${issue.code || issue.rule_id || issue.id}: ${issue.message}`).join("; ")}.`
    : "";

  return [
    `Generate the complete editable electrical schematic for ${safeArchitecture.title || fallbackTitle}.`,
    powerParts.length
      ? `Build the real source, protection, distribution, regulation, and return path through ${powerParts.join(", ")}.`
      : "Build every real source, protection, regulation, and return path.",
    controlParts.length
      ? `Ground and power the control subsystem containing ${controlParts.join(", ")}.`
      : "Ground and power every controller and compute module.",
    sensorParts.length
      ? `Connect the exact sensor and input interfaces for ${sensorParts.join(", ")}.`
      : "Connect every sensor and input through exact canonical pins.",
    loadParts.length
      ? `Connect the control and reversible/high-current load paths for ${loadParts.join(", ")}.`
      : "Connect every driver and electrical load through explicit control and load paths.",
    "Do not force mechanical-only parts, propellers, frames, self-powered standalone beacons, or other context-only devices into electrical nets unless the architecture explicitly gives them a wired electrical connection.",
    "Split explicitly bundled conductors such as M1-M4, S1-S4, and A/B/C into their individual physical nets.",
    "Determine required pull-ups, pull-downs, decoupling, bulk capacitance, protection, level shifting, transceivers, and termination from the actual interfaces. Do not invent pins or exact values.",
    "If the architecture cannot be fully converted, still generate the safe grounded portion, explain each blocker, and propose the smallest architecture changes needed to complete the circuit.",
    blockerText,
  ].filter(Boolean).join(" ");
}
