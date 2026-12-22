const DEFAULT_VALIDATION = Object.freeze({
  status: "not_run",
  ok: null,
  summary: "Run syntax validation before downloading or flashing.",
  issues: [],
  command: "",
  stdout: "",
  stderr: "",
});

function list(value) {
  return Array.isArray(value) ? value : [];
}

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

const DEFAULT_UI_STATE = Object.freeze({
  sidebar_view: "explorer",
  sidebar_collapsed: false,
  sidebar_width: 288,
  assistant_width: 420,
  workspace_mode: "assistant",
  open_folders: ["include", "src", "config", "firmware", "tools"],
  open_paths: [],
  file_query: "",
  requirement_query: "",
  selected_requirement_id: "",
  composer_draft: "",
});

export function normalizeSoftwareWorkspace(value) {
  const source = object(value);
  const files = Object.fromEntries(
    Object.entries(object(source.files))
      .map(([path, content]) => [String(path || "").replace(/\\/g, "/"), String(content ?? "")])
      .filter(([path]) => path && !path.split("/").includes("..")),
  );
  const firstPath = Object.keys(files)[0] || "";
  const requestedActive = String(source.active_path || source.activePath || "");
  return {
    schema_version: Number(source.schema_version || 1),
    artifact_id: String(source.artifact_id || ""),
    artifact_type: String(source.artifact_type || ""),
    generation_mode: String(source.generation_mode || ""),
    canonical_status: String(source.canonical_status || (source.artifact_type === "canonical_firmware_model" ? "current" : "legacy")),
    preview_only: source.preview_only === true,
    can_commit: source.can_commit !== false && source.preview_only !== true,
    artifact_conversion_authority: String(source.artifact_conversion_authority || ""),
    source_architecture_blockers: list(source.source_architecture_blockers).map((item) => ({ ...object(item) })),
    project_id: String(source.project_id || ""),
    project_name: String(source.project_name || "maverick-project"),
    project_type: String(source.project_type || "configuration_bundle"),
    source_system_revision: Number(source.source_system_revision || source.architecture_revision || 1),
    architecture_revision: Number(source.architecture_revision || source.source_system_revision || 1),
    summary: String(source.summary || ""),
    target: { ...object(source.target) },
    modules: list(source.modules).map((module) => ({ ...module })),
    file_traceability: Object.fromEntries(Object.entries(object(source.file_traceability)).map(([path, ids]) => [path, list(ids)])),
    assumptions: list(source.assumptions),
    verification_items: list(source.verification_items).map((item) => ({ ...item })),
    generation_review: { ...object(source.generation_review) },
    generated_at: source.generated_at || "",
    files,
    bindings: list(source.bindings).map((binding) => ({ ...binding })),
    active_path: files[requestedActive] != null ? requestedActive : firstPath,
    pending_patch: source.pending_patch && typeof source.pending_patch === "object" ? source.pending_patch : null,
    patch_history: list(source.patch_history).map((item) => ({ ...item })),
    chat_messages: list(source.chat_messages).map((message) => ({ ...message })),
    validation: { ...DEFAULT_VALIDATION, ...object(source.validation) },
    ui_state: {
      ...DEFAULT_UI_STATE,
      ...object(source.ui_state),
      open_folders: list(object(source.ui_state).open_folders || DEFAULT_UI_STATE.open_folders).map((item) => String(item || "")).filter(Boolean),
      open_paths: list(object(source.ui_state).open_paths).map((item) => String(item || "")).filter(Boolean),
      sidebar_width: Number.isFinite(Number(object(source.ui_state).sidebar_width)) ? Number(object(source.ui_state).sidebar_width) : DEFAULT_UI_STATE.sidebar_width,
      assistant_width: Number.isFinite(Number(object(source.ui_state).assistant_width)) ? Number(object(source.ui_state).assistant_width) : DEFAULT_UI_STATE.assistant_width,
      selected_requirement_id: String(object(source.ui_state).selected_requirement_id || ""),
      file_query: String(object(source.ui_state).file_query || ""),
      requirement_query: String(object(source.ui_state).requirement_query || ""),
      composer_draft: String(object(source.ui_state).composer_draft || ""),
      sidebar_view: ["explorer", "requirements", "validation"].includes(String(object(source.ui_state).sidebar_view || "")) ? String(object(source.ui_state).sidebar_view) : DEFAULT_UI_STATE.sidebar_view,
      workspace_mode: ["assistant", "editor"].includes(String(object(source.ui_state).workspace_mode || "")) ? String(object(source.ui_state).workspace_mode) : (Object.keys(files).length ? "editor" : DEFAULT_UI_STATE.workspace_mode),
      sidebar_collapsed: Boolean(object(source.ui_state).sidebar_collapsed),
    },
  };
}

