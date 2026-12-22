export const WORKSPACE_STORAGE_KEY = "maverick.workspaces.v1";
export const ACTIVE_WORKSPACE_STORAGE_KEY = "maverick.workspaces.active.v1";

const WORKSPACE_BACKUP_DB = "maverick.project-memory.v1";
const WORKSPACE_BACKUP_STORE = "snapshots";
const WORKSPACE_BACKUP_KEY = "workspaces";
const WORKSPACE_VERSION = 7;

const MAX_PERSISTED_AUDITOR_RUNS = 12;
const MAX_PERSISTED_OPERATION_RESULTS = 40;
const MAX_PERSISTED_PROGRESS_ITEMS = 40;
const MAX_PERSISTED_DIFF_ITEMS = 160;
const STORAGE_TARGET_BYTES = 4_200_000;
const MAX_PERSISTED_WORKSPACES = 24;
const RUNTIME_ONLY_KEYS = new Set([
  "scene", "cameraObject", "renderer", "controls", "raycaster", "geometry", "material",
  "mesh", "domElement", "gl", "abortController", "streamReader", "socket", "threeObject",
]);

function asList(value) {
  return Array.isArray(value) ? value : [];
}

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function storageByteLength(value) {
  const text = String(value || "");
  if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(text).length;
  return text.length * 2;
}

function validationCounts(value) {
  const source = asObject(value);
  const direct = asObject(source.issue_counts);
  const nested = asObject(source.counts);
  if (Object.keys(direct).length) return direct;
  if (Object.keys(nested).length) return nested;
  const issues = asList(source.issues);
  if (!issues.length) return {};
  return {
    structural_blockers: issues.filter((issue) => issue?.blocking || issue?.severity === "structural_blocker" || issue?.severity === "structural_blockers").length,
    verification_items: issues.filter((issue) => !issue?.blocking && issue?.severity !== "structural_blocker" && issue?.severity !== "structural_blockers").length,
  };
}

function compactValidationEnvelope(value) {
  if (!value || typeof value !== "object") return null;
  const source = asObject(value);
  const counts = validationCounts(source);
  const issues = asList(source.issues).slice(0, 80).map((issue) => ({
    id: issue?.id || issue?.issue_id || "",
    rule_id: issue?.rule_id || issue?.code || "",
    code: issue?.code || issue?.rule_id || "",
    severity: issue?.severity || "",
    blocking: Boolean(issue?.blocking),
    subject_id: issue?.subject_id || issue?.subjectId || "",
    message: issue?.message || "",
  }));
  return {
    status: source.status || "",
    issue_counts: counts,
    counts,
    issues,
  };
}

function compactDiff(value, aggressive = false) {
  const items = asList(value);
  const limit = aggressive ? 60 : MAX_PERSISTED_DIFF_ITEMS;
  return items.slice(0, limit).map((item) => {
    if (!item || typeof item !== "object") return item;
    return {
      path: item.path || "",
      change: item.change || item.type || "",
      before: item.before,
      after: item.after,
    };
  });
}

function compactAuditorOperation(value) {
  if (!value || typeof value !== "object") return null;
  const source = asObject(value);
  if (source.operation !== "replace_architecture_snapshot") return source;
  const { candidate_architecture: _candidateArchitecture, ...rest } = source;
  return {
    ...rest,
    recovery_snapshot_omitted: true,
  };
}

function compactOperationResult(value, aggressive = false) {
  const source = asObject(value);
  return {
    committed: Boolean(source.committed),
    rejected: Boolean(source.rejected),
    idempotent: Boolean(source.idempotent),
    reason: source.reason || "",
    operation: compactAuditorOperation(source.operation),
    design_revision_before: source.design_revision_before,
    design_revision_after: source.design_revision_after,
    comparison: source.comparison || {},
    diff: compactDiff(source.diff, aggressive),
    validation_before: compactValidationEnvelope(source.validation_before),
    validation_after: compactValidationEnvelope(source.validation_after),
  };
}

function compactAuditorRun(value, aggressive = false) {
  const source = asObject(value);
  return {
    auditor_run_id: source.auditor_run_id || source.schematic_auditor_run_id || "",
    schematic_auditor_run_id: source.schematic_auditor_run_id || undefined,
    design_revision_before: source.design_revision_before ?? source.schematic_revision_before,
    design_revision_after: source.design_revision_after ?? source.schematic_revision_after,
    status: source.status || "",
    started_at: source.started_at || "",
    completed_at: source.completed_at || "",
    issue_counts_before: source.issue_counts_before || {},
    issue_counts_after: source.issue_counts_after || {},
    automatically_resolved: Number(source.automatically_resolved || 0),
    evidence_resolved: Number(source.evidence_resolved || 0),
    requires_user_decision: Number(source.requires_user_decision || 0),
    requires_physical_test: Number(source.requires_physical_test || 0),
    rejected_operations: Number(source.rejected_operations || 0),
    operations: asList(source.operations).slice(-(aggressive ? 12 : 30)).map((item) => compactOperationResult(item, aggressive)),
  };
}

function compactEvidenceRecord(value, aggressive = false) {
  const source = asObject(value);
  const references = asList(source.source_references || source.references).slice(0, aggressive ? 4 : 12);
  return {
    ...source,
    raw_text: undefined,
    document_text: undefined,
    extracted_text: undefined,
    page_text: undefined,
    pages: undefined,
    content: undefined,
    source_references: references,
    references,
  };
}

