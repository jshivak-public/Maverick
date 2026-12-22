export const AUDITOR_CATEGORIES = [
  "automatically_repairable",
  "repairable_after_lookup",
  "requires_user_decision",
  "requires_physical_test",
  "not_applicable_or_false_positive",
];

export const EMPTY_AUDITOR_STATE = Object.freeze({
  status: "idle",
  currentRunId: "",
  lastRun: null,
  runs: [],
  issues: [],
  operations: [],
  selectedOperationIds: [],
  evidenceRecords: [],
  lookupRequests: [],
  userDecisions: [],
  physicalTestRequirements: [],
  operationResults: [],
  chatMessages: [],
  attachments: [],
  pendingProposal: null,
  pendingDecision: null,
  recoveryReplanRequired: false,
  activeIssueId: "",
  progress: [],
  error: "",
  updatedAt: 0,
});

function list(value) {
  return Array.isArray(value) ? value : [];
}

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function text(value) {
  return String(value || "").trim();
}

export function normalizeAuditorState(value = {}) {
  const source = object(value);
  const runs = list(source.runs).filter((item) => item && typeof item === "object");
  const lastRun = source.lastRun && typeof source.lastRun === "object"
    ? source.lastRun
    : runs[runs.length - 1] || null;
  const issues = list(source.issues);
  const operations = list(source.operations);
  const availableIds = new Set(operations.map((operation) => text(operation?.operation_id)).filter(Boolean));
  const selected = list(source.selectedOperationIds)
    .map(text)
    .filter((id) => id && availableIds.has(id));
  return {
    ...EMPTY_AUDITOR_STATE,
    ...source,
    status: text(source.status) || "idle",
    currentRunId: text(source.currentRunId || source.auditor_run_id),
    lastRun,
    runs,
    issues,
    operations,
    selectedOperationIds: selected,
    evidenceRecords: list(source.evidenceRecords || source.evidence_records),
    lookupRequests: list(source.lookupRequests || source.lookup_requests),
    userDecisions: list(source.userDecisions || source.user_decisions),
    physicalTestRequirements: list(source.physicalTestRequirements || source.physical_test_requirements),
    operationResults: list(source.operationResults || source.operation_results),
    chatMessages: list(source.chatMessages || source.chat_messages),
    attachments: list(source.attachments),
    pendingProposal: source.pendingProposal && typeof source.pendingProposal === "object" ? source.pendingProposal : null,
    pendingDecision: source.pendingDecision && typeof source.pendingDecision === "object" ? source.pendingDecision : null,
    recoveryReplanRequired: Boolean(source.recoveryReplanRequired),
    activeIssueId: text(source.activeIssueId || source.active_issue_id),
    progress: list(source.progress),
    error: text(source.error),
    updatedAt: Number(source.updatedAt) || 0,
  };
}

