const asArray = (value) => (Array.isArray(value) ? value : []);
const asObject = (value) => (value && typeof value === "object" && !Array.isArray(value) ? value : {});
const compactText = (value, limit = 600) => String(value ?? "").trim().slice(0, limit);

function compactGate(value) {
  const gate = asObject(value);
  if (!Object.keys(gate).length) return {};
  return {
    blocker_count: Number(gate.blocker_count || 0),
    error_count: Number(gate.error_count || 0),
    warning_count: Number(gate.warning_count || 0),
    all_must_requirements_have_implementation: gate.all_must_requirements_have_implementation === true,
    all_must_requirements_have_verification: gate.all_must_requirements_have_verification === true,
    canonical_model_schema_valid: gate.canonical_model_schema_valid === true,
    complete: gate.complete === true,
  };
}

function compactIssue(issue) {
  if (!issue || typeof issue !== "object" || Array.isArray(issue)) return null;
  const severity = compactText(issue.severity || issue.level || issue.status, 80).toLowerCase();
  const blocking = issue.blocking === true
    || issue.blocks_buildability === true
    || ["blocker", "error", "critical", "structural_blocker"].includes(severity);
  if (!blocking) return null;
  return {
    id: compactText(issue.id || issue.rule_id || issue.code, 160),
    code: compactText(issue.code || issue.rule_id || issue.id, 160),
    rule_id: compactText(issue.rule_id || issue.code || issue.id, 160),
    severity: compactText(issue.severity || "blocker", 80),
    subject_id: compactText(issue.subject_id || issue.component_id || issue.connection_id, 160),
    message: compactText(issue.message || issue.explanation, 800),
    blocking: true,
  };
}

/**
 * Build a small, revision-bound release contract for compact downstream
 * artifact requests. The full canonical model remains in the workspace, while
 * the backend receives enough canonical authority to validate the release
 * decision without duplicating a potentially multi-megabyte system model.
 */
export function compactCanonicalReleaseContract(architecture = {}) {
  const source = asObject(architecture);
  const existing = asObject(source.canonical_release_contract);
  const model = asObject(source.canonical_model || source.system_model || source.systemModel);
  const gate = compactGate(
    source.canonical_completion_gate
      || model.completion_gate
      || existing.completion_gate,
  );
  const metadata = asObject(model.projection_metadata || existing.projection_metadata);
  const systemRevisionId = compactText(
    model.system_revision_id
      || source.system_revision_id
      || source.current_system_revision_id
      || existing.system_revision_id,
    240,
  );
  const canonicalRevision = Number(
    metadata.canonical_revision
      || model.revision
      || existing.canonical_revision
      || source.architecture_revision
      || source.revision
      || 0,
  );
  const schemaVersion = compactText(
    model.schema_version
      || existing.canonical_model_schema_version
      || source.canonical_schema_version,
    32,
  );

  const hasCanonicalAuthority = Boolean(
    Object.keys(model).length
      || Object.keys(existing).length
      || (
        Object.keys(gate).length
        && source.downstream_generation_allowed === true
        && source.commit_allowed === true
      ),
  );
  if (!hasCanonicalAuthority) return null;

  const validationIssues = [
    ...asArray(model.validation_issues),
    ...asArray(source.structural_blockers),
  ].map(compactIssue).filter(Boolean).slice(0, 64);

  return {
    contract_version: "1.0",
    authority: "canonical_architecture_release",
    canonical_model_schema_version: schemaVersion,
    project_id: compactText(model.project_id || source.project_id || existing.project_id, 180),
    system_revision_id: systemRevisionId,
    architecture_revision: Number(source.architecture_revision || source.revision || canonicalRevision || 1),
    canonical_revision: canonicalRevision,
    lifecycle_state: compactText(source.lifecycle_state || source.candidate_state || existing.lifecycle_state, 80),
    completion_gate: gate,
    projection_metadata: {
      source_of_truth: compactText(metadata.source_of_truth || "canonical_system_model", 120),
      downstream_generation_allowed: metadata.downstream_generation_allowed === true
        || source.downstream_generation_allowed === true,
      canonical_revision: Number(metadata.canonical_revision || canonicalRevision || 0),
      validation_status: compactText(metadata.validation_status || (gate.complete ? "complete" : "incomplete"), 80),
      projection_kind: compactText(metadata.projection_kind || "compact_downstream_release_contract", 120),
      architecture_lifecycle_state: compactText(
        metadata.architecture_lifecycle_state || source.lifecycle_state || source.candidate_state,
        80,
      ),
    },
    validation_issues: validationIssues,
  };
}

export function attachCanonicalReleaseContract(target = {}, architecture = {}) {
  const next = target && typeof target === "object" && !Array.isArray(target) ? target : {};
  const source = asObject(architecture);
  const contract = compactCanonicalReleaseContract(source);
  if (!contract) return next;

  next.canonical_release_contract = contract;
  next.canonical_completion_gate = contract.completion_gate;
  next.system_revision_id = next.system_revision_id || contract.system_revision_id;
  next.lifecycle_state = compactText(source.lifecycle_state || source.candidate_state || contract.lifecycle_state, 80);
  next.commit_allowed = source.commit_allowed === true;
  next.downstream_generation_allowed = source.downstream_generation_allowed === true
    || contract.projection_metadata.downstream_generation_allowed === true;
  next.buildable = source.buildable !== false;
  next.blocked = source.blocked === true;
  next.structural_blockers = asArray(source.structural_blockers)
    .map(compactIssue)
    .filter(Boolean)
    .slice(0, 64);
  return next;
}