function compactAttachment(value, aggressive = false) {
  const source = asObject(value);
  return {
    attachment_id: source.attachment_id || source.id || "",
    evidence_id: source.evidence_id || source.evidence_record?.evidence_id || "",
    filename: source.filename || source.name || "PDF",
    mime_type: source.mime_type || "application/pdf",
    size_bytes: Number(source.size_bytes || 0),
    page_count: Number(source.page_count || 0),
    sha256: source.sha256 || "",
    uploaded_at: source.uploaded_at || "",
    summary: String(source.summary || "").slice(0, aggressive ? 320 : 1000),
    evidence_record: source.evidence_record
      ? compactEvidenceRecord(source.evidence_record, true)
      : undefined,
  };
}

function compactChatMessage(value, aggressive = false) {
  const source = asObject(value);
  return {
    id: source.id || "",
    role: source.role || "assistant",
    content: String(source.content || "").slice(0, aggressive ? 4000 : 12000),
    elapsedSeconds: Number.isFinite(source.elapsedSeconds) ? source.elapsedSeconds : undefined,
    designRevision: source.designRevision,
    attachments: asList(source.attachments).slice(0, aggressive ? 4 : 12).map((item) => compactAttachment(item, aggressive)),
  };
}

function compactAuditorState(value, aggressive = false) {
  if (!value || typeof value !== "object") return value;
  const source = asObject(value);
  const runLimit = aggressive ? 5 : MAX_PERSISTED_AUDITOR_RUNS;
  const resultLimit = aggressive ? 12 : MAX_PERSISTED_OPERATION_RESULTS;
  const runs = asList(source.runs).slice(-runLimit).map((run) => compactAuditorRun(run, aggressive));
  const pendingProposalIsRecovery = source.pendingProposal?.operation?.operation === "replace_architecture_snapshot";
  const pendingDecisionIsRecovery = asList(source.pendingDecision?.options)
    .some((option) => option?.operation?.operation === "replace_architecture_snapshot");
  return {
    ...source,
    lastRun: source.lastRun ? compactAuditorRun(source.lastRun, aggressive) : runs[runs.length - 1] || null,
    runs,
    operationResults: asList(source.operationResults || source.operation_results)
      .slice(-resultLimit)
      .map((item) => compactOperationResult(item, aggressive)),
    operation_results: undefined,
    evidenceRecords: asList(source.evidenceRecords || source.evidence_records)
      .slice(-(aggressive ? 30 : 100))
      .map((item) => compactEvidenceRecord(item, aggressive)),
    evidence_records: undefined,
    chatMessages: asList(source.chatMessages || source.chat_messages)
      .slice(-(aggressive ? 12 : 40))
      .map((item) => compactChatMessage(item, aggressive)),
    chat_messages: undefined,
    attachments: asList(source.attachments)
      .slice(0, aggressive ? 6 : 20)
      .map((item) => compactAttachment(item, aggressive)),
    progress: asList(source.progress).slice(-MAX_PERSISTED_PROGRESS_ITEMS),
    pendingProposal: pendingProposalIsRecovery ? null : source.pendingProposal,
    pendingDecision: pendingDecisionIsRecovery ? null : source.pendingDecision,
    recoveryReplanRequired: Boolean(
      source.recoveryReplanRequired || pendingProposalIsRecovery || pendingDecisionIsRecovery
    ),
  };
}


function compactChangeArtifact(value) {
  const source = asObject(value);
  return {
    artifact: source.artifact || source.id || source.artifact_id || "",
    id: source.id || source.artifact || source.artifact_id || "",
    label: String(source.label || source.name || "").slice(0, 240),
    status: String(source.status || source.state || "").slice(0, 80),
    reason: String(source.reason || source.summary || "").slice(0, 2000),
  };
}

function compactSystemPatchPreview(value, aggressive = false) {
  if (!value || typeof value !== "object") return null;
  const source = asObject(value);
  const impact = asObject(source.impact_analysis);
  const patch = asObject(source.system_patch);
  const validation = asObject(source.patch_validation);
  const validationErrors = asList(validation.errors);
  const action = source.action || (Object.keys(patch).length ? "impact_preview" : "");
  const baseRevision = Number(patch.base_revision || impact.base_revision || 0);
  const hasOperations = asList(patch.operations).length > 0;
  const explicitStatus = String(source.status || "").trim();
  const inferredStatus = action === "undo"
    ? (source.undo_available ? "awaiting_approval" : "unavailable")
    : source.ok === false || validationErrors.length
      ? "validation_failed"
      : explicitStatus || (baseRevision && hasOperations ? "awaiting_approval" : "");
  const limit = aggressive ? 80 : 200;
  return stripFileReferences({
    ok: source.ok !== false,
    action,
    status: inferredStatus,
    handled: source.handled !== false,
    user_request: String(source.user_request || "").slice(0, aggressive ? 8000 : 24000),
    impact_analysis: {
      ...impact,
      changes: asList(impact.changes).slice(0, limit),
      affected_artifacts: asList(impact.affected_artifacts).slice(0, 40).map(compactChangeArtifact),
      unaffected_artifacts: asList(impact.unaffected_artifacts).slice(0, 40).map(compactChangeArtifact),
      unresolved_questions: asList(impact.unresolved_questions).slice(0, 80),
    },
    system_patch: {
      ...patch,
      operations: asList(patch.operations).slice(0, limit),
    },
    patch_validation: Object.keys(validation).length ? {
      ...validation,
      errors: validationErrors.slice(0, 80),
      warnings: asList(validation.warnings).slice(0, 80),
    } : null,
    synchronization_plan: source.synchronization_plan || null,
    undo_available: Boolean(source.undo_available),
  });
}

