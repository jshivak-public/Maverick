const list = (value) => (Array.isArray(value) ? value : []);
const text = (value) => String(value || "").trim();

export const EMPTY_SCHEMATIC_AUDITOR_STATE = {
  status: "idle",
  currentRunId: "",
  lastRun: null,
  runs: [],
  issues: [],
  operations: [],
  selectedOperationIds: [],
  operationResults: [],
  lookupRequests: [],
  userDecisions: [],
  physicalTestRequirements: [],
  pendingDecision: null,
  error: "",
  updatedAt: 0,
};

export function normalizeSchematicAuditorState(value) {
  const source = value && typeof value === "object" ? value : {};
  const operations = list(source.operations || source.operations_available);
  const operationIds = new Set(operations.map((item) => text(item?.operation_id)).filter(Boolean));
  const selected = list(source.selectedOperationIds || source.selected_safe_operation_ids)
    .map(text)
    .filter((id) => id && (!operationIds.size || operationIds.has(id)));
  return {
    ...EMPTY_SCHEMATIC_AUDITOR_STATE,
    ...source,
    status: text(source.status) || "idle",
    currentRunId: text(source.currentRunId || source.schematic_auditor_run_id || source.auditor_run_id),
    lastRun: source.lastRun && typeof source.lastRun === "object" ? source.lastRun : null,
    runs: list(source.runs),
    issues: list(source.issues || source.remaining_issues),
    operations,
    selectedOperationIds: selected,
    operationResults: list(source.operationResults || source.operation_results),
    lookupRequests: list(source.lookupRequests || source.lookup_requests),
    userDecisions: list(source.userDecisions || source.user_decisions),
    physicalTestRequirements: list(source.physicalTestRequirements || source.physical_test_requirements),
    pendingDecision: source.pendingDecision && typeof source.pendingDecision === "object"
      ? source.pendingDecision
      : source.pending_decision && typeof source.pending_decision === "object"
        ? source.pending_decision
        : null,
    error: text(source.error),
    updatedAt: Number(source.updatedAt || 0),
  };
}

function runSummary(payload) {
  const id = text(payload.schematic_auditor_run_id || payload.auditor_run_id);
  if (!id) return null;
  return {
    auditor_run_id: id,
    schematic_auditor_run_id: id,
    design_revision_before: payload.design_revision_before ?? payload.schematic_revision_before,
    design_revision_after: payload.design_revision_after ?? payload.schematic_revision_after ?? payload.updated_revision,
    status: text(payload.status),
    started_at: text(payload.started_at),
    completed_at: text(payload.completed_at),
    issue_counts_before: payload.issue_counts_before || payload.validation_counts || {},
    issue_counts_after: payload.issue_counts_after || payload.validation_counts || {},
    automatically_resolved: Number(payload.automatically_resolved || 0),
    evidence_resolved: Number(payload.evidence_resolved || 0),
    requires_user_decision: Number(payload.requires_user_decision || 0),
    requires_physical_test: Number(payload.requires_physical_test || 0),
    rejected_operations: Number(payload.rejected_operations || 0),
    operations: list(payload.operation_results || payload.operations),
  };
}

export function schematicAuditorStateFromResponse(previous, response, { status = "complete" } = {}) {
  const current = normalizeSchematicAuditorState(previous);
  const payload = response && typeof response === "object" ? response : {};
  const summary = runSummary(payload);
  const runs = [...current.runs];
  if (summary) {
    const index = runs.findIndex((item) => text(item?.auditor_run_id || item?.schematic_auditor_run_id) === summary.auditor_run_id);
    if (index >= 0) runs[index] = summary;
    else runs.push(summary);
  }
  const hasRemainingIssues = Object.prototype.hasOwnProperty.call(payload, "remaining_issues");
  const hasIssues = Object.prototype.hasOwnProperty.call(payload, "issues");
  const issues = hasRemainingIssues
    ? list(payload.remaining_issues)
    : hasIssues
      ? list(payload.issues)
      : current.issues;
  const operations = list(payload.operations_available).length
    ? list(payload.operations_available)
    : list(payload.operations).length
      ? list(payload.operations)
      : issues.flatMap((issue) => list(issue?.proposed_operations));
  const requestedSelected = list(payload.selected_safe_operation_ids).map(text).filter(Boolean);
  const selectedOperationIds = requestedSelected.length
    ? requestedSelected
    : current.selectedOperationIds.filter((id) => operations.some((operation) => text(operation?.operation_id) === id));
  return normalizeSchematicAuditorState({
    ...current,
    status,
    currentRunId: text(payload.schematic_auditor_run_id || payload.auditor_run_id || current.currentRunId),
    lastRun: summary || current.lastRun,
    runs,
    issues,
    operations,
    selectedOperationIds,
    operationResults: list(payload.operation_results).length ? list(payload.operation_results) : current.operationResults,
    lookupRequests: payload.lookup_requests ?? current.lookupRequests,
    userDecisions: payload.user_decisions ?? current.userDecisions,
    physicalTestRequirements: payload.physical_test_requirements ?? current.physicalTestRequirements,
    pendingDecision: payload.pending_decision && typeof payload.pending_decision === "object"
      ? payload.pending_decision
      : current.pendingDecision,
    error: "",
    updatedAt: Date.now(),
  });
}