export function softwareWorkspaceHasContent(value) {
  return Object.keys(normalizeSoftwareWorkspace(value).files).length > 0;
}

export function updateSoftwareFile(workspace, path, content) {
  const current = normalizeSoftwareWorkspace(workspace);
  if (!(path in current.files)) return current;
  return {
    ...current,
    files: { ...current.files, [path]: String(content ?? "") },
    active_path: path,
    pending_patch: null,
    canonical_status: "modified",
    validation: {
      ...DEFAULT_VALIDATION,
      status: "stale",
      summary: "The project changed after its last validation.",
    },
  };
}

export function selectSoftwareFile(workspace, path) {
  const current = normalizeSoftwareWorkspace(workspace);
  if (!(path in current.files)) return current;
  return { ...current, active_path: path };
}

export function setPendingSoftwarePatch(workspace, patch) {
  const current = normalizeSoftwareWorkspace(workspace);
  return { ...current, pending_patch: patch || null };
}

export function appendSoftwareChat(workspace, messages) {
  const current = normalizeSoftwareWorkspace(workspace);
  return {
    ...current,
    chat_messages: [...current.chat_messages, ...list(messages)].slice(-80),
  };
}

function replaceExactLine(content, before, after) {
  const source = String(content ?? "");
  const index = source.indexOf(before);
  if (index < 0) {
    throw new Error(`The proposed line is no longer present: ${before}`);
  }
  return `${source.slice(0, index)}${after}${source.slice(index + before.length)}`;
}

export function applySoftwarePatch(workspace, patch = null) {
  const current = normalizeSoftwareWorkspace(workspace);
  const proposal = patch || current.pending_patch;
  const edits = list(proposal?.edits);
  if (!edits.length) return current;

  const nextFiles = { ...current.files };
  const inverseEdits = [];
  edits.forEach((edit) => {
    const path = String(edit.path || "");
    if (!(path in nextFiles)) throw new Error(`Patch target does not exist: ${path}`);
    nextFiles[path] = replaceExactLine(nextFiles[path], String(edit.before || ""), String(edit.after || ""));
    inverseEdits.unshift({ ...edit, before: edit.after, after: edit.before, before_value: edit.after_value, after_value: edit.before_value });
  });

  const historyRecord = {
    patch_id: proposal.patch_id || `software_patch_${Date.now()}`,
    request: proposal.request || "Architecture-linked software change",
    summary: proposal.summary || `Applied ${edits.length} software change${edits.length === 1 ? "" : "s"}.`,
    edits: edits.map((edit) => ({ ...edit })),
    inverse_edits: inverseEdits,
    applied_at: Date.now(),
  };

  return {
    ...current,
    files: nextFiles,
    pending_patch: null,
    patch_history: [...current.patch_history, historyRecord].slice(-30),
    active_path: edits[0]?.path || current.active_path,
    canonical_status: "modified",
    validation: {
      ...DEFAULT_VALIDATION,
      status: "stale",
      summary: "The approved patch changed generated source files. Validate again before downloading.",
    },
  };
}

export function rejectSoftwarePatch(workspace) {
  const current = normalizeSoftwareWorkspace(workspace);
  return { ...current, pending_patch: null };
}