function compactChangePropagationGraph(value, aggressive = false) {
  const graph = asObject(value);
  if (!asList(graph.nodes).length) return null;
  const nodeLimit = aggressive ? 40 : 120;
  const edgeLimit = aggressive ? 80 : 240;
  return stripFileReferences({
    project_id: graph.project_id || "",
    system_revision_id: graph.system_revision_id || "",
    revision: graph.revision,
    change_id: graph.change_id || "",
    nodes: asList(graph.nodes).slice(0, nodeLimit),
    edges: asList(graph.edges).slice(0, edgeLimit),
    summary: asObject(graph.summary),
    created_at: graph.created_at || "",
    updated_at: graph.updated_at || "",
  });
}

function compactLastSystemPatchResult(value, aggressive = false) {
  if (!value || typeof value !== "object") return null;
  const source = asObject(value);
  const history = asObject(source.history_record);
  return stripFileReferences({
    ok: source.ok !== false,
    status: String(source.status || "synchronizing").slice(0, 80),
    message: String(source.message || "").slice(0, aggressive ? 2000 : 6000),
    intent_summary: String(source.intent_summary || history.intent_summary || "").slice(0, aggressive ? 2000 : 6000),
    user_request: String(source.user_request || history.user_request || "").slice(0, aggressive ? 6000 : 20000),
    design_revision_before: source.design_revision_before,
    design_revision_after: source.design_revision_after,
    revision: source.revision,
    created_at: source.created_at || history.timestamp || "",
    completed_at: source.completed_at || "",
    affected_artifacts: asList(source.affected_artifacts).slice(0, 40).map(compactChangeArtifact),
    synchronization_status: String(source.synchronization_status || source.propagation_status || "").slice(0, 80),
    propagation_summary: asObject(source.propagation_summary || source.change_propagation_graph?.summary),
    change_propagation_graph: compactChangePropagationGraph(source.change_propagation_graph || history.change_propagation_graph, aggressive),
    history_record: Object.keys(history).length ? {
      patch_id: history.patch_id || history.id || "",
      user_request: String(history.user_request || "").slice(0, aggressive ? 6000 : 20000),
      intent_summary: String(history.intent_summary || "").slice(0, aggressive ? 2000 : 6000),
      base_revision: history.base_revision,
      new_revision: history.new_revision,
      design_revision_after: history.design_revision_after,
      status: history.status || "",
      timestamp: history.timestamp || history.created_at || "",
      artifacts_changed: asList(history.artifacts_changed).slice(0, 40).map(compactChangeArtifact),
      affected_artifacts: asList(history.affected_artifacts).slice(0, 40).map(compactChangeArtifact),
      propagation_status: history.propagation_status || "",
      propagation_summary: asObject(history.propagation_summary),
      change_propagation_graph: compactChangePropagationGraph(history.change_propagation_graph, aggressive),
    } : null,
  });
}

export function normalizeChangeWorkflowMemory(value = {}) {
  const source = asObject(value);
  const mode = ["auto", "change", "ask"].includes(source.projectChangeMode) ? source.projectChangeMode : "auto";
  const view = ["conversation", "intent", "system", "update", "verify", "settings"].includes(source.projectWorkflowView)
    ? source.projectWorkflowView
    : "conversation";
  return {
    projectChangeMode: mode,
    projectWorkflowView: view,
    systemPatchPreview: compactSystemPatchPreview(source.systemPatchPreview, false),
    systemPatchBusy: Boolean(source.systemPatchBusy),
    systemPatchError: String(source.systemPatchError || "").slice(0, 4000),
    lastSystemPatchResult: compactLastSystemPatchResult(source.lastSystemPatchResult, false),
  };
}

function compactChangeWorkflowMemory(value, aggressive = false) {
  const normalized = normalizeChangeWorkflowMemory(value);
  return {
    ...normalized,
    systemPatchPreview: compactSystemPatchPreview(normalized.systemPatchPreview, aggressive),
    systemPatchBusy: false,
    lastSystemPatchResult: compactLastSystemPatchResult(normalized.lastSystemPatchResult, aggressive),
  };
}

function compactSchematicPatchHistory(value, aggressive = false) {
  const source = asList(value).slice(-(aggressive ? 8 : 30));
  const inverseStart = Math.max(0, source.length - (aggressive ? 3 : 12));
  return source.map((record, index) => {
    const item = asObject(record);
    const before = compactValidationEnvelope(item.validation_before);
    const after = compactValidationEnvelope(item.validation_after);
    return {
      patch_id: item.patch_id || "",
      user_request: String(item.user_request || "").slice(0, aggressive ? 1200 : 4000),
      intent_summary: String(item.intent_summary || "").slice(0, aggressive ? 800 : 2400),
      base_revision: item.base_revision,
      committed_revision: item.committed_revision,
      architecture_source_revision: item.architecture_source_revision,
      timestamp: item.timestamp || "",
      operations: asList(item.operations).slice(0, aggressive ? 12 : 40),
      inverse_patch: index >= inverseStart ? item.inverse_patch || null : null,
      diff: item.diff && typeof item.diff === "object" ? item.diff : {},
      validation_before: before,
      validation_after: after,
      affected_part_ids: asList(item.affected_part_ids).slice(0, 80),
      affected_net_ids: asList(item.affected_net_ids).slice(0, 120),
      evidence_ids: asList(item.evidence_ids).slice(0, 80),
      is_undo: Boolean(item.is_undo),
      undid_patch_id: item.undid_patch_id || "",
    };
  });
}

