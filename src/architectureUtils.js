import { layoutArchitectureGraph } from "./architectureLayout.js";
import { classifyConnection } from "./architectureVisuals.js";

const TYPE_FALLBACK_LAYER = {
  "Power Source": "power",
  "Power Distribution": "power",
  Regulator: "power",
  Controller: "compute",
  Computer: "compute",
  Sensor: "input",
  Communication: "communication",
  Connector: "input",
  Driver: "process",
  Actuator: "output",
  "Mechanical Load": "output",
  Display: "output",
  "Mechanical Structure": "structure",
  Passive: "support",
  Tool: "support",
  Support: "support",
  Other: "other",
};

const ZONE_LAYOUT = {
  center: { x: 0, y: 0, columns: 1, gapX: 220, gapY: 130 },
  input: { x: -420, y: -40, columns: 1, gapX: 220, gapY: 135 },
  communication: { x: -430, y: 220, columns: 1, gapX: 220, gapY: 120 },
  process: { x: 310, y: -40, columns: 1, gapX: 220, gapY: 130 },
  output: { x: 560, y: 80, columns: 1, gapX: 230, gapY: 130 },
  power: { x: 0, y: 280, columns: 3, gapX: 230, gapY: 115 },
  structure: { x: 0, y: -230, columns: 3, gapX: 230, gapY: 110 },
  dependency: { x: 480, y: 270, columns: 2, gapX: 220, gapY: 110 },
  support: { x: 0, y: 420, columns: 4, gapX: 210, gapY: 95 },
  other: { x: 0, y: 130, columns: 3, gapX: 220, gapY: 105 },
};

const ZONE_ORDER = ["input", "communication", "center", "process", "output", "power", "structure", "dependency", "support", "other"];
const INFORMATION_EDGE_KINDS = new Set(["signal", "control", "data", "software_api", "human_interaction"]);

function cleanId(value, fallback = "component") {
  return String(value || fallback)
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

function asArray(value) {
  if (Array.isArray(value)) return value;
  if (value === undefined || value === null || value === "") return [];
  return [value];
}

const VALIDATION_SEVERITIES = [
  "structural_blockers",
  "verification_items",
  "build_time_tests",
  "advisories",
  "informational",
];

const VALIDATION_SEVERITY_ALIASES = {
  structural_blockers: new Set([
    "structural",
    "structural_blocker",
    "structural_blockers",
    "blocker",
    "blocking",
    "error",
    "critical",
  ]),
  verification_items: new Set([
    "verification",
    "verification_item",
    "verification_items",
    "needs_verification",
    "review",
    "warning",
  ]),
  build_time_tests: new Set([
    "build_time_test",
    "build_time_tests",
    "build_check",
    "build_checks",
    "pending_build_test",
    "pending_build_tests",
  ]),
  advisories: new Set(["advice", "advisory", "advisories", "recommendation"]),
  informational: new Set(["informational", "information", "info", "note"]),
};

const VALIDATION_PRIORITY = {
  structural_blockers: 400,
  verification_items: 300,
  build_time_tests: 250,
  advisories: 200,
  informational: 100,
};

function hasOwn(object, key) {
  return Boolean(object && Object.prototype.hasOwnProperty.call(object, key));
}

function normalizeValidationSeverity(value, issue = null) {
  if (issue?.blocking === true || issue?.blocks_buildability === true) return "structural_blockers";
  const token = String(value || "")
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, "_");
  return VALIDATION_SEVERITIES.find((severity) => VALIDATION_SEVERITY_ALIASES[severity].has(token)) || "";
}

function humanizeValidationToken(value) {
  return String(value || "")
    .replace(/^comp(?:onent)?_/i, "")
    .replace(/^material_/i, "")
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/^./, (character) => character.toUpperCase());
}

