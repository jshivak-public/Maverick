const asArray = (value) => Array.isArray(value) ? value : [];
const asObject = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : {};
const text = (value) => String(value ?? "").replace(/\s+/g, " ").trim();
const token = (value) => text(value).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");

function requirementStatement(requirement = {}) {
  return text(requirement.statement || requirement.description || requirement.title || requirement.label || requirement.text || requirement.id);
}

export function requirementMergeKey(requirement = {}) {
  const condition = asObject(requirement.condition);
  const subject = token(requirement.subject || condition.subject || "functional_capability");
  const operator = text(requirement.operator || condition.operator || "supports");
  const value = requirement.value ?? condition.value ?? null;
  const unit = text(requirement.unit || condition.unit || "none").toLowerCase();
  if (value !== null && value !== "" && typeof value !== "object") {
    return `${subject}|${operator}|${String(value).toLowerCase()}|${unit}`;
  }
  return `${subject}|${token(requirementStatement(requirement)).slice(0, 120)}`;
}

function normalizeIncomingRequirement(requirement = {}, index = 0, revision = 1) {
  const statement = requirementStatement(requirement) || `Derived requirement ${index + 1}`;
  const subject = token(requirement.subject || requirement.condition?.subject || "functional_capability") || "functional_capability";
  const operator = text(requirement.operator || requirement.condition?.operator || (subject === "functional_capability" ? "supports" : "="));
  const unit = text(requirement.unit || requirement.condition?.unit || "none") || "none";
  const value = requirement.value ?? requirement.condition?.value ?? null;
  const id = token(requirement.id || `req_user_${subject}_${index + 1}`) || `req_user_${index + 1}`;
  const inferred = requirement.inferred !== false && String(requirement.inference_kind || "implied").toLowerCase() !== "explicit";
  return {
    ...requirement,
    id,
    title: text(requirement.title || statement),
    label: text(requirement.label || requirement.title || statement),
    statement,
    description: text(requirement.description || statement),
    subject,
    operator,
    value,
    unit,
    tolerance: requirement.tolerance ?? null,
    condition: { subject, operator, value, unit, tolerance: requirement.tolerance ?? null },
    priority: text(requirement.priority || "required").toLowerCase(),
    source: "user",
    provenance: "user_derived",
    source_state: inferred ? "inferred_from_user" : "user_specified",
    inferred,
    inference_kind: inferred ? "implied" : "explicit",
    inference_reason: text(requirement.inference_reason || (inferred ? "Implied by the user's stated use case." : "Explicitly stated by the user.")),
    status: "proposed",
    confidence: Math.max(0, Math.min(1, Number(requirement.confidence ?? (inferred ? 0.72 : 0.98)) || 0.72)),
    acceptance_criteria: requirement.acceptance_criteria || requirement.acceptanceCriteria || null,
    verification_method: text(requirement.verification_method || requirement.verificationMethod || ""),
    revision_introduced: requirement.revision_introduced || revision,
    linked_functions: asArray(requirement.linked_functions || requirement.function_ids),
    linked_verification_obligations: asArray(requirement.linked_verification_obligations || requirement.verification_obligation_ids),
  };
}

function requirementNode(requirement) {
  return {
    id: `system_${requirement.id}`,
    domain: "requirements",
    kind: "requirement",
    label: requirement.title || requirement.statement,
    summary: requirement.description || requirement.statement,
    specifications: {
      subject: requirement.subject,
      operator: requirement.operator,
      value: requirement.value,
      unit: requirement.unit,
      tolerance: requirement.tolerance,
    },
    requirement_ids: [requirement.id],
    verification_status: "unverified",
    unresolved_questions: requirement.inferred ? [requirement.inference_reason] : [],
    source: "user",
    provenance: "user_derived",
    confidence: requirement.confidence,
    status: "proposed",
    render_in_map: true,
  };
}

export function mergeExtractedRequirements(architecture, incomingRequirements, { revision = 1 } = {}) {
  const source = asObject(architecture);
  const existing = asArray(source.requirements).length
    ? asArray(source.requirements)
    : asArray(source.system_model?.requirements);
  const merged = [...existing];
  const existingKeys = new Map(merged.map((item, index) => [requirementMergeKey(item), index]));
  const added = [];

  asArray(incomingRequirements).forEach((raw, index) => {
    const normalized = normalizeIncomingRequirement(raw, index, revision);
    const key = requirementMergeKey(normalized);
    if (existingKeys.has(key)) {
      const existingIndex = existingKeys.get(key);
      const current = merged[existingIndex];
      if (["draft", "proposed", "needs_review"].includes(String(current?.status || "").toLowerCase())) {
        merged[existingIndex] = {
          ...current,
          confidence: Math.max(Number(current?.confidence || 0), normalized.confidence),
          inference_reason: current?.inference_reason || normalized.inference_reason,
        };
      }
      return;
    }
    existingKeys.set(key, merged.length);
    merged.push(normalized);
    added.push(normalized);
  });

  if (!added.length) return { architecture: source, added: [] };

  const systemModel = { ...asObject(source.system_model), requirements: merged };
  const planningContract = { ...asObject(source.planning_contract), requirements: merged };
  const systemMap = { ...asObject(source.system_map) };
  const mapNodes = [...asArray(systemMap.nodes)];
  const nodeRequirementIds = new Set(mapNodes.flatMap((node) => asArray(node?.requirement_ids)));
  added.forEach((requirement) => {
    if (!nodeRequirementIds.has(requirement.id)) mapNodes.push(requirementNode(requirement));
  });

  return {
    architecture: {
      ...source,
      requirements: merged,
      planning_contract: planningContract,
      system_model: systemModel,
      system_map: { ...systemMap, version: Math.max(1, Number(systemMap.version || 0)), nodes: mapNodes },
    },
    added,
  };
}