function compactSystemPatchHistory(value, aggressive = false) {
  const source = asList(value).slice(-(aggressive ? 6 : 12));
  const inverseStart = Math.max(0, source.length - (aggressive ? 2 : 4));
  return source.map((record, index) => {
    const item = asObject(record);
    return {
      patch_id: item.patch_id || "",
      user_request: String(item.user_request || "").slice(0, aggressive ? 1200 : 4000),
      base_revision: item.base_revision,
      new_revision: item.new_revision,
      impact_summary: item.impact_summary && typeof item.impact_summary === "object"
        ? item.impact_summary
        : {},
      operations: asList(item.operations).slice(0, aggressive ? 30 : 90),
      artifacts_changed: asList(item.artifacts_changed).slice(0, 30),
      validation_results: item.validation_results && typeof item.validation_results === "object"
        ? item.validation_results
        : {},
      timestamp: item.timestamp || "",
      undone: Boolean(item.undone),
      undone_at: item.undone_at || "",
      undo_revision: item.undo_revision,
      // Keep only the newest reversible snapshots. Older audit records remain useful
      // without consuming localStorage with full copies of every affected structure.
      before_fragments: index >= inverseStart ? item.before_fragments || null : null,
    };
  });
}

function compactArchitectureModel(value, aggressive = false) {
  if (!value || typeof value !== "object") return value;
  const source = asObject(value);
  return {
    ...source,
    auditor_runs: asList(source.auditor_runs)
      .slice(-(aggressive ? 5 : MAX_PERSISTED_AUDITOR_RUNS))
      .map((run) => compactAuditorRun(run, aggressive)),
    auditor_operation_history: asList(source.auditor_operation_history)
      .slice(-(aggressive ? 20 : 80))
      .map((entry) => ({
        operation_id: entry?.operation_id || "",
        operation: entry?.operation || "",
        committed: Boolean(entry?.committed),
        committed_at: entry?.committed_at || entry?.rejected_at || "",
        design_revision_before: entry?.design_revision_before,
        design_revision_after: entry?.design_revision_after,
        reason: entry?.reason || "",
        explanation: entry?.explanation || "",
        rule_ids: asList(entry?.rule_ids),
        evidence_ids: asList(entry?.evidence_ids),
        comparison: entry?.comparison || {},
        diff: compactDiff(entry?.diff, aggressive),
      })),
    system_patch_history: compactSystemPatchHistory(source.system_patch_history, aggressive),
  };
}

export function compactWorkspaceForPersistence(workspace, { aggressive = false } = {}) {
  const normalized = normalizeWorkspace(workspace);
  if (!normalized) return null;
  const architecture = normalized.architecture && typeof normalized.architecture === "object"
    ? {
        ...normalized.architecture,
        // Virtual Prototype is a separate project artifact. Avoid duplicating it in the
        // system-model projection and the persisted workspace snapshot.
        virtualPrototype: undefined,
        prototypeViewState: undefined,
        model: compactArchitectureModel(
          normalized.architecture.model && typeof normalized.architecture.model === "object"
            ? { ...normalized.architecture.model, virtual_prototype: undefined }
            : normalized.architecture.model,
          aggressive,
        ),
        auditor: compactAuditorState(normalized.architecture.auditor, aggressive),
      }
    : normalized.architecture;
  const rawConnections = normalized.connections && typeof normalized.connections === "object"
    ? normalized.connections
    : null;
  const stateAuditor = rawConnections?.schematicAuditor || rawConnections?.state?.schematicAuditor;
  const connections = rawConnections
    ? {
        ...rawConnections,
        // connectionData is already present inside the canonical schematic state. Persist it once.
        connectionData: rawConnections.state?.connectionData ? undefined : rawConnections.connectionData,
        evidence: rawConnections.evidence && typeof rawConnections.evidence === "object"
          ? {
              ...rawConnections.evidence,
              chatMessages: asList(rawConnections.evidence.chatMessages)
                .slice(-(aggressive ? 12 : 40))
                .map((item) => compactChatMessage(item, aggressive)),
              attachments: asList(rawConnections.evidence.attachments)
                .slice(0, aggressive ? 6 : 20)
                .map((item) => compactAttachment(item, aggressive)),
              reviewIssues: asList(rawConnections.evidence.reviewIssues).slice(-(aggressive ? 30 : 100)),
            }
          : rawConnections.evidence,
        schematicAuditor: compactAuditorState(stateAuditor, aggressive),
        patchHistory: compactSchematicPatchHistory(
          rawConnections.patchHistory || rawConnections.state?.schematicPatchHistory,
          aggressive,
        ),
        state: rawConnections.state && typeof rawConnections.state === "object"
          ? {
              ...rawConnections.state,
              schematicAuditor: undefined,
              schematicPatchHistory: undefined,
            }
          : rawConnections.state,
      }
    : rawConnections;
  return {
    ...normalized,
    architecture,
    connections,
    virtualPrototype: stripFileReferences(normalized.virtualPrototype),
    softwareWorkspace: compactSoftwareWorkspace(normalized.softwareWorkspace, aggressive),
    prototypeViewState: stripFileReferences(normalized.prototypeViewState || {}),
    changeWorkflow: compactChangeWorkflowMemory(normalized.changeWorkflow, aggressive),
  };
}