export function toggleSchematicAuditorOperation(selectedIds, operationId, enabled) {
  const next = new Set(list(selectedIds).map(text).filter(Boolean));
  const id = text(operationId);
  if (enabled) next.add(id);
  else next.delete(id);
  return [...next];
}

export function mergeSchematicIssues(...groups) {
  const seen = new Set();
  const merged = [];
  groups.forEach((group, groupIndex) => {
    list(group).forEach((raw, issueIndex) => {
      const issue = raw && typeof raw === "object" ? raw : { message: text(raw) };
      const subjectIds = list(issue.subject_ids);
      const identity = [
        text(issue.rule_id || issue.code || issue.issue_id || issue.id),
        text(issue.subject_id || issue.subjectId || issue.part_id || issue.component_id || subjectIds[0]),
        text(issue.message || issue.summary || issue.reason),
      ];
      const key = identity.some(Boolean)
        ? identity.join("::")
        : `issue_${groupIndex}_${issueIndex}`;
      if (seen.has(key)) return;
      seen.add(key);
      merged.push(issue);
    });
  });
  return merged;
}

function normalizeGenerationIssue(raw, index, source) {
  const item = raw && typeof raw === "object" ? raw : {};
  const ruleId = text(item.rule_id || item.code || item.id) || `SCHEMATIC.GENERATION_ISSUE_${index + 1}`;
  const subjectId = text(item.subject_id || item.part_id || item.component_id || item.subjectId) || "schematic";
  const message = text(item.message || item.summary || item.reason) || "The generated schematic has an unresolved dependency.";
  const explicitSeverity = text(item.severity).toLowerCase();
  const explicitCategory = text(item.category).toLowerCase();
  const structural = item.blocking === true || [
    "structural_blocker",
    "structural_blockers",
    "blocker",
    "critical",
    "error",
  ].includes(explicitSeverity) || explicitCategory === "structural_blocker";
  const severity = structural
    ? "structural_blockers"
    : (explicitSeverity || "verification");
  return {
    ...item,
    issue_id: text(item.issue_id || item.id) || `${ruleId}:${subjectId}`,
    id: text(item.id || item.issue_id) || `${ruleId}:${subjectId}`,
    rule_id: ruleId,
    code: text(item.code || item.rule_id) || ruleId,
    severity,
    category: text(item.category) || (structural ? "architecture_dependency" : "verification"),
    subject_id: subjectId,
    subject_ids: list(item.subject_ids).length ? list(item.subject_ids) : [subjectId],
    message,
    blocking: structural,
    reviewer_only: source === "independent_reviewer",
    source,
    repairability: text(item.repairability) || (structural ? "requires_architecture_review" : "verification"),
    proposed_operations: list(item.proposed_operations),
    proposed_operation_ids: list(item.proposed_operation_ids),
  };
}

/**
 * Convert the *current* generation result into the issue shape used by the
 * visible Blockers panel.
 *
 * Compiler-review cycles are audit history, not an accumulating issue list.
 * Likewise, architecture-validator findings belong to the architecture
 * workspace once a committable compiled schematic exists. Replaying either of
 * those collections here made one malformed source edge appear as many stale
 * schematic blockers after the post-layout validator had already superseded
 * it.
 */