export function undoSoftwarePatch(workspace) {
  const current = normalizeSoftwareWorkspace(workspace);
  const record = current.patch_history[current.patch_history.length - 1];
  if (!record) return current;
  const inverse = {
    patch_id: `${record.patch_id || "software_patch"}_undo`,
    request: `Undo ${record.request || "software patch"}`,
    summary: `Undo ${record.summary || "software patch"}`,
    edits: list(record.inverse_edits),
  };
  const undone = applySoftwarePatch({ ...current, pending_patch: inverse }, inverse);
  return {
    ...undone,
    patch_history: current.patch_history.slice(0, -1),
    validation: {
      ...DEFAULT_VALIDATION,
      status: "stale",
      summary: "The last approved software patch was undone. Validate again before downloading.",
    },
  };
}

export function setSoftwareValidation(workspace, validation) {
  const current = normalizeSoftwareWorkspace(workspace);
  return { ...current, validation: { ...DEFAULT_VALIDATION, ...object(validation) } };
}

export function setSoftwareWorkspaceUiState(workspace, partialUiState) {
  const current = normalizeSoftwareWorkspace(workspace);
  const patch = object(partialUiState);
  return {
    ...current,
    ui_state: {
      ...current.ui_state,
      ...patch,
      open_folders: list(patch.open_folders ?? current.ui_state.open_folders).map((item) => String(item || "")).filter(Boolean),
      open_paths: list(patch.open_paths ?? current.ui_state.open_paths).map((item) => String(item || "")).filter(Boolean),
      sidebar_width: Number.isFinite(Number(patch.sidebar_width)) ? Number(patch.sidebar_width) : current.ui_state.sidebar_width,
      assistant_width: Number.isFinite(Number(patch.assistant_width)) ? Number(patch.assistant_width) : current.ui_state.assistant_width,
      selected_requirement_id: String((patch.selected_requirement_id ?? current.ui_state.selected_requirement_id) || ""),
      file_query: String((patch.file_query ?? current.ui_state.file_query) || ""),
      requirement_query: String((patch.requirement_query ?? current.ui_state.requirement_query) || ""),
      composer_draft: String((patch.composer_draft ?? current.ui_state.composer_draft) || ""),
      sidebar_view: ["explorer", "requirements", "validation"].includes(String((patch.sidebar_view ?? current.ui_state.sidebar_view) || "")) ? String(patch.sidebar_view ?? current.ui_state.sidebar_view) : current.ui_state.sidebar_view,
      workspace_mode: ["assistant", "editor"].includes(String((patch.workspace_mode ?? current.ui_state.workspace_mode) || "")) ? String(patch.workspace_mode ?? current.ui_state.workspace_mode) : current.ui_state.workspace_mode,
      sidebar_collapsed: typeof (patch.sidebar_collapsed) === "boolean" ? patch.sidebar_collapsed : current.ui_state.sidebar_collapsed,
    },
  };
}

export function softwareFileTree(files) {
  const root = { type: "folder", name: "", path: "", children: [] };
  const folderIndex = new Map([["", root]]);

  Object.keys(object(files)).sort((a, b) => a.localeCompare(b)).forEach((filePath) => {
    const parts = filePath.split("/").filter(Boolean);
    let parent = root;
    let accumulated = "";
    parts.forEach((part, index) => {
      const isFile = index === parts.length - 1;
      accumulated = accumulated ? `${accumulated}/${part}` : part;
      if (isFile) {
        parent.children.push({ type: "file", name: part, path: filePath });
        return;
      }
      let folder = folderIndex.get(accumulated);
      if (!folder) {
        folder = { type: "folder", name: part, path: accumulated, children: [] };
        folderIndex.set(accumulated, folder);
        parent.children.push(folder);
      }
      parent = folder;
    });
  });

  const sortNodes = (nodes) => nodes
    .map((node) => node.type === "folder" ? { ...node, children: sortNodes(node.children) } : node)
    .sort((left, right) => {
      if (left.type !== right.type) return left.type === "folder" ? -1 : 1;
      return left.name.localeCompare(right.name);
    });

  return sortNodes(root.children);
}

function requirementValueLabel(requirement) {
  const item = object(requirement);
  if (item.value != null && item.value !== "") {
    const operator = String(item.operator || "").trim();
    const unit = String(item.unit || "").trim();
    return `${operator ? `${operator} ` : ""}${item.value}${unit && unit !== "none" ? ` ${unit}` : ""}`;
  }
  const specifications = object(item.specifications);
  const values = Object.entries(specifications).map(([key, value]) => {
    const label = key.replace(/_/g, " ");
    return `${label}: ${value}`;
  });
  return values.join(" · ");
}