export function isAuditorApprovalIntent(value) {
  const message = text(value).toLowerCase();
  if (!message) return false;
  if (/\b(?:do not|don't|dont|cancel|not yet|hold off|wait)\b/.test(message)) return false;
  return /\b(?:approve|approved|approval|apply|proceed|go ahead|make (?:the|this) fix|make (?:the|this) change|do it|yes)\b/.test(message);
}

export function isAuditorDismissIntent(value) {
  const message = text(value).toLowerCase();
  return /\b(?:cancel|not now|don't apply|do not apply|reject|dismiss)\b/.test(message);
}

export function auditorStateFromResponse(previous, response, { status = "complete" } = {}) {
  const current = normalizeAuditorState(previous);
  const payload = object(response);
  const runId = text(payload.auditor_run_id || current.currentRunId);
  const isResolution = Boolean(payload.issue_counts_before || payload.operation_results || payload.remaining_issues);
  const runSummary = isResolution
    ? {
        auditor_run_id: runId,
        design_revision_before: payload.design_revision_before,
        design_revision_after: payload.design_revision_after ?? payload.updated_revision,
        status: payload.status,
        started_at: payload.started_at,
        completed_at: payload.completed_at,
        issue_counts_before: payload.issue_counts_before || payload.before_validation?.issue_counts || {},
        issue_counts_after: payload.issue_counts_after || payload.after_validation?.issue_counts || payload.validation_counts || {},
        automatically_resolved: Number(payload.automatically_resolved || 0),
        evidence_resolved: Number(payload.evidence_resolved || 0),
        initial_repair_group_count: Number(payload.initial_repair_group_count || 0),
        final_repair_group_count: Number(payload.final_repair_group_count || 0),
        resolved_repair_group_count: Number(payload.resolved_repair_group_count || 0),
        requires_user_decision: Number(payload.requires_user_decision || 0),
        requires_physical_test: Number(payload.requires_physical_test || 0),
        rejected_operations: Number(payload.rejected_operations || 0),
        operations: list(payload.operation_results || payload.operations),
      }
    : null;
  const runs = [...current.runs];
  if (runSummary?.auditor_run_id) {
    const index = runs.findIndex((run) => run?.auditor_run_id === runSummary.auditor_run_id);
    if (index >= 0) runs[index] = runSummary;
    else runs.push(runSummary);
  }
  const hasRemainingIssues = Object.prototype.hasOwnProperty.call(payload, "remaining_issues");
  const hasIssues = Object.prototype.hasOwnProperty.call(payload, "issues");
  const issues = hasRemainingIssues
    ? list(payload.remaining_issues)
    : hasIssues
      ? list(payload.issues)
      : current.issues;
  const issueOperations = issues.flatMap((issue) => list(issue?.proposed_operations));
  const responseOperations = list(payload.operations).filter((item) => text(item?.operation_id));
  const operations = issueOperations.length ? issueOperations : responseOperations;
  const requestedSelected = list(payload.selected_safe_operation_ids).map(text).filter(Boolean);
  return normalizeAuditorState({
    ...current,
    status,
    currentRunId: runId,
    lastRun: runSummary || current.lastRun,
    runs,
    issues,
    operations,
    selectedOperationIds: requestedSelected.length
      ? requestedSelected
      : current.selectedOperationIds.filter((id) => operations.some((operation) => operation?.operation_id === id)),
    evidenceRecords: payload.evidence_records ?? current.evidenceRecords,
    lookupRequests: payload.lookup_requests ?? current.lookupRequests,
    userDecisions: payload.user_decisions ?? current.userDecisions,
    physicalTestRequirements: payload.physical_test_requirements ?? current.physicalTestRequirements,
    operationResults: payload.operation_results ?? current.operationResults,
    error: "",
    updatedAt: Date.now(),
  });
}

export function architectureForAudit({
  architectureModel,
  nodes = [],
  edges = [],
  materials = [],
  title = "Architecture",
  assumptions = [],
  safetyNotes = [],
  revision = 1,
} = {}) {
  if (architectureModel && typeof architectureModel === "object") {
    const canonical = architectureModel.system_model || architectureModel.systemModel;
    if (canonical && typeof canonical === "object" && Array.isArray(canonical.components)) {
      const interfaces = Array.isArray(canonical.interfaces) ? canonical.interfaces : [];
      return {
        ...architectureModel,
        project_id: canonical.project_id || architectureModel.project_id,
        system_revision_id: canonical.system_revision_id || architectureModel.system_revision_id,
        architecture_revision: Number(canonical.revision || revision || 1),
        system_revision: Number(canonical.revision || revision || 1),
        components: canonical.components.map((component) => ({
          ...component,
          part_id: component?.part_id || component?.bom_part_id || component?.bom_item_id || component?._source_material_id || "",
        })),
        materials: Array.isArray(canonical.bom_items)
          ? canonical.bom_items.map((item, index) => ({
              ...item,
              id: item?.id || item?.bom_item_id || `canonical_bom_${index + 1}`,
            }))
          : architectureModel.materials,
        connections: interfaces.map((item, index) => ({
          ...item,
          id: item?.id || `canonical_interface_${index + 1}`,
          from: item?.from_component_id || item?.from || item?.source || "",
          to: item?.to_component_id || item?.to || item?.target || "",
          label: item?.label || item?.rail_name || item?.protocol || item?.interface_type || "Interface",
          interface: item?.protocol || item?.interface || item?.interface_type || "",
          kind: item?.kind || item?.interface_type || item?.type || "data",
        })),
        requirements: Array.isArray(canonical.requirements) ? canonical.requirements : architectureModel.requirements,
        verification_items: Array.isArray(canonical.verification_items) ? canonical.verification_items : architectureModel.verification_items,
        artifact_manifests: canonical.artifact_manifests || {},
        artifact_dependency_graph: canonical.artifact_dependency_graph || {},
        is_authoritative: true,
        authority_status: "canonical_system_revision",
      };
    }
    if (Array.isArray(architectureModel.components)) {
      return {
        ...architectureModel,
        architecture_revision: Number(revision) || Number(architectureModel.architecture_revision) || 1,
      };
    }
  }
  const components = list(nodes).map((node) => ({
    id: text(node.raw_id || node.id),
    label: text(node.label || node.name || node.id),
    type: text(node.type || "Other"),
    layer: text(node.layer || "other"),
    role: text(node.role),
    description: text(node.description),
    quantity: node.quantity || 1,
    voltage: text(node.voltage),
    interfaces: list(node.interfaces),
    typed_interfaces: list(node.typed_interfaces),
    pins: list(node.pins),
    part_id: text(node.part_id),
    exact_part: text(node.exact_part),
    constraints: list(node.constraints),
    assumptions: list(node.assumptions),
    uncertainty: list(node.uncertainty),
    verification_status: text(node.verification_status || "unverified"),
  }));
  const canvasToRaw = new Map(list(nodes).map((node) => [text(node.id), text(node.raw_id || node.id)]));
  const connections = list(edges).map((edge, index) => ({
    ...edge,
    id: text(edge.id) || `connection_${index + 1}`,
    from: canvasToRaw.get(text(edge.from)) || text(edge.from),
    to: canvasToRaw.get(text(edge.to)) || text(edge.to),
    from_interface_id: text(edge.from_interface_id || edge.fromInterfaceId),
    to_interface_id: text(edge.to_interface_id || edge.toInterfaceId),
    from_pin: text(edge.from_pin || edge.fromPin),
    to_pin: text(edge.to_pin || edge.toPin),
    label: text(edge.label || edge.short_label || edge.interface || "connection"),
    interface: text(edge.interface || edge.detailed_label || edge.label),
    kind: text(edge.kind || edge.primary_kind || "data"),
    wire_kind: text(edge.wire_kind),
    wire: text(edge.wire),
  }));
  return {
    title: text(title) || "Architecture",
    summary: "Architecture reconstructed from the saved visual workspace.",
    authority_status: "draft_reconstructed",
    is_authoritative: false,
    components,
    connections,
    materials: list(materials),
    assumptions: list(assumptions),
    safety_notes: list(safetyNotes),
    architecture_revision: Number(revision) || 1,
  };
}

export function auditorCounts(state, fallbackValidation = null) {
  const normalized = normalizeAuditorState(state);
  const lastCounts = normalized.lastRun?.issue_counts_after || normalized.lastRun?.issue_counts_before || {};
  const fallback = fallbackValidation?.counts || {};
  const count = (category) => normalized.issues.filter((issue) => issue?.category === category && issue?.resolution_state !== "dismissed").length;
  return {
    structural_blockers: Number(lastCounts.structural_blockers ?? fallback.structural_blockers ?? 0),
    verification_items: Number(lastCounts.verification_items ?? fallback.verification_items ?? fallback.verification ?? 0),
    automatically_repairable: count("automatically_repairable"),
    repairable_after_lookup: count("repairable_after_lookup"),
    requires_user_decision: count("requires_user_decision"),
    requires_physical_test: count("requires_physical_test"),
    dismissed: normalized.issues.filter((issue) => issue?.resolution_state === "dismissed").length,
  };
}

export function auditorRunSummary(run) {
  if (!run || typeof run !== "object") return null;
  const before = object(run.issue_counts_before);
  const after = object(run.issue_counts_after);
  return {
    id: text(run.auditor_run_id),
    status: text(run.status),
    automaticallyResolved: Number(run.automatically_resolved || 0),
    evidenceResolved: Number(run.evidence_resolved || 0),
    requiresUserDecision: Number(run.requires_user_decision || 0),
    requiresPhysicalTest: Number(run.requires_physical_test || 0),
    rejectedOperations: Number(run.rejected_operations || 0),
    blockersBefore: Number(before.structural_blockers || 0),
    blockersAfter: Number(after.structural_blockers || 0),
    verificationBefore: Number(before.verification_items || 0),
    verificationAfter: Number(after.verification_items || 0),
    revisionBefore: Number(run.design_revision_before || 0),
    revisionAfter: Number(run.design_revision_after || 0),
    completedAt: text(run.completed_at),
  };
}

export function toggleAuditorOperationSelection(selectedIds, operationId, enabled) {
  const id = text(operationId);
  const selected = new Set(list(selectedIds).map(text).filter(Boolean));
  if (enabled) selected.add(id);
  else selected.delete(id);
  return [...selected];
}

export function operationForPhysicalTest(issue, revision) {
  const issueId = text(issue?.issue_id);
  const test = object(issue?.physical_test);
  return {
    operation_id: `mark_test_${issueId.replace(/[^a-z0-9]+/gi, "_")}_${revision}`,
    operation: "mark_requires_build_test",
    reason: text(issue?.reasoning_summary || issue?.message),
    rule_ids: [text(issue?.rule_id || "AUDITOR.PHYSICAL_TEST")],
    evidence_ids: list(issue?.evidence_ids),
    expected_design_revision: Number(revision) || 1,
    confidence: 1,
    approval_required: false,
    expected_result: { build_test_recorded: true, issue_id: issueId },
    issue_id: issueId,
    issue_category: "requires_physical_test",
    test: {
      id: `build_test_${issueId.replace(/[^a-z0-9]+/gi, "_")}`,
      title: text(test.title || issue?.message || "Complete physical verification"),
      subject_ids: list(test.subject_ids || issue?.subject_ids),
      acceptance_evidence: list(test.acceptance_evidence).length ? list(test.acceptance_evidence) : ["recorded_measurement_or_result"],
      status: "pending",
    },
  };
}

export function operationForDismissal(issue, revision, explanation) {
  const issueId = text(issue?.issue_id);
  return {
    operation_id: `dismiss_${issueId.replace(/[^a-z0-9]+/gi, "_")}_${revision}`,
    operation: "dismiss_issue",
    reason: text(explanation),
    rule_ids: [text(issue?.rule_id || "AUDITOR.FALSE_POSITIVE")],
    evidence_ids: list(issue?.evidence_ids),
    expected_design_revision: Number(revision) || 1,
    confidence: 1,
    approval_required: true,
    expected_result: { issue_dismissed_for_revision: Number(revision) || 1, issue_id: issueId },
    issue_id: issueId,
    issue_category: "not_applicable_or_false_positive",
    explanation: text(explanation),
  };
}

export function nextSchematicSyncState({ hasSchematic, architectureRevision, schematicSourceRevision } = {}) {
  const architecture = Number(architectureRevision) || 1;
  const source = Number(schematicSourceRevision) || 0;
  return {
    schematicSourceRevision: source,
    schematicSyncStatus: hasSchematic && source !== architecture ? "out_of_date" : hasSchematic ? "synced" : "not_generated",
  };
}

export function auditorStateFromReviewResult(previous, response, { appendMessage = true } = {}) {
  const current = normalizeAuditorState(previous);
  const payload = object(response);
  const audit = object(payload.audit);
  const base = auditorStateFromResponse(current, {
    ...audit,
    auditor_run_id: text(payload.review_run_id || audit.auditor_run_id),
    remaining_issues: payload.remaining_issues || audit.issues,
    validation_counts: payload.validation_counts || audit.validation_counts,
  }, { status: payload.status === "awaiting_user_approval" ? "decision" : payload.status === "approved" ? "complete" : "failed" });
  const pendingDecision = payload.pending_decision && typeof payload.pending_decision === "object"
    ? payload.pending_decision
    : null;
  const reviewerSummary = text(payload.reviewer_summary)
    || (payload.status === "approved"
      ? "The independent zero-memory reviewer approved this architecture."
      : payload.status === "awaiting_user_approval"
        ? "The independent reviewer found a fundamental architecture change that requires approval."
        : "The independent review loop stopped with unresolved blockers.");
  const reviewMessage = appendMessage
    ? {
        id: `review_orchestrator_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
        role: "assistant",
        content: reviewerSummary,
        elapsedSeconds: 0,
        designRevision: Number(payload.design_revision || 0),
        reviewRunId: text(payload.review_run_id),
      }
    : null;
  return normalizeAuditorState({
    ...base,
    status: pendingDecision ? "decision" : payload.status === "approved" ? "complete" : "failed",
    currentRunId: text(payload.review_run_id || base.currentRunId),
    pendingDecision,
    pendingProposal: null,
    activeIssueId: text(pendingDecision?.issue_id || base.activeIssueId),
    chatMessages: reviewMessage ? [...current.chatMessages, reviewMessage] : current.chatMessages,
    error: payload.status === "blocked" || payload.status === "max_cycles_reached"
      ? reviewerSummary
      : "",
    reviewRun: {
      review_run_id: text(payload.review_run_id),
      parent_review_run_id: text(payload.parent_review_run_id),
      artifact_type: text(payload.artifact_type || "architecture"),
      status: text(payload.status),
      verdict: text(payload.verdict),
      approved: Boolean(payload.approved),
      design_revision: Number(payload.design_revision || 0),
      reviewer_summary: reviewerSummary,
      zero_memory_reviewer: payload.zero_memory_reviewer !== false,
      fresh_context_per_cycle: payload.fresh_context_per_cycle !== false,
      cycles: list(payload.cycles).slice(-12).map((cycle) => ({
        cycle: Number(cycle?.cycle || 0),
        reviewer_context_id: text(cycle?.reviewer_context_id),
        fresh_context: cycle?.fresh_context !== false,
        artifact_revision_before: Number(cycle?.artifact_revision_before || 0),
        artifact_revision_after: Number(cycle?.artifact_revision_after || 0),
        validation_counts_before: object(cycle?.validation_counts_before),
        validation_counts_after: object(cycle?.validation_counts_after),
        verdict: text(cycle?.verdict),
        summary: text(cycle?.summary),
        stopping_reason: text(cycle?.stopping_reason),
      })),
    },
    updatedAt: Date.now(),
  });
}
