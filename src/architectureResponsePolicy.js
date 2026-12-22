export const ARCHITECTURE_RECOVERY_STATES = Object.freeze({
  AUTOMATED_REPAIR_IN_PROGRESS: "AUTOMATED_REPAIR_IN_PROGRESS",
  WAITING_FOR_USER_DECISION: "WAITING_FOR_USER_DECISION",
  WAITING_FOR_EXTERNAL_EVIDENCE: "WAITING_FOR_EXTERNAL_EVIDENCE",
  AUTOMATED_REPAIR_EXHAUSTED: "AUTOMATED_REPAIR_EXHAUSTED",
  CANONICAL_READY: "CANONICAL_READY",
});

export function architectureHasUsableGraph(architecture) {
  if (!architecture || typeof architecture !== "object") return false;
  const components = Array.isArray(architecture.components) ? architecture.components : [];
  const connections = Array.isArray(architecture.connections) ? architecture.connections : [];
  if (components.length === 0) return false;
  return components.length === 1 || connections.length > 0;
}

// Streaming candidates and the authoritative final architecture can have the
// same graph while carrying different release authority.  The fingerprint must
// therefore include canonical/release state, not only component counts and
// blockers.  Otherwise the final packet is mistaken for a duplicate and the UI
// keeps the earlier unreleased working snapshot.
export function architectureStreamFingerprint(architecture) {
  if (!architecture || typeof architecture !== "object") return "";
  const blockers = Array.isArray(architecture.structural_blockers)
    ? architecture.structural_blockers.map((issue) => [
        issue?.rule_id || issue?.code || issue?.id || "",
        issue?.subject_id || issue?.component_id || issue?.connection_id || "",
      ])
    : [];
  const model = architecture.canonical_model || architecture.system_model || architecture.systemModel || null;
  const modelGate = model?.completion_gate || null;
  const projectedGate = architecture.canonical_completion_gate || null;
  const metadata = model?.projection_metadata || null;
  return JSON.stringify({
    revision: Number(architecture.architecture_revision || 0),
    state: architecture.lifecycle_state || architecture.candidate_state || architecture.design_status || "",
    components: Array.isArray(architecture.components) ? architecture.components.length : 0,
    connections: Array.isArray(architecture.connections) ? architecture.connections.length : 0,
    blockers,
    repairs: Array.isArray(architecture.repair_log) ? architecture.repair_log.length : 0,
    repairInProgress: architecture.repair_in_progress === true,
    recoveryState: String(architecture.recovery_state || ""),
    commitAllowed: architecture.commit_allowed === true,
    buildable: architecture.buildable === true,
    downstreamAllowed: architecture.downstream_generation_allowed === true,
    canonicalSchema: String(model?.schema_version || ""),
    canonicalRevision: Number(model?.revision || 0),
    canonicalStatus: String(model?.status || ""),
    canonicalValidationStatus: String(metadata?.validation_status || ""),
    canonicalDownstreamAllowed: metadata?.downstream_generation_allowed === true,
    modelGateComplete: modelGate?.complete === true,
    modelGateBlockers: Number(modelGate?.blocker_count || 0),
    modelGateErrors: Number(modelGate?.error_count || 0),
    projectedGateComplete: projectedGate?.complete === true,
    projectedGateBlockers: Number(projectedGate?.blocker_count || 0),
    projectedGateErrors: Number(projectedGate?.error_count || 0),
  });
}