function requirementAcceptanceText(requirement) {
  const criteria = requirement?.acceptance_criteria;
  if (typeof criteria === "string") return criteria;
  return String(object(criteria).description || "");
}

export function softwareRequirements(architecture, workspace) {
  const model = object(architecture);
  const normalizedWorkspace = normalizeSoftwareWorkspace(workspace);
  const candidates = [];
  const pushList = (items, kind = "requirement") => {
    list(items).forEach((item, index) => {
      if (typeof item === "string") {
        candidates.push({
          id: `${kind}_${index + 1}`,
          title: item,
          statement: item,
          source: kind,
        });
      } else if (item && typeof item === "object") {
        candidates.push({ ...item, __kind: kind, __index: index });
      }
    });
  };

  pushList(model.requirements, "canonical requirement");
  pushList(model.typed_requirements || model.typedRequirements, "canonical requirement");
  pushList(object(model.system_model || model.systemModel).requirements, "canonical requirement");
  pushList(object(model.canonical_model || model.canonicalModel).requirements, "canonical requirement");

  const systemMap = object(model.system_map || model.systemMap);
  list(systemMap.nodes).forEach((node, index) => {
    if (String(node?.domain || "").toLowerCase() !== "requirements") return;
    candidates.push({ ...node, __kind: "system map requirement", __index: index });
  });

  if (!candidates.length) {
    normalizedWorkspace.bindings.forEach((binding, index) => {
      candidates.push({
        id: `binding_requirement_${binding.variable || index + 1}`,
        title: binding.label || binding.variable,
        statement: binding.requirement || "Canonical firmware binding.",
        value: binding.value,
        unit: binding.unit,
        source_ids: binding.source_ids,
        verification_status: "linked",
        __kind: "firmware binding",
        __index: index,
      });
    });
  }

  const traceability = object(normalizedWorkspace.file_traceability);
  const byId = new Map();
  candidates.forEach((raw, index) => {
    const item = object(raw);
    const id = String(item.id || item.requirement_id || item.subject || `software_requirement_${index + 1}`);
    const title = String(item.title || item.label || item.name || item.statement || item.summary || `Requirement ${index + 1}`);
    const statement = String(item.statement || item.summary || item.description || title);
    const sourceIds = Array.from(new Set([
      id,
      ...list(item.source_ids || item.sourceIds),
      ...list(item.requirement_ids || item.requirementIds),
    ].map((value) => String(value || "").trim()).filter(Boolean)));
    const relatedPaths = new Set();

    Object.entries(traceability).forEach(([path, ids]) => {
      if (list(ids).some((sourceId) => sourceIds.includes(String(sourceId)))) relatedPaths.add(path);
    });
    normalizedWorkspace.bindings.forEach((binding) => {
      const bindingIds = list(binding.source_ids || binding.sourceIds).map(String);
      const textMatches = String(binding.requirement || "").toLowerCase().includes(title.toLowerCase());
      if (bindingIds.some((sourceId) => sourceIds.includes(sourceId)) || textMatches) relatedPaths.add(String(binding.path || ""));
    });

    const normalized = {
      id,
      title,
      statement,
      value_label: requirementValueLabel(item),
      status: String(item.verification_status || item.status || (item.priority === "required" ? "required" : "specified")),
      priority: String(item.priority || (item.optional ? "optional" : "required")),
      source: String(item.source || item.__kind || "canonical model"),
      verification_method: String(item.verification_method || item.verificationMethod || ""),
      acceptance_criteria: requirementAcceptanceText(item),
      unresolved_questions: list(item.unresolved_questions || item.unresolvedQuestions).map(String),
      source_ids: sourceIds,
      related_paths: [...relatedPaths].filter(Boolean).sort(),
    };

    const dedupeKey = `${id}::${statement}`.toLowerCase();
    if (!byId.has(dedupeKey)) byId.set(dedupeKey, normalized);
  });

  return [...byId.values()];
}

// Backward-compatible alias for callers created before the workspace-specific name.
export const setSoftwareUiState = setSoftwareWorkspaceUiState;