function compactSoftwareWorkspace(value, aggressive = false) {
  if (!value || typeof value !== "object") return value;
  const source = asObject(value);
  const validation = asObject(source.validation);
  return {
    ...source,
    files: stripFileReferences(asObject(source.files)),
    bindings: asList(source.bindings).slice(0, 80),
    chat_messages: asList(source.chat_messages)
      .slice(-(aggressive ? 12 : 40))
      .map((item) => compactChatMessage(item, aggressive)),
    patch_history: asList(source.patch_history).slice(-(aggressive ? 8 : 24)).map((record) => ({
      patch_id: record?.patch_id || "",
      request: String(record?.request || "").slice(0, aggressive ? 600 : 2000),
      summary: String(record?.summary || "").slice(0, aggressive ? 400 : 1200),
      edits: asList(record?.edits).slice(0, 24),
      inverse_edits: asList(record?.inverse_edits).slice(0, 24),
      applied_at: record?.applied_at || 0,
    })),
    ui_state: {
      sidebar_view: String(source.ui_state?.sidebar_view || "explorer").slice(0, 64),
      sidebar_collapsed: Boolean(source.ui_state?.sidebar_collapsed),
      workspace_mode: String(source.ui_state?.workspace_mode || "editor").slice(0, 64),
      open_folders: asList(source.ui_state?.open_folders).map(String).slice(0, aggressive ? 16 : 40),
      file_query: String(source.ui_state?.file_query || "").slice(0, 500),
      requirement_query: String(source.ui_state?.requirement_query || "").slice(0, 500),
      selected_requirement_id: String(source.ui_state?.selected_requirement_id || "").slice(0, 256),
      open_paths: asList(source.ui_state?.open_paths).map(String).slice(-(aggressive ? 6 : 12)),
      agent_input: String(source.ui_state?.agent_input || "").slice(0, aggressive ? 4000 : 12000),
    },
    validation: {
      ...validation,
      stdout: String(validation.stdout || "").slice(-(aggressive ? 1000 : 5000)),
      stderr: String(validation.stderr || "").slice(-(aggressive ? 1000 : 5000)),
      issues: asList(validation.issues).slice(0, 80),
    },
  };
}

function persistenceCandidates(workspaces) {
  const normalized = (Array.isArray(workspaces) ? workspaces : [])
    .map(normalizeWorkspace)
    .filter((workspace) => workspace && hasMeaningfulWorkspaceProgress(workspace))
    .sort((a, b) => Number(b.updatedAt || 0) - Number(a.updatedAt || 0));
  const bounded = normalized.slice(0, MAX_PERSISTED_WORKSPACES);
  const normal = bounded.map((workspace, index) =>
    compactWorkspaceForPersistence(workspace, { aggressive: index >= 8 })
  );
  const aggressive = bounded.map((workspace) => compactWorkspaceForPersistence(workspace, { aggressive: true }));
  // Last-resort candidate retains the newest complete projects and a compact record of older ones.
  // This is preferable to silently losing the newly generated project when localStorage is near quota.
  const newestFirst = bounded.slice(0, 12).map((workspace, index) =>
    compactWorkspaceForPersistence(workspace, { aggressive: index >= 4 })
  );
  return [normal, aggressive, newestFirst];
}

function isQuotaError(error) {
  return Boolean(
    error && (
      error.name === "QuotaExceededError" ||
      error.name === "NS_ERROR_DOM_QUOTA_REACHED" ||
      error.code === 22 ||
      error.code === 1014
    )
  );
}


function indexedDbAvailable() {
  return typeof window !== "undefined" && typeof window.indexedDB !== "undefined";
}

function openWorkspaceBackupDb() {
  if (!indexedDbAvailable()) return Promise.resolve(null);
  return new Promise((resolve, reject) => {
    const request = window.indexedDB.open(WORKSPACE_BACKUP_DB, 1);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(WORKSPACE_BACKUP_STORE)) {
        db.createObjectStore(WORKSPACE_BACKUP_STORE);
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error("Workspace backup database could not be opened."));
  });
}

async function writeWorkspaceBackup(workspaces) {
  const db = await openWorkspaceBackupDb();
  if (!db) return false;
  return new Promise((resolve) => {
    const transaction = db.transaction(WORKSPACE_BACKUP_STORE, "readwrite");
    transaction.objectStore(WORKSPACE_BACKUP_STORE).put({
      version: WORKSPACE_VERSION,
      savedAt: Date.now(),
      workspaces,
    }, WORKSPACE_BACKUP_KEY);
    transaction.oncomplete = () => { db.close(); resolve(true); };
    transaction.onerror = () => { db.close(); resolve(false); };
    transaction.onabort = () => { db.close(); resolve(false); };
  });
}

function queueWorkspaceBackup(workspaces) {
  if (!indexedDbAvailable()) return;
  Promise.resolve().then(() => writeWorkspaceBackup(workspaces)).catch(() => {});
}

export async function loadWorkspaceBackup() {
  try {
    const db = await openWorkspaceBackupDb();
    if (!db) return [];
    const record = await new Promise((resolve) => {
      const transaction = db.transaction(WORKSPACE_BACKUP_STORE, "readonly");
      const request = transaction.objectStore(WORKSPACE_BACKUP_STORE).get(WORKSPACE_BACKUP_KEY);
      request.onsuccess = () => resolve(request.result || null);
      request.onerror = () => resolve(null);
      transaction.oncomplete = () => db.close();
      transaction.onerror = () => db.close();
      transaction.onabort = () => db.close();
    });
    const workspaces = Array.isArray(record?.workspaces) ? record.workspaces : [];
    return workspaces.map(normalizeWorkspace).filter((workspace) => workspace && hasMeaningfulWorkspaceProgress(workspace));
  } catch {
    return [];
  }
}

export function mergeWorkspaceSnapshots(primary, backup) {
  const merged = new Map();
  [...(Array.isArray(primary) ? primary : []), ...(Array.isArray(backup) ? backup : [])]
    .map(normalizeWorkspace)
    .filter(Boolean)
    .forEach((workspace) => {
      const current = merged.get(workspace.id);
      if (!current || Number(workspace.updatedAt || 0) > Number(current.updatedAt || 0)) {
        merged.set(workspace.id, workspace);
      }
    });
  return [...merged.values()].sort((a, b) => Number(b.updatedAt || 0) - Number(a.updatedAt || 0));
}