export function schematicGenerationIssues(generated) {
  const source = generated && typeof generated === "object" ? generated : {};
  const compilerReview = source.compiler_review && typeof source.compiler_review === "object"
    ? source.compiler_review
    : {};
  const candidates = [];
  const asBlocker = (item) => ({
    ...(item && typeof item === "object" ? item : {}),
    blocking: item?.blocking ?? true,
    severity: item?.severity || "structural_blockers",
  });
  const hasOwn = (object, key) => Object.prototype.hasOwnProperty.call(object || {}, key);
  const hasCommittablePlan = source.can_commit === true
    || source.status === "complete"
    || Boolean(source.schematic_plan || source.plan);

  // Top-level blockers are the compiler's final deterministic blockers.
  list(source.blockers).forEach((item) => candidates.push([asBlocker(item), "schematic_compiler"]));

  // The final remaining_issues collection supersedes blocking_issues and every
  // historical review cycle. Preserve its supplied severity so evidence work
  // does not inflate the structural badge.
  if (hasOwn(compilerReview, "remaining_issues")) {
    list(compilerReview.remaining_issues).forEach((item) => candidates.push([item, "schematic_compiler"]));
  } else if (!hasCommittablePlan && compilerReview.approved === false) {
    list(compilerReview.blocking_issues).forEach((item) => candidates.push([asBlocker(item), "independent_reviewer"]));
  }

  // A non-committable generation may need to expose an architecture dependency
  // so the user has somewhere to act. Once a compiled plan is committed, the
  // fresh post-layout audit is authoritative and architecture findings stay in
  // the architecture review instead of being copied into schematic blockers.
  if (!hasCommittablePlan) {
    list(source.architecture_blockers).forEach((item) => candidates.push([asBlocker(item), "architecture_validator"]));
    list(source.reviewer_blockers).forEach((item) => candidates.push([asBlocker(item), "independent_reviewer"]));
  }

  const seen = new Set();
  const issues = [];
  candidates.forEach(([item, itemSource], index) => {
    const normalized = normalizeGenerationIssue(item, index, itemSource);
    const key = [normalized.rule_id, normalized.subject_id, normalized.message].join("::");
    if (seen.has(key)) return;
    seen.add(key);
    issues.push(normalized);
  });
  return issues;
}

/**
 * Select the authoritative visible issue set after a hydrated schematic has
 * been audited. An explicit audit response, including an empty one, replaces
 * generation-time seeds. This keeps safe reroute operations attached to the
 * current route issues and prevents stale compiler/reviewer history from being
 * merged back into the panel.
 */
export function currentSchematicReviewIssues(generationIssues, independentReview) {
  const review = independentReview && typeof independentReview === "object" ? independentReview : null;
  if (!review) return mergeSchematicIssues(generationIssues);
  const audit = review.audit && typeof review.audit === "object" ? review.audit : null;
  const hasOwn = (object, key) => Object.prototype.hasOwnProperty.call(object || {}, key);

  if (audit && (hasOwn(audit, "issues") || hasOwn(audit, "remaining_issues"))) {
    return mergeSchematicIssues(
      hasOwn(audit, "issues") ? audit.issues : [],
      hasOwn(audit, "remaining_issues") ? audit.remaining_issues : [],
    );
  }
  if (hasOwn(review, "remaining_issues")) {
    return mergeSchematicIssues(review.remaining_issues);
  }
  return mergeSchematicIssues(generationIssues);
}

export function schematicStructuralBlockerCount(validationSummary, auditorState) {
  const candidates = [
    ...list(validationSummary?.issues),
    ...list(normalizeSchematicAuditorState(auditorState).issues),
  ];
  const seen = new Set();
  candidates.forEach((issue, index) => {
    const severity = text(issue?.severity).toLowerCase();
    if (!issue?.blocking && !["structural_blocker", "structural_blockers", "blocker"].includes(severity)) return;
    const key = [
      text(issue?.issue_id || issue?.id || issue?.rule_id || issue?.code) || `blocker_${index}`,
      text(issue?.subject_id || issue?.subjectId),
      text(issue?.message),
    ].join("::");
    seen.add(key);
  });
  return seen.size;
}