export function architectureStructuralBlockers(architecture) {
  if (!architecture || typeof architecture !== "object") return [];
  const explicit = Array.isArray(architecture.structural_blockers)
    ? architecture.structural_blockers.filter(Boolean)
    : [];
  const canonicalIssues = architecture?.canonical_model?.validation_issues
    || architecture?.system_model?.validation_issues
    || architecture?.validation_issues
    || [];
  const canonicalBlockers = Array.isArray(canonicalIssues)
    ? canonicalIssues.filter((issue) => {
        if (!issue || typeof issue !== "object") return false;
        if (issue.blocking === true || issue.blocks_buildability === true) return true;
        const severity = String(issue.severity || issue.severity_class || issue.level || "")
          .trim()
          .toLowerCase()
          .replace(/[\s-]+/g, "_");
        return ["structural", "structural_blocker", "structural_blockers", "blocker", "blocking", "error", "critical"].includes(severity);
      })
    : [];
  const seen = new Set();
  return [...explicit, ...canonicalBlockers].filter((issue) => {
    const key = typeof issue === "object"
      ? `${issue.rule_id || issue.code || issue.id || "blocker"}:${issue.subject_id || issue.component_id || issue.message || ""}`
      : String(issue);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function architectureCanDisplay(architecture) {
  if (!architectureHasUsableGraph(architecture)) return false;
  return !["generation_error", "generation_failed", "schema_error"].includes(
    String(architecture?.design_status || ""),
  );
}

const CURRENT_CANONICAL_ARCHITECTURE_SCHEMA_VERSION = "7.0";

function completeCanonicalGate(gate) {
  return Boolean(
    gate
      && typeof gate === "object"
      && !Array.isArray(gate)
      && gate.complete === true
      && Number(gate.blocker_count || 0) === 0
      && Number(gate.error_count || 0) === 0
      && gate.all_must_requirements_have_implementation === true
      && gate.all_must_requirements_have_verification === true
      && gate.canonical_model_schema_valid === true,
  );
}

export function architectureHasCurrentCanonicalAuthority(architecture) {
  if (!architecture || typeof architecture !== "object") return false;
  const model = architecture.canonical_model || architecture.system_model;
  if (!model || typeof model !== "object" || Array.isArray(model)) return false;
  if (String(model.schema_version || "") !== CURRENT_CANONICAL_ARCHITECTURE_SCHEMA_VERSION) return false;
  if (String(model.status || "") !== "complete") return false;

  const revision = Number(model.revision);
  const metadata = model.projection_metadata;
  if (!Number.isInteger(revision) || revision < 1) return false;
  if (!metadata || typeof metadata !== "object" || Array.isArray(metadata)) return false;
  if (Number(metadata.canonical_revision) !== revision) return false;
  if (String(metadata.validation_status || "") !== "complete") return false;
  if (metadata.downstream_generation_allowed !== true) return false;

  // The completion gate persisted with the canonical model is authoritative.
  // A top-level projection may mirror it, but cannot replace or contradict it.
  const modelGate = model.completion_gate;
  const projectedGate = architecture.canonical_completion_gate;
  if (!completeCanonicalGate(modelGate)) return false;
  if (projectedGate !== undefined && !completeCanonicalGate(projectedGate)) return false;
  return true;
}

export function architectureCanCommit(architecture) {
  if (!architectureCanDisplay(architecture)) return false;
  if (architectureStructuralBlockers(architecture).length > 0) return false;
  // Saved legacy graphs may remain viewable, but they are never silently
  // reinterpreted as newly validated. Promotion requires an explicit backend
  // release decision from the current canonical gate.
  if (architecture.commit_allowed !== true || architecture.buildable === false) return false;
  if (!architectureHasCurrentCanonicalAuthority(architecture)) return false;
  const state = String(architecture.lifecycle_state || architecture.candidate_state || "").trim();
  if (["blocked_candidate", "working_architecture"].includes(state)) return false;
  const gate = architecture.canonical_completion_gate || architecture?.canonical_model?.completion_gate || architecture?.system_model?.completion_gate;
  if (gate && typeof gate === "object" && Object.keys(gate).length) {
    if (gate.complete !== true || Number(gate.blocker_count || 0) > 0 || Number(gate.error_count || 0) > 0) return false;
  }
  return !["needs_structural_fix", "architecture_has_unresolved_blockers"].includes(String(architecture.design_status || ""));
}

export function markArchitectureCommitted(architecture, { revision, committedAt } = {}) {
  if (!architectureCanCommit(architecture)) return null;
  const next = {
    ...architecture,
    lifecycle_state: "committed_architecture",
    candidate_state: "buildable_unverified",
    design_status: "committed_architecture",
    status_label: Array.isArray(architecture.verification_items) && architecture.verification_items.length
      ? "Committed — verification pending"
      : "Committed architecture",
    readiness_level: Array.isArray(architecture.verification_items) && architecture.verification_items.length
      ? "Committed — verification pending"
      : "Committed architecture",
    committed_at: committedAt || new Date().toISOString(),
    commit_allowed: true,
    active_revision_replacement_allowed: true,
    workspace_display_allowed: true,
    downstream_generation_allowed: true,
    buildable: true,
    blocked: false,
    render_mode: "normal",
    structural_blocker_count: 0,
    resolution_ledger: [],
    repair_in_progress: false,
    automatic_repair_in_progress: false,
    recovery_state: ARCHITECTURE_RECOVERY_STATES.CANONICAL_READY,
  };
  if (Number.isFinite(Number(revision)) && Number(revision) > 0) {
    next.architecture_revision = Number(revision);
  }
  delete next.candidate_preservation_policy;

  for (const key of ["system_model", "canonical_model", "systemModel"]) {
    const model = next[key];
    if (!model || typeof model !== "object" || Array.isArray(model)) continue;
    next[key] = {
      ...model,
      projection_metadata: {
        ...(model.projection_metadata || {}),
        downstream_generation_allowed: true,
        architecture_lifecycle_state: "committed_architecture",
      },
    };
  }
  return next;
}

export function markArchitectureWorking(architecture, { revision } = {}) {
  if (!architectureCanDisplay(architecture)) return null;
  if (architectureCanCommit(architecture)) {
    return markArchitectureCommitted(architecture, { revision });
  }
  const blockers = architectureStructuralBlockers(architecture);
  const next = {
    ...architecture,
    lifecycle_state: "working_architecture",
    candidate_state: "working_architecture",
    design_status: "needs_structural_fix",
    status_label: String(architecture?.status_label || "").startsWith("Working architecture — repair")
      ? architecture.status_label
      : blockers.length
        ? `Working architecture — ${blockers.length} structural blocker${blockers.length === 1 ? "" : "s"}`
        : "Working architecture — validation pending",
    readiness_level: "Working architecture — not buildable",
    commit_allowed: false,
    active_revision_replacement_allowed: architecture?.active_revision_replacement_allowed !== false,
    workspace_display_allowed: true,
    downstream_generation_allowed: false,
    buildable: false,
    blocked: true,
    render_mode: "working",
    structural_blocker_count: blockers.length,
    recovery_state: architecture?.recovery_state || ARCHITECTURE_RECOVERY_STATES.AUTOMATED_REPAIR_IN_PROGRESS,
    automatic_repair_in_progress: architecture?.automatic_repair_in_progress === true || architecture?.repair_in_progress === true,
  };
  if (Number.isFinite(Number(revision)) && Number(revision) > 0) {
    next.architecture_revision = Number(revision);
  }
  for (const key of ["system_model", "canonical_model", "systemModel"]) {
    const model = next[key];
    if (!model || typeof model !== "object" || Array.isArray(model)) continue;
    next[key] = {
      ...model,
      projection_metadata: {
        ...(model.projection_metadata || {}),
        downstream_generation_allowed: false,
        architecture_lifecycle_state: "working_architecture",
      },
    };
  }
  return next;
}

const DOWNSTREAM_RELEASE_STATES = new Set([
  "buildable_unverified",
  "committed_architecture",
]);

export function architectureAllowsDownstreamGeneration(architecture) {
  if (!architectureCanCommit(architecture)) return false;
  const state = String(
    architecture?.lifecycle_state || architecture?.candidate_state || "",
  ).trim();
  // A zero-blocker buildable_unverified candidate is intentionally allowed to
  // seed schematic, firmware, and physical-design work. "Unverified" means
  // physical/test evidence is still pending; it does not mean the architecture
  // lacks verification obligations or is structurally unsafe. The backend
  // release contract explicitly authorizes this state with
  // downstream_generation_allowed=true.
  const model = architecture?.canonical_model || architecture?.system_model || architecture?.systemModel || null;
  const explicitReleaseFlag = architecture?.downstream_generation_allowed;
  const backendAuthorized = explicitReleaseFlag === false
    ? false
    : explicitReleaseFlag === true
      ? true
      : model?.projection_metadata?.downstream_generation_allowed === true;
  return Boolean(
    backendAuthorized
      && DOWNSTREAM_RELEASE_STATES.has(state),
  );
}

export function architectureAllowsDraftGeneration(architecture) {
  if (!architectureHasUsableGraph(architecture)) return false;
  const status = String(
    architecture?.design_status
      || architecture?.lifecycle_state
      || architecture?.candidate_state
      || "",
  ).trim().toLowerCase();
  return !new Set(["generation_error", "generation_failed", "schema_error"]).has(status);
}

export function architectureIsBlockedCandidate(architecture) {
  const state = String(architecture?.candidate_state || architecture?.lifecycle_state || "");
  return Boolean(
    architectureCanDisplay(architecture) &&
      (!architectureCanCommit(architecture) || ["blocked_candidate", "working_architecture"].includes(state)),
  );
}

export function shouldRunIndependentArchitectureReview({ requestMode, finalData, autoReview = false }) {
  return Boolean(
    autoReview === true &&
      requestMode === "agent" &&
      finalData?.mode === "architecture" &&
      architectureCanCommit(finalData?.architecture),
  );
}

export function shouldApplyArchitectureResponse({ requestMode, finalData, architecture }) {
  return Boolean(
    requestMode === "agent" &&
      finalData?.mode === "architecture" &&
      architectureCanDisplay(architecture),
  );
}