export function makeWorkspaceId(prefix = "workspace") {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

export function createWorkspace({
  id = makeWorkspaceId(),
  title = "Untitled hardware project",
  sourceConversationId = null,
  sourceConversationTitle = "",
} = {}) {
  const now = Date.now();
  return {
    version: WORKSPACE_VERSION,
    id,
    title: String(title || "Untitled hardware project").trim() || "Untitled hardware project",
    createdAt: now,
    updatedAt: now,
    sourceConversationId: sourceConversationId || null,
    sourceConversationTitle: sourceConversationTitle || "",
    sections: {
      chat: Boolean(sourceConversationId),
      architecture: false,
      connections: false,
      virtualPrototype: false,
      softwareWorkspace: false,
    },
    activeSection: sourceConversationId ? "chat" : "architecture",
    architecture: null,
    connections: null,
    virtualPrototype: null,
    softwareWorkspace: null,
    prototypeViewState: {},
    prototypeAssistantMessages: [],
    prototypeAssistantMode: "agent",
    changeWorkflow: normalizeChangeWorkflowMemory(),
    hasProgress: false,
  };
}

export function mergeArchitectureSnapshot(
  workspace,
  snapshot,
  { timestamp = Date.now() } = {},
) {
  if (!workspace || typeof workspace !== "object") return workspace;
  if (!snapshot || typeof snapshot !== "object") return workspace;
  const safeSnapshot = stripFileReferences(snapshot);
  const title = String(safeSnapshot.title || workspace.title || "Untitled hardware project").trim()
    || "Untitled hardware project";
  return {
    ...workspace,
    title,
    sections: { ...workspace.sections, architecture: true },
    hasProgress: true,
    architecture: safeSnapshot,
    updatedAt: timestamp,
  };
}


function hasMeaningfulArchitectureTitle(title) {
  const normalized = String(title || "").trim().toLowerCase();
  return Boolean(
    normalized &&
      !["untitled architecture", "untitled hardware project", "new architecture"].includes(normalized)
  );
}

export function hasMeaningfulWorkspaceProgress(workspace) {
  if (!workspace || typeof workspace !== "object") return false;
  const architecture = workspace.architecture || {};
  const connections = workspace.connections || {};
  return Boolean(
    hasMeaningfulArchitectureTitle(architecture.title) ||
      (Array.isArray(architecture.nodes) && architecture.nodes.length) ||
      (Array.isArray(architecture.edges) && architecture.edges.length) ||
      (Array.isArray(architecture.systemMap?.nodes) && architecture.systemMap.nodes.length) ||
      (Array.isArray(architecture.model?.system_map?.nodes) && architecture.model.system_map.nodes.length) ||
      Boolean(architecture.systemModel?.project_id || architecture.model?.system_model?.project_id) ||
      (Array.isArray(architecture.materials) && architecture.materials.length) ||
      (Array.isArray(architecture.assistantMessages) && architecture.assistantMessages.length > 1) ||
      (Array.isArray(architecture.auditor?.runs) && architecture.auditor.runs.length) ||
      (Array.isArray(architecture.auditor?.issues) && architecture.auditor.issues.length) ||
      (Array.isArray(workspace.virtualPrototype?.parts) && workspace.virtualPrototype.parts.length) ||
      Object.keys(asObject(workspace.softwareWorkspace?.files)).length ||
      connections.connectionData ||
      connections.hasProgress ||
      (Array.isArray(connections.materials) && connections.materials.length) ||
      (Array.isArray(connections.assistantMessages) && connections.assistantMessages.length > 1) ||
      hasMeaningfulConnectionProgress(connections.state)
  );
}

function normalizeSections(workspace) {
  const architecture = Boolean(
    workspace?.sections?.architecture ||
      workspace?.architecture?.nodes?.length ||
      workspace?.architecture?.systemMap?.nodes?.length ||
      workspace?.architecture?.model?.system_map?.nodes?.length ||
      workspace?.architecture?.systemModel?.project_id ||
      workspace?.architecture?.model?.system_model?.project_id ||
      workspace?.architecture?.materials?.length ||
      workspace?.architecture?.title,
  );
  const connections = Boolean(
    workspace?.sections?.connections ||
      workspace?.connections?.hasProgress ||
      workspace?.connections?.materials?.length ||
      workspace?.connections?.assistantMessages?.length > 1 ||
      hasMeaningfulConnectionProgress(workspace?.connections?.state),
  );

  const virtualPrototype = Boolean(
    workspace?.sections?.virtualPrototype ||
      workspace?.virtualPrototype?.parts?.length ||
      workspace?.architecture?.virtualPrototype?.parts?.length ||
      workspace?.architecture?.model?.virtual_prototype?.parts?.length,
  );

  const softwareWorkspace = Boolean(
    workspace?.sections?.softwareWorkspace ||
      Object.keys(asObject(workspace?.softwareWorkspace?.files)).length,
  );

  return {
    chat: Boolean(workspace?.sections?.chat || workspace?.sourceConversationId),
    architecture,
    connections,
    virtualPrototype,
    softwareWorkspace,
  };
}

export function normalizeWorkspace(workspace) {
  if (!workspace || typeof workspace.id !== "string") return null;
  const createdAt = Number(workspace.createdAt) || Date.now();
  const updatedAt = Number(workspace.updatedAt) || createdAt;
  const rawArchitecture = workspace.architecture && typeof workspace.architecture === "object"
    ? workspace.architecture
    : null;
  const rawConnections = workspace.connections && typeof workspace.connections === "object"
    ? workspace.connections
    : null;
  const persistedSystemModel = rawArchitecture?.systemModel || rawArchitecture?.model?.system_model || null;
  const architectureRevision = Number(
    rawArchitecture?.architectureRevision || persistedSystemModel?.revision || rawArchitecture?.model?.architecture_revision || 1,
  ) || 1;
  const schematicSourceRevision = Number(
    rawConnections?.schematicSourceRevision || rawConnections?.state?.architectureSourceRevision || 0,
  ) || 0;
  const hasSchematic = Boolean(
    rawConnections?.hasProgress || rawConnections?.connectionData || hasMeaningfulConnectionProgress(rawConnections?.state),
  );
  const persistedSystemMap = rawArchitecture?.systemMap || rawArchitecture?.model?.system_map || null;
  const persistedVirtualPrototype = workspace?.virtualPrototype || rawArchitecture?.virtualPrototype || rawArchitecture?.model?.virtual_prototype || null;
  const persistedSoftwareWorkspace = workspace?.softwareWorkspace && typeof workspace.softwareWorkspace === "object"
    ? workspace.softwareWorkspace
    : null;
  const allowedSections = new Set([
    "chat", "overview", "requirements", "system_design", "implementation", "verification", "changes",
    "project_settings", "project_library", "bom", "build_plan", "architecture", "connections",
    "virtual_prototype", "software_workspace",
  ]);
  const requestedActiveSection = rawArchitecture?.activeSection || workspace?.activeSection;
  const activeSection = allowedSections.has(requestedActiveSection)
    ? requestedActiveSection
    : "architecture";
  const architecture = rawArchitecture
    ? {
        ...rawArchitecture,
        systemMap: persistedSystemMap,
        systemModel: persistedSystemModel,
        virtualPrototype: persistedVirtualPrototype,
        prototypeViewState: rawArchitecture.prototypeViewState && typeof rawArchitecture.prototypeViewState === "object"
          ? rawArchitecture.prototypeViewState
          : {},
        activeSection,
        architectureViewMode: rawArchitecture.architectureViewMode || (
          Array.isArray(persistedSystemMap?.nodes) && persistedSystemMap.nodes.length
            ? "system_map"
            : "electrical_detail"
        ),
        architectureRevision,
        auditor: rawArchitecture.auditor && typeof rawArchitecture.auditor === "object"
          ? {
              status: "idle",
              runs: [],
              issues: [],
              operations: [],
              selectedOperationIds: [],
              evidenceRecords: [],
              lookupRequests: [],
              userDecisions: [],
              physicalTestRequirements: [],
              operationResults: [],
              progress: [],
              error: "",
              ...rawArchitecture.auditor,
            }
          : null,
      }
    : null;
  const connections = rawConnections
    ? {
        ...rawConnections,
        schematicSourceRevision,
        schematicSyncStatus: rawConnections.schematicSyncStatus || (
          hasSchematic && schematicSourceRevision !== architectureRevision
            ? "out_of_date"
            : hasSchematic
              ? "synced"
              : "not_generated"
        ),
      }
    : null;
  return {
    ...workspace,
    version: WORKSPACE_VERSION,
    title: String(workspace.title || "Untitled hardware project").trim() || "Untitled hardware project",
    createdAt,
    updatedAt,
    sourceConversationId: workspace.sourceConversationId || null,
    sourceConversationTitle: workspace.sourceConversationTitle || "",
    sections: normalizeSections({ ...workspace, architecture, connections }),
    architecture,
    connections,
    virtualPrototype: persistedVirtualPrototype,
    softwareWorkspace: persistedSoftwareWorkspace,
    prototypeViewState: workspace?.prototypeViewState && typeof workspace.prototypeViewState === "object" && Object.keys(workspace.prototypeViewState).length
      ? workspace.prototypeViewState
      : rawArchitecture?.prototypeViewState || {},
    changeWorkflow: normalizeChangeWorkflowMemory(workspace?.changeWorkflow || {}),
    activeSection,
    hasProgress: hasMeaningfulWorkspaceProgress({ ...workspace, architecture, connections, virtualPrototype: persistedVirtualPrototype, softwareWorkspace: persistedSoftwareWorkspace }),
  };
}

export function loadWorkspaces(storage = typeof window !== "undefined" ? window.localStorage : null) {
  if (!storage) return [];
  try {
    const parsed = JSON.parse(storage.getItem(WORKSPACE_STORAGE_KEY) || "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed
      .map(normalizeWorkspace)
      .filter((workspace) => workspace && hasMeaningfulWorkspaceProgress(workspace));
  } catch {
    return [];
  }
}

export function loadActiveWorkspaceId(storage = typeof window !== "undefined" ? window.localStorage : null) {
  if (!storage) return null;
  try {
    return storage.getItem(ACTIVE_WORKSPACE_STORAGE_KEY) || null;
  } catch {
    return null;
  }
}

export function saveWorkspaces(workspaces, storage = typeof window !== "undefined" ? window.localStorage : null) {
  if (!storage) return { ok: false, reason: "storage_unavailable", bytes: 0 };
  let candidates = [];
  let lastError = null;
  try {
    candidates = persistenceCandidates(workspaces);
  } catch (error) {
    lastError = error;
  }
  const durableCandidate = candidates[0] || candidates[1] || [];
  queueWorkspaceBackup(durableCandidate);
  for (let index = 0; index < candidates.length; index += 1) {
    try {
      const serialized = JSON.stringify(candidates[index]);
      const bytes = storageByteLength(serialized);
      // Prefer the aggressive candidate before asking localStorage to hold an unusually large item.
      if (index === 0 && bytes > STORAGE_TARGET_BYTES) continue;
      storage.setItem(WORKSPACE_STORAGE_KEY, serialized);
      return { ok: true, compacted: index > 0, bytes };
    } catch (error) {
      lastError = error;
      if (!isQuotaError(error)) break;
    }
  }
  // A failed setItem leaves the previously saved workspace record intact. Never crash React or
  // delete the last known-good project merely because browser storage is full.
  if (typeof console !== "undefined" && console.warn) {
    console.warn("Maverick could not persist the latest workspace snapshot.", lastError);
  }
  return {
    ok: false,
    reason: isQuotaError(lastError) ? "quota_exceeded" : "serialization_or_storage_failed",
    error: lastError || null,
    bytes: 0,
  };
}

export function saveActiveWorkspaceId(workspaceId, storage = typeof window !== "undefined" ? window.localStorage : null) {
  if (!storage) return false;
  try {
    if (workspaceId) storage.setItem(ACTIVE_WORKSPACE_STORAGE_KEY, workspaceId);
    else storage.removeItem(ACTIVE_WORKSPACE_STORAGE_KEY);
    return true;
  } catch {
    return false;
  }
}

export function workspaceSectionState(workspace) {
  return normalizeSections(workspace || {});
}

export function workspaceSectionCount(workspace) {
  return Object.values(workspaceSectionState(workspace)).filter(Boolean).length;
}

export function workspaceSummary(workspace) {
  const normalized = normalizeWorkspace(workspace);
  if (!normalized) return null;
  return {
    id: normalized.id,
    title: normalized.title,
    updatedAt: normalized.updatedAt,
    sourceConversationId: normalized.sourceConversationId,
    sections: workspaceSectionState(normalized),
    sectionCount: workspaceSectionCount(normalized),
  };
}

export function renameLinkedWorkspaceGroup(
  workspaces,
  { workspaceId = null, conversationId = null, title, timestamp = Date.now() } = {},
) {
  const nextTitle = String(title || "").trim();
  if (!nextTitle) return Array.isArray(workspaces) ? workspaces : [];

  const list = Array.isArray(workspaces) ? workspaces : [];
  const target = workspaceId ? list.find((workspace) => workspace.id === workspaceId) : null;
  const linkedConversationId = conversationId || target?.sourceConversationId || null;

  return list.map((workspace) => {
    const matches = linkedConversationId
      ? workspace.sourceConversationId === linkedConversationId
      : workspace.id === workspaceId;
    if (!matches) return workspace;
    return {
      ...workspace,
      title: nextTitle,
      sourceConversationTitle: linkedConversationId
        ? nextTitle
        : workspace.sourceConversationTitle,
      architecture:
        workspace.architecture && typeof workspace.architecture === "object"
          ? { ...workspace.architecture, title: nextTitle }
          : workspace.architecture,
      connections:
        workspace.connections && typeof workspace.connections === "object"
          ? { ...workspace.connections, title: nextTitle }
          : workspace.connections,
      updatedAt: timestamp,
    };
  });
}

export function stripFileReferences(value, seen = new WeakSet()) {
  if (value == null || typeof value !== "object") {
    return typeof value === "function" ? undefined : value;
  }
  if (typeof File !== "undefined" && value instanceof File) {
    return { name: value.name, type: value.type, size: value.size, unavailableAfterReload: true };
  }
  if (seen.has(value)) return undefined;
  seen.add(value);
  if (Array.isArray(value)) {
    const items = value.map((item) => stripFileReferences(item, seen)).filter((item) => item !== undefined);
    const metadata = Object.fromEntries(
      Object.entries(value)
        .filter(([key]) => !/^\d+$/.test(key))
        .map(([key, item]) => [key, stripFileReferences(item, seen)])
        .filter(([, item]) => item !== undefined),
    );
    seen.delete(value);
    return Object.keys(metadata).length ? { ...metadata, points: items } : items;
  }
  const constructorName = String(value?.constructor?.name || "");
  if (/^(Scene|PerspectiveCamera|OrthographicCamera|WebGLRenderer|Mesh|Material|BufferGeometry|Raycaster|Vector[234]|OrbitControls)$/.test(constructorName)) {
    seen.delete(value);
    return undefined;
  }
  const next = {};
  Object.entries(value).forEach(([key, item]) => {
    if (RUNTIME_ONLY_KEYS.has(key) || key.endsWith("Ref") || typeof item === "function") return;
    if (key === "sourcePdf" || key === "uploadedPdf") {
      if (item && typeof item === "object" && item.name) {
        next[`${key}Meta`] = {
          name: item.name,
          type: item.type || "",
          size: Number(item.size) || 0,
          unavailableAfterReload: true,
        };
      }
      return;
    }
    const serializable = stripFileReferences(item, seen);
    if (serializable !== undefined) next[key] = serializable;
  });
  seen.delete(value);
  return next;
}

export function hasMeaningfulConnectionProgress(state) {
  if (!state || typeof state !== "object") return false;
  return Boolean(
    (Array.isArray(state.traces) && state.traces.length) ||
      (Array.isArray(state.strapTraces) && state.strapTraces.length) ||
      (Array.isArray(state.schematicParts) && state.schematicParts.length) ||
      state.uploadedComponent?.sourceFileName ||
      state.uploadedComponent?.name && state.uploadedComponent?.id !== "sensor-1" ||
      state.connectionData,
  );
}

export function formatWorkspaceUpdatedAt(timestamp) {
  if (!timestamp) return "Not saved yet";
  const date = new Date(timestamp);
  const now = new Date();
  const sameDay = date.toDateString() === now.toDateString();
  return sameDay
    ? date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : date.toLocaleDateString([], { month: "short", day: "numeric" });
}