function normalizedValidationKeyToken(value) {
  return String(value || "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

function validationIssueMessage(issue) {
  if (typeof issue === "string" || typeof issue === "number") return String(issue).trim();
  if (!issue || typeof issue !== "object") return "";

  const problem = String(
    issue.message ||
      issue.problem ||
      issue.issue ||
      issue.requirement ||
      issue.reason ||
      issue.title ||
      issue.description ||
      ""
  ).trim();
  const requirementFallback = !problem && (issue.id || issue.code) && issue.status
    ? `${issue.id || issue.code}: ${issue.status}${issue.reason ? ` - ${issue.reason}` : ""}`
    : "";
  const message = problem || requirementFallback;
  const resolution = String(issue.suggested_resolution || issue.resolution || "").trim();
  if (!resolution || message.toLowerCase().includes(resolution.toLowerCase())) return message;
  return `${message}${/[.!?]$/.test(message) ? "" : "."} ${resolution}`.trim();
}

function validationSubject(issue, labelById) {
  if (!issue || typeof issue !== "object") {
    return { id: "", label: "General" };
  }

  const subject = issue.subject && typeof issue.subject === "object" ? issue.subject : null;
  const subjectText = typeof issue.subject === "string" ? issue.subject : "";
  const id = String(
    issue.subject_id ||
      issue.component_id ||
      issue.material_id ||
      issue.affected_id ||
      issue.affected ||
      subject?.id ||
      ""
  ).trim();
  const label = String(
    issue.subject_label ||
      issue.component_label ||
      issue.material_label ||
      subject?.label ||
      subject?.name ||
      subjectText ||
      issue.subsystem_label ||
      issue.subsystem ||
      (id ? labelById.get(cleanId(id, "")) : "") ||
      (id ? humanizeValidationToken(id) : "") ||
      "General"
  ).trim();
  const type = String(issue.subject_type || issue.affected_type || "subject").trim();
  return { id, label, type };
}

function validationRequiredFields(issue) {
  if (!issue || typeof issue !== "object") return [];
  return asArray(
    issue.required_fields ||
      issue.required_verification_fields ||
      issue.fields
  )
    .map((field) => {
      if (field && typeof field === "object") return field.id || field.name || field.field || "";
      return field;
    })
    .map((field) => String(field || "").trim())
    .filter(Boolean);
}

function numericValidationPriority(issue) {
  const raw = issue && typeof issue === "object" ? issue.priority : null;
  if (Number.isFinite(Number(raw))) return Number(raw);
  const token = String(raw || "").toLowerCase();
  return { critical: 40, highest: 40, high: 30, medium: 20, normal: 20, low: 10 }[token] || 0;
}

function makeValidationLabelMap(architecture) {
  const labelById = new Map();
  const remember = (item) => {
    if (!item || typeof item !== "object") return;
    const label = item.label || item.name || item.exact_part || "";
    [item.id, item.part_id, item.raw_id]
      .filter(Boolean)
      .forEach((id) => labelById.set(cleanId(id, ""), String(label || id)));
  };
  asArray(architecture?.components).forEach(remember);
  asArray(architecture?.display_graph?.nodes).forEach(remember);
  asArray(architecture?.materials).forEach(remember);
  return labelById;
}

function normalizeValidationIssue(issue, fallbackSeverity, index, labelById) {
  const severity = fallbackSeverity || normalizeValidationSeverity(
    issue && typeof issue === "object"
      ? issue.severity || issue.severity_class || issue.classification || issue.level || issue.bucket
      : fallbackSeverity,
    issue
  );
  if (!VALIDATION_SEVERITIES.includes(severity)) return null;

  const message = validationIssueMessage(issue);
  if (!message) return null;

  const subject = validationSubject(issue, labelById);
  const requiredFields = validationRequiredFields(issue);
  const rawCategory = String(
    (issue && typeof issue === "object" && (issue.category || issue.issue_category)) || ""
  ).trim();
  const category = rawCategory || "general";
  const semanticId = String(
    (issue && typeof issue === "object" && (issue.issue_id || issue.id || issue.code)) ||
      ""
  ).trim();
  const explicitDedupeKey = String(
    (issue && typeof issue === "object" && (issue.dedupe_key || issue.normalized_warning_key)) ||
      ""
  ).trim();
  const subjectKey = normalizedValidationKeyToken(subject.id || subject.label);
  const subjectTypeKey = normalizedValidationKeyToken(subject.type || "subject");
  const categoryKey = normalizedValidationKeyToken(category);
  const fieldsKey = requiredFields.map(normalizedValidationKeyToken).filter(Boolean).sort().join("+");
  const semanticKey = normalizedValidationKeyToken(semanticId);
  const messageKey = normalizedValidationKeyToken(message);
  const dedupeKey = explicitDedupeKey
    ? `explicit:${subjectTypeKey}:${subjectKey || "general"}:${normalizedValidationKeyToken(explicitDedupeKey)}`
    : subjectKey && fieldsKey
    ? `structured:${subjectTypeKey}:${subjectKey}:${rawCategory ? categoryKey : semanticKey || messageKey}:${fieldsKey}`
    : subjectKey && semanticKey
    ? `semantic:${subjectTypeKey}:${subjectKey}:${semanticKey}`
    : `message:${messageKey}`;

  return {
    id: semanticId || `${severity}_${index + 1}`,
    severity,
    category,
    subjectType: subject.type,
    subjectId: subject.id,
    subjectLabel: subject.label,
    message,
    requiredFields,
    evidence: asArray(issue && typeof issue === "object" ? issue.evidence : []),
    priority: VALIDATION_PRIORITY[severity] + numericValidationPriority(issue),
    sourceOrder: index,
    dedupeKey,
    structured: Boolean(issue && typeof issue === "object"),
    ruleId: issue && typeof issue === "object" ? String(issue.rule_id || issue.code || "") : "",
    rootCauseId: issue && typeof issue === "object" ? String(issue.root_cause_id || issue.canonical_root_cause_id || "") : "",
    repairStrategy: issue && typeof issue === "object" ? String(issue.repair_strategy || issue.repairability || "") : "",
    traceabilityPath: asArray(issue && typeof issue === "object" ? issue.traceability_path || issue.trace_path : []),
    raw: issue && typeof issue === "object" ? { ...issue } : issue,
  };
}

function validationIssueCompleteness(issue) {
  return (
    issue.priority * 1000 +
    (issue.structured ? 100 : 0) +
    issue.requiredFields.length * 25 +
    issue.evidence.length * 10 +
    Math.min(issue.message.length, 300)
  );
}

export function dedupeValidationIssues(issues) {
  const byKey = new Map();
  asArray(issues).forEach((issue) => {
    if (!issue?.dedupeKey || !issue?.message) return;
    const current = byKey.get(issue.dedupeKey);
    if (!current || validationIssueCompleteness(issue) > validationIssueCompleteness(current)) {
      byKey.set(issue.dedupeKey, current
        ? { ...issue, sourceOrder: Math.min(current.sourceOrder, issue.sourceOrder) }
        : issue);
    }
  });
  return [...byKey.values()].sort(
    (left, right) =>
      right.priority - left.priority ||
      left.sourceOrder - right.sourceOrder ||
      left.subjectLabel.localeCompare(right.subjectLabel) ||
      left.message.localeCompare(right.message)
  );
}

export function groupValidationIssues(issues) {
  const groups = new Map();
  dedupeValidationIssues(issues).forEach((issue) => {
    const key = normalizedValidationKeyToken(issue.subjectId || issue.subjectLabel || "general") || "general";
    if (!groups.has(key)) {
      groups.set(key, { key, label: issue.subjectLabel || "General", issues: [] });
    }
    groups.get(key).issues.push(issue);
  });
  return [...groups.values()].sort(
    (left, right) =>
      (right.issues[0]?.priority || 0) - (left.issues[0]?.priority || 0) ||
      left.label.localeCompare(right.label)
  );
}

function validationSeverityCount(value) {
  const count = Number(value);
  return Number.isFinite(count) && count >= 0 ? Math.floor(count) : null;
}

function validationStatusCopy(status, counts) {
  if (status === "architecture_complete") {
    return {
      label: "Architecture complete",
      description: "The canonical system model passed schema, electrical, interface, firmware, mechanical, implementation-traceability, and verification-coverage gates.",
    };
  }
  if (status === "architecture_has_unresolved_blockers") {
    const count = counts.structural_blockers;
    return {
      label: "Architecture has unresolved blockers",
      description: count > 0
        ? `${count} blocking ${count === 1 ? "issue remains" : "issues remain"}. Downstream generation is disabled for invalid areas.`
        : "The canonical completion gate is incomplete. Downstream generation remains disabled until every required gate passes.",
    };
  }
  if (status === "needs_structural_fix") {
    const count = counts.structural_blockers;
    return {
      label: "Needs structural fix",
      description: `${count} blocking ${count === 1 ? "issue" : "issues"} must be resolved before this architecture is buildable.`,
    };
  }
  if (status === "needs_verification") {
    const count = counts.verification_items;
    return {
      label: "Needs verification",
      description:
        count === 1
          ? "1 part rating or interface must be confirmed before building."
          : `${count} part ratings or interfaces must be confirmed before building.`,
    };
  }
  if (status === "ready_for_build_checks") {
    const count = counts.build_time_tests;
    return {
      label: "Ready for build checks",
      description:
        count === 1
          ? "The architecture is structurally complete. 1 physical build-time check remains pending."
          : count > 1
          ? `The architecture is structurally complete. ${count} physical build-time checks remain pending.`
          : "The architecture is structurally complete. Complete the pending physical checks during assembly.",
    };
  }
  return {
    label: "Buildable draft",
    description: "No structural blockers detected. Review normal safety notes before assembly.",
  };
}

function legacyVerificationIssues(architecture) {
  const explicitVerificationItems = asArray(
    architecture?.verification_items
  );

  if (explicitVerificationItems.length) {
    return explicitVerificationItems;
  }

  const structuredReviewWarnings = asArray(
    architecture?.review_warnings
  );

  if (structuredReviewWarnings.length) {
    return structuredReviewWarnings;
  }

  const diagnostics = architecture?.display_graph?.diagnostics || {};
  const diagnosticWarnings = asArray(
    diagnostics.review_only_warnings
  );

  if (diagnosticWarnings.length) {
    return diagnosticWarnings;
  }

  const validationWarnings = asArray(
    architecture?.validation_warnings
  );

  if (validationWarnings.length) {
    return validationWarnings;
  }

  const compatibilityWarnings = asArray(
    architecture?.compatibility_warnings
  );

  if (compatibilityWarnings.length) {
    return compatibilityWarnings;
  }

  return asArray(architecture?.validation_requirements).filter(
    (requirement) => {
      const status = String(
        requirement?.status || ""
      ).toLowerCase();

      return ["missing", "failed", "needs_datasheet"].includes(status);
    }
  );
}

/**
 * Builds the frontend presentation model without re-validating the graph.
 * Explicit backend findings and aggregate counts are authoritative. An empty
 * presentation array cannot erase a non-zero backend blocker count, while
 * frontend-only skipped-edge and isolation diagnostics never invent blockers.
 */
export function summarizeArchitectureValidation(architecture = {}) {
  const labelById = makeValidationLabelMap(architecture);
  const hasValidationIssues = hasOwn(architecture, "validation_issues") || hasOwn(architecture, "issues");
  const validationIssues = asArray(
    hasOwn(architecture, "validation_issues") ? architecture.validation_issues : architecture?.issues
  );
  const topLevelPresence = Object.fromEntries(
    VALIDATION_SEVERITIES.map((severity) => [severity, hasOwn(architecture, severity)])
  );
  const genericBySeverity = Object.fromEntries(
    VALIDATION_SEVERITIES.map((severity) => [severity, []])
  );

  validationIssues.forEach((issue) => {
    const severity = normalizeValidationSeverity(
      issue && typeof issue === "object"
        ? issue.severity || issue.severity_class || issue.classification || issue.level || issue.bucket
        : "",
      issue
    );
    if (severity) genericBySeverity[severity].push(issue);
  });

  const diagnostics = architecture?.display_graph?.diagnostics || {};
  const rawBySeverity = {
    structural_blockers: topLevelPresence.structural_blockers
      ? asArray(architecture.structural_blockers)
      : genericBySeverity.structural_blockers.length
      ? genericBySeverity.structural_blockers
      : asArray(diagnostics.structural_blockers),
    verification_items: topLevelPresence.verification_items
      ? asArray(architecture.verification_items)
      : genericBySeverity.verification_items.length || hasValidationIssues
      ? genericBySeverity.verification_items
      : legacyVerificationIssues(architecture),
    build_time_tests: topLevelPresence.build_time_tests
      ? asArray(architecture.build_time_tests)
      : genericBySeverity.build_time_tests,
    advisories: topLevelPresence.advisories
      ? asArray(architecture.advisories)
      : genericBySeverity.advisories,
    informational: topLevelPresence.informational
      ? asArray(architecture.informational)
      : genericBySeverity.informational,
  };

  const normalized = [];
  VALIDATION_SEVERITIES.forEach((severity) => {
    rawBySeverity[severity].forEach((issue, index) => {
      const normalizedIssue = normalizeValidationIssue(issue, severity, index, labelById);
      if (normalizedIssue) normalized.push(normalizedIssue);
    });
  });
  const issues = dedupeValidationIssues(normalized);
  const issuesBySeverity = Object.fromEntries(
    VALIDATION_SEVERITIES.map((severity) => [
      severity,
      issues.filter((issue) => issue.severity === severity),
    ])
  );

  const reportedCounts = architecture?.severity_counts || architecture?.issue_counts || {};
  const counts = Object.fromEntries(
    VALIDATION_SEVERITIES.map((severity) => {
      const issueCount = issuesBySeverity[severity].length;
      const reported = validationSeverityCount(reportedCounts[severity]);
      const count = Math.max(issueCount, reported ?? 0);
      return [severity, count];
    })
  );

  const structuralCount = counts.structural_blockers;
  const verificationCount = counts.verification_items;
  const buildTimeTestCount = counts.build_time_tests;
  const backendStatus = String(architecture?.design_status || architecture?.status || "")
    .trim()
    .toLowerCase();
  const canonicalGate = architecture?.canonical_completion_gate || architecture?.system_model?.completion_gate || {};
  const canonicalGatePresent = Boolean(canonicalGate && Object.keys(canonicalGate).length);
  const canonicalGateComplete = Boolean(
    canonicalGatePresent
      && canonicalGate.complete === true
      && Number(canonicalGate.blocker_count || 0) === 0
      && Number(canonicalGate.error_count || 0) === 0
      && canonicalGate.all_must_requirements_have_implementation === true
      && canonicalGate.all_must_requirements_have_verification === true
      && canonicalGate.canonical_model_schema_valid === true
  );
  const canonicalGateBlocked = Boolean(
    backendStatus === "architecture_has_unresolved_blockers"
      || (canonicalGatePresent && !canonicalGateComplete)
  );
  const status = canonicalGateBlocked
    ? "architecture_has_unresolved_blockers"
    : canonicalGateComplete && backendStatus === "architecture_complete"
    ? "architecture_complete"
    : structuralCount > 0
    ? "needs_structural_fix"
    : verificationCount > 0
    ? "needs_verification"
    : buildTimeTestCount > 0 || backendStatus === "ready_for_build_checks"
    ? "ready_for_build_checks"
    : "buildable_draft";
  const copy = validationStatusCopy(status, counts);
  const priorityIssues = issues.slice(0, 3);

  return {
    status,
    label: copy.label,
    description: copy.description,
    counts,
    issues,
    issuesBySeverity,
    priorityIssues,
    hiddenIssueCount: Math.max(0, issues.length - priorityIssues.length),
    groups: groupValidationIssues(issues),
  };
}

function parseLeadingQuantity(text) {
  const match = String(text || "").match(/^\s*(\d+)\s*(?:x|\u00d7)\s+/i);
  return match ? Number(match[1]) : 1;
}

function removeQuantityPrefix(text) {
  return String(text || "")
    .replace(/^\s*\d+\s*(?:x|\u00d7)\s+/i, "")
    .trim();
}

function normalizeQuantity(value, fallback = 1) {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : fallback;
}

function normalizeLayer(componentOrLayer) {
  const raw =
    typeof componentOrLayer === "string"
      ? componentOrLayer
      : componentOrLayer?.layer || TYPE_FALLBACK_LAYER[componentOrLayer?.type] || componentOrLayer?.type || "other";

  const cleaned = String(raw || "").toLowerCase();
  if (cleaned.includes("power") || cleaned.includes("resource") || cleaned.includes("regulator")) return "power";
  if (cleaned.includes("compute") || cleaned.includes("control") || cleaned.includes("controller") || cleaned.includes("computer")) return "compute";
  if (cleaned.includes("driver") || cleaned.includes("process") || cleaned.includes("conversion")) return "process";
  if (cleaned.includes("output") || cleaned.includes("actuator") || cleaned.includes("display") || cleaned.includes("load")) return "output";
  if (cleaned.includes("communication") || cleaned.includes("interface") || cleaned.includes("connector") || cleaned.includes("sensor") || cleaned.includes("input")) return "communication";
  if (cleaned.includes("mechanical") || cleaned.includes("spatial") || cleaned.includes("structure")) return "mechanical";
  if (cleaned.includes("dependency") || cleaned.includes("lifecycle") || cleaned.includes("safety")) return "dependency";
  if (cleaned.includes("support") || cleaned.includes("passive") || cleaned.includes("tool")) return "support";
  return "other";
}

function componentText(component) {
  return [component?.id, component?.label, component?.name, component?.type, component?.role, component?.description, component?.layer]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

function getComponentKind(component) {
  const displayKind = String(component?.display_kind || component?.displayKind || "").toLowerCase();
  if (displayKind) {
    if (["power_source", "external_power_source", "power_distribution", "regulator"].includes(displayKind)) return "power";
    if (["controller", "computer"].includes(displayKind)) return "compute";
    if (displayKind === "driver") return "process";
    if (["actuator", "mechanical_load", "display"].includes(displayKind)) return "output";
    if (["sensor"].includes(displayKind)) return "input";
    if (["communication", "connector", "external_interface"].includes(displayKind)) return "communication";
    if (displayKind === "mechanical_structure") return "structure";
    if (["support", "tool", "external_tool", "passive"].includes(displayKind)) return "support";
  }

  const type = String(component?.type || component?.category || "").toLowerCase();
  const layer = normalizeLayer(component);
  const text = componentText(component);
  const interfaceKinds = asArray(component?.typed_interfaces)
    .map((item) => String(item?.kind || "").toLowerCase())
    .filter(Boolean);

  if (type.includes("power") || type.includes("regulator") || layer === "power") return "power";
  if (type.includes("controller") || type.includes("computer") || layer === "compute") return "compute";
  if (type.includes("driver") || type.includes("converter") || text.includes("adapter")) return "process";
  if (type.includes("actuator") || type.includes("display") || type.includes("load") || layer === "display" || layer === "actuator") return "output";
  if (type.includes("sensor") || text.includes("input") || interfaceKinds.includes("human_interaction")) return "input";
  if (type.includes("communication") || type.includes("connector")) return "communication";
  if (type.includes("mechanical") || type.includes("structure") || layer === "mechanical") return "structure";
  if (interfaceKinds.includes("dependency") || interfaceKinds.includes("safety") || type.includes("dependency")) return "dependency";
  if (type.includes("support") || type.includes("passive") || type.includes("tool")) return "support";
  return layer in ZONE_LAYOUT ? layer : "other";
}

function normalizeZone(zone) {
  const cleaned = String(zone || "").toLowerCase().replace(/[\s-]+/g, "_");
  if (cleaned in ZONE_LAYOUT) return cleaned;
  if (["sensor", "source", "upstream", "external_input"].includes(cleaned)) return "input";
  if (["compute", "controller", "control"].includes(cleaned)) return "center";
  if (["actuator", "display", "result", "downstream"].includes(cleaned)) return "output";
  if (["mechanical", "physical"].includes(cleaned)) return "structure";
  return "other";
}

function shouldHideFromCanvas(component) {
  return component?.render_in_graph === false;
}

function materialLooksCanvasWorthy(material) {
  if (material?.render_in_graph === false) return false;
  if (material?.render_in_graph === true) return true;
  const category = String(material?.category || "").toLowerCase();
  return !["wiring", "tool", "support", "passive"].includes(category);
}

function materialToComponent(material, index) {
  const id = cleanId(material.id || material.name || "material_" + (index + 1));
  const category = material.category || "Other";
  return {
    id,
    raw_id: material.id || "",
    label: removeQuantityPrefix(material.name || material.exact_part || id),
    type: category,
    layer: normalizeLayer(category),
    role: material.why || material.notes || "",
    description: material.why || material.notes || "",
    part_id: material.id || id,
    quantity: normalizeQuantity(material.quantity, 1),
    graph_quantity: normalizeQuantity(material.quantity, 1),
    voltage: material.notes || "",
    interfaces: [],
    typed_interfaces: [],
    capabilities: [],
    pins: [],
  };
}

function ensureMaterialComponents(rawComponents = [], materials = [], allowMaterialBackfill = true) {
  const components = [...rawComponents];
  if (!allowMaterialBackfill) return components;

  const aliases = new Set();
  rawComponents.forEach((component) => {
    [component.id, component.part_id, component.label, component.name, component.exact_part].forEach((value) => {
      const cleaned = cleanId(value, "");
      if (cleaned) aliases.add(cleaned);
    });
  });

  materials.forEach((material, index) => {
    if (!materialLooksCanvasWorthy(material)) return;
    const materialAliases = [material.id, material.name, material.exact_part]
      .map((value) => cleanId(value, ""))
      .filter(Boolean);
    if (materialAliases.some((alias) => aliases.has(alias))) return;
    components.push(materialToComponent(material, index));
  });

  return components;
}

function buildComponent(component, index) {
  const rawId = component.id || component.label || component.name || "component_" + (index + 1);
  const id = cleanId(rawId, "component_" + (index + 1));
  const quantity = normalizeQuantity(component.quantity || component.graph_quantity, parseLeadingQuantity(component.label || component.name));

  return {
    ...component,
    id,
    raw_id: component.id || "",
    label: removeQuantityPrefix(component.label || component.name || component.id || id),
    type: component.type || component.category || "Other",
    layer: normalizeLayer(component),
    quantity,
    graph_quantity: normalizeQuantity(component.graph_quantity || quantity, quantity),
    pins: asArray(component.pins),
    interfaces: asArray(component.interfaces).map((item) => (typeof item === "object" ? item.name || item.id || "Interface" : String(item))),
    typed_interfaces: asArray(component.typed_interfaces),
    capabilities: asArray(component.capabilities),
    constraints: asArray(component.constraints),
    uncertainty: asArray(component.uncertainty),
  };
}

function edgeKindForLayout(edge) {
  return normalizeEdgeKind(edge || {});
}

function buildEdgeStats(components, rawConnections = []) {
  const ids = new Set(components.map((component) => component.id));
  const stats = new Map(components.map((component) => [component.id, { degree: 0, info: 0, resource: 0, output: 0 }]));
  rawConnections.forEach((edge) => {
    if (!edge || typeof edge !== "object") return;
    const from = cleanId(edge.from || edge.source || edge.from_id || edge.fromId || edge.from_component_id, "");
    const to = cleanId(edge.to || edge.target || edge.to_id || edge.toId || edge.to_component_id, "");
    const kind = edgeKindForLayout(edge);
    [from, to].forEach((id) => {
      if (!ids.has(id)) return;
      const entry = stats.get(id);
      entry.degree += 1;
      if (INFORMATION_EDGE_KINDS.has(kind)) entry.info += 1;
      if (kind === "resource") entry.resource += 1;
      if (["mechanical", "signal", "control"].includes(kind)) entry.output += 1;
    });
  });
  return stats;
}

function coordinatorScore(component, stats) {
  const text = componentText(component);
  const kind = getComponentKind(component);
  const entry = stats.get(component.id) || { degree: 0, info: 0, resource: 0 };
  let score = entry.degree + entry.info * 2;
  if (kind === "compute") score += 7;
  if (kind === "communication") score += 2;
  if (/controller|coordinator|computer|processor|gateway|brain|hub|orchestrator|control unit/.test(text)) score += 6;
  if (/driver|adapter|converter|interface/.test(text)) score += 2;
  if (kind === "power" || kind === "structure" || kind === "support") score -= 5;
  return score;
}

function chooseCoordinator(components, rawConnections = []) {
  if (!components.length) return null;
  const stats = buildEdgeStats(components, rawConnections);
  const ranked = components
    .map((component) => ({ component, score: coordinatorScore(component, stats) }))
    .sort((a, b) => b.score - a.score || String(a.component.label || a.component.id).localeCompare(String(b.component.label || b.component.id)));
  return ranked[0]?.component?.id || components[0].id;
}

function zoneForComponent(component, coordinatorId) {
  if (component.id === coordinatorId) return "center";
  if (component.layout_zone) return normalizeZone(component.layout_zone);
  const kind = getComponentKind(component);
  if (kind === "compute") return "process";
  if (kind === "power") return "power";
  if (kind === "structure") return "structure";
  if (kind === "input") return "input";
  if (kind === "process") return "process";
  if (kind === "output") return "output";
  if (kind === "communication") return "communication";
  if (kind === "dependency") return "dependency";
  if (kind === "support") return "support";
  return "other";
}

function componentSortKey(component) {
  return [ZONE_ORDER.indexOf(component.layout_zone || getComponentKind(component)), String(component.label || component.id || "")];
}

function positionInZone(zone, index, total) {
  const config = ZONE_LAYOUT[zone] || ZONE_LAYOUT.other;
  const columns = Math.max(1, Math.min(config.columns || 1, total || 1));
  const row = Math.floor(index / columns);
  const col = index % columns;
  const rows = Math.ceil((total || 1) / columns);
  return {
    x: config.x + (col - (columns - 1) / 2) * config.gapX,
    y: config.y + (row - (rows - 1) / 2) * config.gapY,
  };
}

function layoutArchitectureComponents(rawComponents = [], materials = [], allowMaterialBackfill = true, rawConnections = []) {
  const components = ensureMaterialComponents(rawComponents, materials, allowMaterialBackfill)
    .map(buildComponent)
    .filter((component) => !shouldHideFromCanvas(component));

  const coordinatorId = chooseCoordinator(components, rawConnections);
  const grouped = new Map();
  components.forEach((component) => {
    const zone = zoneForComponent(component, coordinatorId);
    component.layout_zone = zone;
    component.is_coordinator = component.id === coordinatorId;
    if (!grouped.has(zone)) grouped.set(zone, []);
    grouped.get(zone).push(component);
  });

  for (const group of grouped.values()) {
    group.sort((a, b) => {
      const left = componentSortKey(a);
      const right = componentSortKey(b);
      return left[0] - right[0] || left[1].localeCompare(right[1]);
    });
  }

  return components.map((component) => {
    const group = grouped.get(component.layout_zone) || [component];
    const index = group.indexOf(component);
    const position = positionInZone(component.layout_zone, index, group.length);
    return { ...component, ...position, overview: true, visual_kind: component.layout_zone };
  });
}

function makeAliasMap(components) {
  const map = new Map();
  components.forEach((component) => {
    [component.id, component.raw_id, component.label, component.name, component.part_id, component.repeatedFrom]
      .filter(Boolean)
      .forEach((alias) => {
        const cleaned = cleanId(alias, "");
        if (cleaned) map.set(cleaned, component.id);
      });
    asArray(component.grouped_component_ids).forEach((alias) => {
      const cleaned = cleanId(alias, "");
      if (cleaned) map.set(cleaned, component.id);
    });
  });
  return map;
}

function resolveComponentId(value, aliasMap) {
  const cleaned = cleanId(value, "");
  return aliasMap?.get(cleaned) || cleaned;
}

function normalizeEdgeKind(edge) {
  const raw = String(edge.relationship_type || edge.relationshipType || edge.kind || edge.primary_kind || edge.connection_type || edge.wire_kind || edge.interface || "unknown")
    .toLowerCase()
    .replace(/[\s-]+/g, "_");
  if (raw === "electrical_signal") return "signal";
  if (raw === "communication") return "data";
  if (["power", "return_path"].includes(raw)) return "resource";
  if (["mechanical_mount", "thermal_interface", "airflow", "containment", "spatial_constraint"].includes(raw)) return "mechanical";
  if (["safety_dependency", "software_dependency"].includes(raw)) return "dependency";
  if (["power", "supply"].includes(raw)) return "resource";
  if (["signal", "control", "data", "resource", "material", "mechanical", "spatial", "dependency", "human_interaction", "software_api", "lifecycle", "safety", "unknown"].includes(raw)) return raw;
  if (raw.includes("mechanical") || raw.includes("mount")) return "mechanical";
  if (raw.includes("control")) return "control";
  if (raw.includes("signal")) return "signal";
  if (raw.includes("data") || raw.includes("communication")) return "data";
  if (raw.includes("power") || raw.includes("resource")) return "resource";
  return "unknown";
}

function defaultEdgeLabel(kind) {
  const labels = {
    resource: "Resource",
    signal: "Signal",
    control: "Control",
    data: "Data",
    material: "Resource",
    mechanical: "Mechanical",
    spatial: "Structural",
    dependency: "Dependency",
    human_interaction: "Human Input",
    software_api: "API",
    lifecycle: "Dependency",
    safety: "Safety",
    unknown: "Dependency",
  };
  return labels[kind] || "Dependency";
}

const GENERIC_EDGE_LABELS = new Set([
  "resource",
  "signal",
  "control",
  "data",
  "mechanical",
  "structural",
  "dependency",
  "connection",
  "link",
  "power",
  "material",
  "safety",
  "unknown",
]);

function edgeLabelCandidate(value) {
  const text = String(value || "").replace(/\s+/g, " ").trim();
  if (!text) return "";
  return text;
}

function nonGenericEdgeLabel(value) {
  const text = edgeLabelCandidate(value);
  if (!text) return "";
  if (GENERIC_EDGE_LABELS.has(text.toLowerCase())) return "";
  return text;
}

function realEdgeShortLabel(edge, kind) {
  return (
    nonGenericEdgeLabel(edge.short_label) ||
    nonGenericEdgeLabel(edge.shortLabel) ||
    nonGenericEdgeLabel(edge.wire_label) ||
    nonGenericEdgeLabel(edge.wireLabel) ||
    nonGenericEdgeLabel(edge.net_name) ||
    nonGenericEdgeLabel(edge.netName) ||
    nonGenericEdgeLabel(edge.label) ||
    nonGenericEdgeLabel(edge.interface) ||
    nonGenericEdgeLabel(edge.from_pin && edge.to_pin ? `${edge.from_pin} -> ${edge.to_pin}` : "") ||
    nonGenericEdgeLabel(edge.wire) ||
    defaultEdgeLabel(kind)
  );
}

export function normalizeEdge(edge, aliasMap = null) {
  const rawFrom = edge.from || edge.source || edge.from_id || edge.fromId || edge.from_component_id;
  const rawTo = edge.to || edge.target || edge.to_id || edge.toId || edge.to_component_id;
  const kind = normalizeEdgeKind(edge);
  const shortLabel = realEdgeShortLabel(edge, kind);
  const label = shortLabel;
  const detailedLabel =
    edge.detailed_label ||
    edge.detailedLabel ||
    nonGenericEdgeLabel(edge.net_name) ||
    nonGenericEdgeLabel(edge.wire_label) ||
    edge.label ||
    edge.interface ||
    kind.replace(/_/g, " ");
  const normalizedEdge = {
    ...edge,
    id: edge.id || [cleanId(rawFrom, "from"), cleanId(rawTo, "to"), cleanId(label, "edge")].join("_"),
    from: aliasMap ? resolveComponentId(rawFrom, aliasMap) : cleanId(rawFrom, ""),
    to: aliasMap ? resolveComponentId(rawTo, aliasMap) : cleanId(rawTo, ""),
    label,
    short_label: shortLabel,
    detailed_label: detailedLabel,
    interface: edge.interface || detailedLabel,
    kind,
    primary_kind: kind,
    relationship_type: edge.relationship_type || edge.relationshipType || "",
    wire_kind: edge.wire_kind || edge.wireKind || "",
    from_interface_id: edge.from_interface_id || edge.fromInterfaceId || "",
    to_interface_id: edge.to_interface_id || edge.toInterfaceId || "",
    from_interface: edge.from_interface || edge.fromInterface || "",
    to_interface: edge.to_interface || edge.toInterface || "",
    from_pin: edge.from_pin || edge.fromPin || "",
    to_pin: edge.to_pin || edge.toPin || "",
    wire: edge.wire || "",
    description: edge.description || "",
    compatibility_status: edge.compatibility_status || "unverified",
    reason: edge.reason || "",
    edge_style: edge.edge_style || edge.edgeStyle || "",
    edge_color_token: edge.edge_color_token || kind,
    visual_role: edge.visual_role || kind,
    show_inline_label:
      edge.show_inline_label === true ||
      edge.showInlineLabel === true,
    confidence: edge.confidence,
  };
  const connectionClass = classifyConnection(normalizedEdge);
  return {
    ...normalizedEdge,
    connection_class: connectionClass,
    semantic_connection_class: connectionClass,
  };
}

function decorateParallelEdges(edges) {
  const groups = new Map();
  edges.forEach((edge) => {
    const key = [edge.from, edge.to].sort().join("::");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(edge);
  });
  return edges.map((edge) => {
    const key = [edge.from, edge.to].sort().join("::");
    const group = groups.get(key) || [edge];
    return { ...edge, parallelIndex: group.indexOf(edge), parallelTotal: group.length };
  });
}

export function canonicalArchitectureProjection(architecture = {}) {
  const canonical = architecture?.canonical_model || architecture?.system_model || architecture?.systemModel;
  if (!canonical || typeof canonical !== "object" || !Array.isArray(canonical.components)) {
    return architecture || {};
  }
  const electricalConnections = Array.isArray(canonical.electrical_connections) && canonical.electrical_connections.length
    ? canonical.electrical_connections
    : Array.isArray(canonical.interfaces)
      ? canonical.interfaces
      : [];
  const projectedConnections = electricalConnections.map((item, index) => ({
    ...item,
    id: item?.id || `canonical_connection_${index + 1}`,
    from: item?.source_component_id || item?.from_component_id || item?.controller_component_id || item?.from || item?.source || "",
    to: item?.destination_component_id || item?.to_component_id || item?.peripheral_component_id || item?.to || item?.target || "",
    label: item?.net_name || item?.label || item?.rail_name || item?.protocol || item?.interface_type || "Interface",
    interface: item?.protocol || item?.interface || item?.interface_type || "",
    kind: item?.connection_type || item?.kind || item?.interface_type || item?.type || "data",
    wire_kind: item?.connection_type || item?.wire_kind || item?.kind || "signal",
    from_pin: item?.source_pin || item?.from_pin || item?.pin_mapping?.source_pin || "",
    to_pin: item?.destination_pin || item?.to_pin || item?.pin_mapping?.destination_pin || "",
  }));
  const canonicalValidationIssues = Array.isArray(canonical.validation_issues) ? canonical.validation_issues : null;
  const canonicalStructuralBlockers = canonicalValidationIssues
    ? canonicalValidationIssues.filter((issue) => normalizeValidationSeverity(
        issue?.severity || issue?.severity_class || issue?.level || issue?.bucket,
        issue,
      ) === "structural_blockers")
    : architecture?.structural_blockers;
  const canonicalVerificationItems = canonicalValidationIssues
    ? canonicalValidationIssues.filter((issue) => normalizeValidationSeverity(
        issue?.severity || issue?.severity_class || issue?.level || issue?.bucket,
        issue,
      ) === "verification_items")
    : Array.isArray(canonical.verification_items)
      ? canonical.verification_items
      : architecture?.verification_items;
  return {
    ...architecture,
    project_id: canonical.project_id || architecture?.project_id,
    system_revision_id: canonical.system_revision_id || architecture?.system_revision_id,
    architecture_revision: Number(canonical.revision || architecture?.architecture_revision || 1),
    system_revision: Number(canonical.revision || architecture?.system_revision || 1),
    components: canonical.components,
    materials: Array.isArray(canonical.bom_items) ? canonical.bom_items : architecture?.materials || [],
    connections: projectedConnections,
    electrical_connections: Array.isArray(canonical.electrical_connections) ? canonical.electrical_connections : [],
    interfaces: Array.isArray(canonical.interfaces) ? canonical.interfaces : [],
    power_sources: Array.isArray(canonical.power_sources) ? canonical.power_sources : [],
    power_rails: Array.isArray(canonical.power_rails) ? canonical.power_rails : [],
    firmware_modules: Array.isArray(canonical.firmware_modules) ? canonical.firmware_modules : [],
    mechanical_elements: Array.isArray(canonical.mechanical_elements) ? canonical.mechanical_elements : [],
    calculations: Array.isArray(canonical.calculations) ? canonical.calculations : [],
    requirements: Array.isArray(canonical.requirements) ? canonical.requirements : architecture?.requirements,
    structural_blockers: canonicalStructuralBlockers || [],
    verification_items: canonicalVerificationItems || [],
    validation_issues: canonicalValidationIssues || architecture?.validation_issues || [],
    verification_obligations: Array.isArray(canonical.verification_obligations) ? canonical.verification_obligations : [],
    canonical_completion_gate: canonical.completion_gate || architecture?.canonical_completion_gate || {},
    pipeline_stages: Array.isArray(canonical.pipeline_stages) ? canonical.pipeline_stages : [],
    artifact_manifests: canonical.artifact_manifests || {},
    artifact_dependency_graph: canonical.artifact_dependency_graph || {},
  };
}

export function architectureToCanvas(architecture) {
  const authoritative = canonicalArchitectureProjection(architecture);
  const hasCanonicalModel = authoritative !== architecture;
  const displayGraph =
    !hasCanonicalModel &&
    authoritative?.display_graph &&
    Array.isArray(authoritative.display_graph.nodes) &&
    Array.isArray(authoritative.display_graph.edges)
      ? authoritative.display_graph
      : null;
  const rawComponents = displayGraph?.nodes || authoritative?.components || [];
  const rawConnections =
    displayGraph?.edges ||
    (authoritative?.render_connections?.length
      ? authoritative.render_connections
      : authoritative?.connections || []);
  const materials = authoritative?.materials || [];
  const allowMaterialBackfill = displayGraph ? false : authoritative?.do_not_auto_render_materials !== true;

  const preparedComponents = layoutArchitectureComponents(rawComponents, materials, allowMaterialBackfill, rawConnections).map((component) => ({
    id: component.id,
    raw_id: component.raw_id || "",
    repeatedFrom: component.repeatedFrom || "",
    unitIndex: component.unitIndex || null,
    grouped_component_ids: component.grouped_component_ids || [],
    label: component.label || component.name || component.id,
    type: component.type || "Other",
    layer: component.layer || "other",
    display_kind: component.display_kind || component.displayKind || "",
    visual_kind: component.visual_kind || component.layout_zone || getComponentKind(component),
    layout_zone: component.layout_zone || component.visual_kind || getComponentKind(component),
    is_coordinator: Boolean(component.is_coordinator),
    role: component.role || "",
    description: component.description || "",
    quantity: component.quantity || component.graph_quantity || 1,
    voltage: component.voltage || "",
    interfaces: component.interfaces || [],
    typed_interfaces: component.typed_interfaces || [],
    capabilities: component.capabilities || [],
    constraints: component.constraints || [],
    uncertainty: component.uncertainty || [],
    pins: component.pins || [],
    part_id: component.part_id || "",
    exact_part: component.exact_part || component.exactPart || "",
    subsystem: component.subsystem || component.group || "",
    layout_role: component.layout_role || component.layoutRole || "",
    anchor_priority: component.anchor_priority,
    power_stage_order: component.power_stage_order,
    selected_status: component.selected_status || "",
    verification_status: component.verification_status || "",
    required: component.required !== false,
    optional: component.optional === true || component.required === false || component.selected_status === "optional",
    support_only: component.support_only === true,
    x: component.x,
    y: component.y,
    overview: true,
  }));

  const aliasMap = makeAliasMap(preparedComponents);
  const componentIds = new Set(preparedComponents.map((component) => component.id));
  const skippedEdges = [];
  const normalizedEdges = rawConnections
    .map((edge, index) => {
      if (!edge || typeof edge !== "object") {
        skippedEdges.push({
          id: `malformed_edge_${index + 1}`,
          from: "",
          to: "",
          reason: "Malformed edge entry",
        });
        return null;
      }
      return normalizeEdge(edge, aliasMap);
    })
    .filter(Boolean);
  const validEdges = normalizedEdges.filter((edge) => {
    if (!edge.from || !edge.to) {
      skippedEdges.push({
        id: edge.id,
        from: edge.from,
        to: edge.to,
        reason: "Missing from/to endpoint",
      });
      return false;
    }

    if (!componentIds.has(edge.from) || !componentIds.has(edge.to)) {
      skippedEdges.push({
        id: edge.id,
        from: edge.from,
        to: edge.to,
        reason: "Endpoint is not displayed",
      });
      return false;
    }

    return true;
  });
  const normalizedParallelEdges = decorateParallelEdges(validEdges);
  const layout = layoutArchitectureGraph(preparedComponents, normalizedParallelEdges);
  const components = layout.nodes;
  const edges = layout.edges;
  const degreeByNode = new Map(components.map((component) => [component.id, 0]));
  edges.forEach((edge) => {
    degreeByNode.set(edge.from, (degreeByNode.get(edge.from) || 0) + 1);
    degreeByNode.set(edge.to, (degreeByNode.get(edge.to) || 0) + 1);
  });
  const isolatedVisibleNodes = components
    .filter((component) => {
      const kind = getComponentKind(component);
      const text = componentText(component);
      const intentionallyExternal = /wireless|external|user-owned|user provided|user-provided/.test(text);
      return !["support", "dependency"].includes(kind) && !intentionallyExternal && (degreeByNode.get(component.id) || 0) === 0;
    })
    .map((component) => ({
      id: component.id,
      label: component.label,
      type: component.type,
    }));
  const backendDiagnostics = displayGraph?.diagnostics || {};
  const backendSkippedEdges = [
    ...(Array.isArray(backendDiagnostics.skipped_edges) ? backendDiagnostics.skipped_edges : []),
    ...(Array.isArray(displayGraph?.skipped_edges) ? displayGraph.skipped_edges : []),
  ];
  const mergedSkippedEdges = [...backendSkippedEdges, ...skippedEdges];
  const mergedMissingEndpoints = [
    ...(Array.isArray(backendDiagnostics.missing_endpoints) ? backendDiagnostics.missing_endpoints : []),
    ...skippedEdges.filter((edge) => edge.reason === "Missing from/to endpoint"),
  ];
  const mergedIsolatedNodes = [
    ...(Array.isArray(backendDiagnostics.isolated_nodes) ? backendDiagnostics.isolated_nodes : []),
    ...isolatedVisibleNodes,
  ];
  const edgeDegreeMap = Object.fromEntries(degreeByNode.entries());

  return {
    components,
    edges,
    diagnostics: {
      backend: backendDiagnostics,
      skippedEdges: mergedSkippedEdges,
      missingEdgeEndpoints: mergedMissingEndpoints,
      isolatedVisibleNodes: mergedIsolatedNodes,
      structuralBlockers: backendDiagnostics.structural_blockers || [],
      reviewOnlyWarnings: backendDiagnostics.review_only_warnings || [],
      edgeDegreeMap,
      backendSkippedEdges,
    },
    workflowSteps: architecture?.workflow_steps || [],
    title: architecture?.title || "Architecture",
    edgeLegend: architecture?.edge_visual_legend || {},
    bom: {
      selected: architecture?.selected_bom || [],
      external: architecture?.external_bom || [],
      unresolved: architecture?.unresolved_bom || [],
      optional: architecture?.optional_bom || [],
      alternatives: architecture?.alternative_bom || [],
      support: architecture?.support_bom || [],
    },
  };
}

export const __architectureTestables = {
  defaultEdgeLabel,
  layoutArchitectureComponents,
  normalizeZone,
};
