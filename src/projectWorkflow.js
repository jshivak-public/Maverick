function asList(value) {
  return Array.isArray(value) ? value : [];
}

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function firstText(value, keys = []) {
  if (typeof value === "string") return value.trim();
  const source = asObject(value);
  for (const key of keys) {
    const candidate = source[key];
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  }
  return "";
}

function uniqueBy(items, keyFn) {
  const seen = new Set();
  return items.filter((item) => {
    const key = keyFn(item);
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function normalizeTextItems(values, kind, keys) {
  return uniqueBy(
    asList(values)
      .map((value, index) => {
        const source = asObject(value);
        const text = firstText(value, keys);
        if (!text) return null;
        return {
          id: String(source.id || source.key || source.name || `${kind}_${index + 1}`),
          text,
          status: String(source.status || source.state || "open").toLowerCase(),
          owner: String(source.owner || source.assignee || ""),
          rationale: String(source.rationale || source.reason || source.impact || ""),
          confidence: source.confidence,
          source: String(source.source || source.source_classification || ""),
        };
      })
      .filter(Boolean),
    (item) => `${item.id}:${item.text}`,
  );
}

export function collectProjectAssumptions(architecture = {}) {
  const model = asObject(architecture.system_model || architecture.systemModel);
  const candidates = [
    ...asList(architecture.assumptions),
    ...asList(model.assumptions),
    ...asList(architecture.design_assumptions),
  ];
  return normalizeTextItems(candidates, "assumption", [
    "statement",
    "assumption",
    "text",
    "description",
    "title",
    "name",
  ]);
}

export function collectProjectRisks(architecture = {}) {
  const model = asObject(architecture.system_model || architecture.systemModel);
  const candidates = [
    ...asList(architecture.risks),
    ...asList(model.risks),
    ...asList(architecture.safety_notes),
    ...asList(architecture.safetyNotes),
  ];
  return normalizeTextItems(candidates, "risk", [
    "failure",
    "risk",
    "statement",
    "text",
    "description",
    "title",
    "name",
  ]);
}

export function collectProjectInterfaces(architecture = {}) {
  const model = asObject(architecture.system_model || architecture.systemModel);
  const candidates = [
    ...asList(architecture.interfaces),
    ...asList(model.interfaces),
    ...asList(architecture.connections),
  ];
  return uniqueBy(
    candidates
      .map((value, index) => {
        const source = asObject(value);
        const sourceName = firstText(source.source || source.from, ["name", "label", "id"])
          || String(source.source_component || source.from_component || source.source_id || source.from_id || "");
        const targetName = firstText(source.destination || source.to || source.target, ["name", "label", "id"])
          || String(source.destination_component || source.to_component || source.target_id || source.to_id || "");
        const label = firstText(value, ["name", "label", "title", "interface_name", "signal", "net_name"])
          || [sourceName, targetName].filter(Boolean).join(" → ")
          || `Interface ${index + 1}`;
        return {
          id: String(source.id || source.interface_id || source.connection_id || `interface_${index + 1}`),
          label,
          source: sourceName,
          destination: targetName,
          type: String(source.type || source.interface_type || source.protocol || source.bus || "Unspecified"),
          voltage: String(source.voltage_domain || source.voltage || source.logic_level || ""),
          status: String(source.status || source.state || "defined").toLowerCase(),
        };
      })
      .filter((item) => item.label),
    (item) => item.id,
  );
}

export function collectProjectComponents(architecture = {}) {
  const model = asObject(architecture.system_model || architecture.systemModel);
  const candidates = [
    ...asList(architecture.components),
    ...asList(model.components),
    ...asList(architecture.bom),
  ];
  return uniqueBy(
    candidates
      .map((value, index) => {
        const source = asObject(value);
        const name = firstText(value, ["name", "label", "title", "component_name", "part_name", "mpn"])
          || `Component ${index + 1}`;
        return {
          id: String(source.id || source.component_id || source.reference || `component_${index + 1}`),
          name,
          role: String(source.role || source.function || source.description || source.category || ""),
          mpn: String(source.mpn || source.manufacturer_part_number || source.part_number || ""),
          manufacturer: String(source.manufacturer || source.vendor || ""),
          status: String(source.status || source.qualification_status || "selected").toLowerCase(),
        };
      })
      .filter((item) => item.name),
    (item) => item.id,
  );
}

export function collectBuildSteps(architecture = {}) {
  const model = asObject(architecture.system_model || architecture.systemModel);
  const candidates = [
    ...asList(architecture.workflow),
    ...asList(architecture.build_plan),
    ...asList(architecture.buildPlan),
    ...asList(architecture.build_steps),
    ...asList(model.work_packages),
  ];
  return uniqueBy(
    candidates
      .map((value, index) => {
        const source = asObject(value);
        const title = firstText(value, ["title", "name", "step", "task", "description", "text"]);
        if (!title) return null;
        return {
          id: String(source.id || source.step_id || source.work_package_id || `build_step_${index + 1}`),
          title,
          status: String(source.status || source.state || "planned").toLowerCase(),
          owner: String(source.owner || source.assignee || ""),
          dependency: String(source.dependency || source.dependencies || ""),
        };
      })
      .filter(Boolean),
    (item) => item.id,
  );
}

function issueListFrom(value) {
  const source = asObject(value);
  return [
    ...asList(source.issues),
    ...asList(source.findings),
    ...asList(source.blockers),
    ...asList(source.warnings),
  ];
}

export function collectValidationIssues(projectContext = {}) {
  const architecture = asObject(projectContext.architecture);
  const validation = asObject(projectContext.validationSummary);
  const architectureValidation = asObject(architecture.validation || architecture.validation_summary);
  const candidates = [
    ...issueListFrom(validation),
    ...issueListFrom(architectureValidation),
    ...asList(architecture.validation_issues),
  ];
  return uniqueBy(
    candidates
      .map((value, index) => {
        const source = asObject(value);
        const title = firstText(value, ["title", "message", "summary", "description", "text", "rule"]);
        if (!title) return null;
        return {
          id: String(source.id || source.issue_id || source.code || source.rule_id || `issue_${index + 1}`),
          title,
          severity: String(source.severity || source.level || source.status || "warning").toLowerCase(),
          domain: String(source.domain || source.category || source.artifact || "system"),
          resolution: String(source.resolution || source.recommendation || source.fix || ""),
        };
      })
      .filter(Boolean),
    (item) => `${item.id}:${item.title}`,
  );
}


const CURRENT_CHANGE_ARTIFACT_STATUSES = new Set([
  "current", "synced", "verified", "accepted", "implemented", "complete", "updated",
  "applied", "recalculated", "regenerated", "accepted_unchanged", "unaffected",
]);
const PENDING_CHANGE_ARTIFACT_STATUSES = new Set([
  "stale", "out_of_date", "requires_review", "requires_regeneration", "blocked", "failed",
  "not_generated", "invalidated", "substitution_required", "unchanged_requires_acceptance",
  "unaffected_requires_acceptance", "still_valid_requires_acceptance",
]);

export function normalizeChangeArtifactId(value) {
  const raw = String(value?.artifact_type || value?.id || value?.artifact || value?.artifact_id || value?.name || value || "")
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, "_");
  if (!raw) return "";
  if (raw.includes("power_budget")) return "power_budget";
  if (raw.includes("mass_estimate") || raw === "mass") return "mass_estimate";
  if (raw.includes("flight_time") || raw.includes("endurance_test")) return "flight_time_test";
  if (raw.includes("schematic")) return "schematic";
  if (raw.includes("firmware") || raw.includes("software") || raw.includes("code")) return "software_workspace";
  if (raw.includes("prototype") || raw.includes("physical") || raw.includes("cad") || raw.includes("mechanical")) return "virtual_prototype";
  if (raw === "bom" || raw.includes("bill_of_material")) return "bom";
  if (raw.includes("build_plan") || raw.includes("build_instruction")) return "build_plan";
  if (raw.includes("test_plan") || raw === "verification") return "test_plan";
  if (raw.includes("cost_estimate")) return "cost_estimate";
  if (raw.includes("architecture") || raw.includes("requirement") || raw.includes("system_map")) return "architecture";
  return raw;
}

function collectChangeArtifactIds(latestChange = null) {
  const source = asObject(latestChange);
  const history = asObject(source.history_record);
  const impact = asObject(source.impact_analysis);
  const candidates = [
    ...asList(source.affected_artifacts),
    ...asList(impact.affected_artifacts),
    ...asList(history.artifacts_changed),
    ...asList(history.affected_artifacts),
    ...Object.keys(asObject(source.synchronized_artifacts)),
  ];
  return uniqueBy(
    candidates.map(normalizeChangeArtifactId).filter(Boolean),
    (item) => item,
  );
}

function propagationGraphFrom(summary = {}, latestChange = null, preview = null) {
  const candidates = [
    asObject(asObject(preview).synchronization_plan).propagation_graph,
    asObject(preview).change_propagation_graph,
    asObject(latestChange).change_propagation_graph,
    asObject(asObject(latestChange).history_record).change_propagation_graph,
    asObject(asObject(latestChange).synchronized_artifacts).change_propagation_graph,
    summary.changePropagationGraph,
    summary.propagationGraph,
  ];
  return candidates.map(asObject).find((graph) => asList(graph.nodes).length) || null;
}

function propagationSection(artifactType) {
  const id = normalizeChangeArtifactId(artifactType);
  if (id === "schematic") return "connections";
  if (id === "software_workspace") return "software_workspace";
  if (id === "virtual_prototype") return "virtual_prototype";
  if (id === "architecture") return "architecture";
  if (id === "bom") return "bom";
  if (id === "build_plan") return "build_plan";
  if (id === "test_plan" || id === "flight_time_test") return "verification";
  return "implementation";
}

function normalizePropagationNode(node, revision) {
  const source = asObject(node);
  const artifactType = String(source.artifact_type || source.artifact || source.id || "artifact");
  const id = normalizeChangeArtifactId(artifactType);
  return {
    ...source,
    id,
    propagationNodeId: String(source.id || `artifact:${artifactType}`),
    artifactType,
    label: String(source.label || artifactType.replaceAll("_", " ")),
    section: propagationSection(artifactType),
    status: String(source.status || "requires_review").toLowerCase(),
    resolution: String(source.resolution || "pending").toLowerCase(),
    terminal: Boolean(source.terminal),
    affected: source.affected !== false,
    reason: String(source.reason || ""),
    allowedResolutions: asList(source.allowed_resolutions).map(String),
    sourceRevision: Number(source.source_revision || 0) || null,
    targetRevision: Number(source.target_revision || revision || 0) || null,
    artifactRevisionId: String(source.artifact_revision_id || ""),
    exists: Boolean(source.artifact_revision_id || source.source_revision),
  };
}

export function summarizeChangeSynchronization(summary = {}, latestChange = null, preview = null) {
  const artifacts = asList(summary?.artifacts);
  const artifactById = new Map(artifacts.map((artifact) => [normalizeChangeArtifactId(artifact), artifact]));
  const revision = Number(
    latestChange?.design_revision_after
      || latestChange?.revision
      || summary?.revision
      || 0,
  ) || 0;
  const graph = propagationGraphFrom(summary, latestChange, preview);

  if (graph) {
    const nodes = asList(graph.nodes).map(asObject);
    const rootNodes = nodes.filter((node) => node.node_type === "change");
    const displayArtifacts = nodes
      .filter((node) => node.node_type !== "change")
      .map((node) => normalizePropagationNode(node, revision));
    const affectedArtifacts = displayArtifacts.filter((artifact) => artifact.affected !== false);
    const unaffectedArtifacts = displayArtifacts.filter((artifact) => artifact.affected === false);
    const pendingArtifacts = affectedArtifacts.filter((artifact) => !artifact.terminal);
    const unresolvedArtifacts = affectedArtifacts.filter((artifact) => artifact.resolution === "unresolved");
    const graphSummary = asObject(graph.summary);
    const complete = preview ? false : Boolean(graphSummary.complete ?? (pendingArtifacts.length === 0));
    const allCurrent = preview ? false : Boolean(graphSummary.all_current ?? (complete && unresolvedArtifacts.length === 0));
    return {
      state: preview ? "review" : String(graphSummary.state || (complete ? (unresolvedArtifacts.length ? "resolved_with_unresolved" : "resolved") : "pending")),
      complete,
      allCurrent,
      revision: Number(graph.revision || revision) || revision,
      totalCount: affectedArtifacts.length,
      completedCount: Math.max(0, affectedArtifacts.length - pendingArtifacts.length),
      unresolvedCount: unresolvedArtifacts.length,
      displayArtifacts,
      affectedArtifacts,
      unaffectedArtifacts,
      pendingArtifacts,
      unresolvedArtifacts,
      rootNodes,
      graph,
    };
  }

  if (preview) {
    return {
      state: "review",
      complete: false,
      allCurrent: false,
      revision,
      totalCount: 0,
      completedCount: 0,
      unresolvedCount: 0,
      displayArtifacts: [],
      affectedArtifacts: [],
      unaffectedArtifacts: [],
      pendingArtifacts: [],
      unresolvedArtifacts: [],
      rootNodes: [],
      graph: null,
    };
  }
  if (!latestChange) {
    return {
      state: "idle",
      complete: false,
      allCurrent: false,
      revision,
      totalCount: 0,
      completedCount: 0,
      unresolvedCount: 0,
      displayArtifacts: [],
      affectedArtifacts: [],
      unaffectedArtifacts: [],
      pendingArtifacts: [],
      unresolvedArtifacts: [],
      rootNodes: [],
      graph: null,
    };
  }

  const explicitIds = collectChangeArtifactIds(latestChange).filter((id) => id !== "architecture");
  const fallbackIds = artifacts
    .filter((artifact) => artifact?.id !== "architecture" && PENDING_CHANGE_ARTIFACT_STATUSES.has(String(artifact?.status || "").toLowerCase()))
    .map(normalizeChangeArtifactId)
    .filter(Boolean);
  const affectedIds = explicitIds.length ? explicitIds : fallbackIds;
  const affectedArtifacts = affectedIds
    .map((id) => artifactById.get(id) || { id, label: String(id).replaceAll("_", " "), status: "not_generated", exists: false })
    .filter(Boolean);
  const pendingArtifacts = affectedArtifacts.filter((artifact) =>
    !CURRENT_CHANGE_ARTIFACT_STATUSES.has(String(artifact?.status || "").toLowerCase()),
  );
  const complete = pendingArtifacts.length === 0;

  return {
    state: complete ? "resolved" : "pending",
    complete,
    allCurrent: complete,
    revision,
    totalCount: affectedArtifacts.length,
    completedCount: Math.max(0, affectedArtifacts.length - pendingArtifacts.length),
    unresolvedCount: 0,
    displayArtifacts: affectedArtifacts,
    affectedArtifacts,
    unaffectedArtifacts: [],
    pendingArtifacts,
    unresolvedArtifacts: [],
    rootNodes: [],
    graph: null,
  };
}

export function collectRevisionHistory(architecture = {}, latestChange = null) {
  const model = asObject(architecture.system_model || architecture.systemModel);
  const candidates = [
    ...asList(architecture.revision_history),
    ...asList(architecture.revisions),
    ...asList(model.revisions),
  ];
  const normalized = candidates
    .map((value, index) => {
      const source = asObject(value);
      const revision = Number(source.revision || source.revision_number || source.design_revision || source.number || 0);
      return {
        id: String(source.id || source.revision_id || `revision_${revision || index + 1}`),
        revision: revision || null,
        title: firstText(value, ["title", "summary", "message", "description", "intent_summary"]) || `System revision ${revision || index + 1}`,
        status: String(source.status || source.state || "accepted").toLowerCase(),
        createdAt: String(source.created_at || source.timestamp || source.date || ""),
      };
    })
    .filter((item) => item.title);

  if (latestChange) {
    const revision = Number(latestChange.design_revision_after || latestChange.revision || 0) || null;
    normalized.unshift({
      id: `latest_${revision || "change"}`,
      revision,
      title: String(latestChange.message || latestChange.intent_summary || "Latest approved change"),
      status: String(latestChange.status || "candidate").toLowerCase(),
      createdAt: String(latestChange.created_at || ""),
    });
  }

  return uniqueBy(normalized, (item) => `${item.revision || "x"}:${item.title}`)
    .sort((left, right) => Number(right.revision || 0) - Number(left.revision || 0));
}

export function projectWorkflowIssueCount(projectContext = {}) {
  return collectValidationIssues(projectContext).filter((issue) =>
    ["blocker", "blocking", "error", "critical", "high"].includes(issue.severity),
  ).length;
}
