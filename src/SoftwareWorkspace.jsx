import { useEffect, useMemo, useRef, useState } from "react";
import {
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  CircleDot,
  Code2,
  Download,
  FileCode2,
  Files,
  Folder,
  FolderOpen,
  GitCompareArrows,
  Link2,
  ListChecks,
  LoaderCircle,
  PanelLeftClose,
  PanelLeftOpen,
  GripVertical,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import { apiFetch, apiUrl } from "./apiConfig";
import MaverickMark from "./MaverickMark.jsx";
import {
  appendSoftwareChat,
  applySoftwarePatch,
  normalizeSoftwareWorkspace,
  rejectSoftwarePatch,
  selectSoftwareFile,
  setPendingSoftwarePatch,
  setSoftwareValidation,
  setSoftwareWorkspaceUiState,
  softwareFileTree,
  softwareRequirements,
  softwareWorkspaceHasContent,
  undoSoftwarePatch,
  updateSoftwareFile,
} from "./softwareWorkspace.js";
import { highlightSoftwareCodeSegments, softwareLanguageForPath } from "./softwareSyntax.js";

function uniqueId(prefix) {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function formatValue(binding) {
  if (binding?.value == null) return "—";
  return `${binding.value}${binding.unit ? ` ${binding.unit}` : ""}`;
}

function validationTone(validation) {
  if (validation?.status === "running") return "running";
  if (validation?.ok === true || validation?.status === "passed") return "passed";
  if (validation?.ok === false || validation?.status === "failed") return "failed";
  if (validation?.status === "stale") return "stale";
  return "idle";
}

function validationLabel(validation) {
  if (validation?.status === "passed") return "Passed";
  if (validation?.status === "failed") return "Failed";
  if (validation?.status === "running") return "Running";
  if (validation?.status === "stale") return "Stale";
  return "Not validated";
}

function filterFileTree(nodes, query) {
  const needle = String(query || "").trim().toLowerCase();
  if (!needle) return nodes;
  return nodes.flatMap((node) => {
    if (node.type === "file") return node.path.toLowerCase().includes(needle) ? [node] : [];
    const children = filterFileTree(node.children || [], needle);
    return children.length || node.path.toLowerCase().includes(needle) ? [{ ...node, children }] : [];
  });
}

function mergeSoftwareGenerationProgress(current, event) {
  const safe = Array.isArray(current) ? current : [];
  if (!event?.id) return safe;
  const index = safe.findIndex((item) => item?.id === event.id);
  if (index < 0) return [...safe, event];
  return safe.map((item, itemIndex) => itemIndex === index ? { ...item, ...event } : item);
}

function FileTreeNodes({ nodes, depth = 0, activePath, openFolders, onToggleFolder, onOpenFile }) {
  return nodes.map((node) => {
    if (node.type === "file") {
      return (
        <button
          key={node.path}
          type="button"
          className={`software-tree-file ${activePath === node.path ? "active" : ""}`}
          style={{ "--tree-depth": depth }}
          onClick={() => onOpenFile(node.path)}
          title={node.path}
        >
          <span className="software-tree-chevron-spacer" />
          <FileCode2 size={14} />
          <span>{node.name}</span>
        </button>
      );
    }
    const open = openFolders.has(node.path);
    return (
      <div key={node.path} className="software-tree-folder">
        <button
          type="button"
          className="software-tree-folder-row"
          style={{ "--tree-depth": depth }}
          onClick={() => onToggleFolder(node.path)}
          title={node.path}
        >
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          {open ? <FolderOpen size={14} /> : <Folder size={14} />}
          <span>{node.name}</span>
        </button>
        {open ? (
          <FileTreeNodes
            nodes={node.children || []}
            depth={depth + 1}
            activePath={activePath}
            openFolders={openFolders}
            onToggleFolder={onToggleFolder}
            onOpenFile={onOpenFile}
          />
        ) : null}
      </div>
    );
  });
}

function RequirementCard({ requirement, active, onClick }) {
  return (
    <button type="button" className={`software-requirement-card ${active ? "active" : ""}`} onClick={onClick}>
      <div className="software-requirement-card-head">
        <span className={`software-requirement-status ${requirement.status}`}>{requirement.status || "specified"}</span>
        {requirement.value_label ? <strong>{requirement.value_label}</strong> : null}
      </div>
      <h4>{requirement.title}</h4>
      <p>{requirement.statement}</p>
      <footer>
        <span>{requirement.related_paths.length ? `${requirement.related_paths.length} linked file${requirement.related_paths.length === 1 ? "" : "s"}` : "No firmware file linked"}</span>
        <em>{requirement.source}</em>
      </footer>
    </button>
  );
}

export default function SoftwareWorkspace({
  architecture,
  workspace,
  generating = false,
  generationError = "",
  onWorkspaceChange,
  onGenerate,
  currentSection = "software_workspace",
  onSectionChange,
  onBackToLifecycle,
}) {
  const normalized = useMemo(() => normalizeSoftwareWorkspace(workspace), [workspace]);
  const uiState = normalized.ui_state || {};
  const [agentInput, setAgentInput] = useState(() => uiState.composer_draft || "");
  const [agentBusy, setAgentBusy] = useState(false);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [generationMessages, setGenerationMessages] = useState([]);
  const [generationProgress, setGenerationProgress] = useState([]);
  const [regenerateRequested, setRegenerateRequested] = useState(false);
  const [openFolders, setOpenFolders] = useState(() => new Set(Array.isArray(uiState.open_folders) && uiState.open_folders.length ? uiState.open_folders : ["include", "src", "config", "firmware", "tools"]));
  const [sidebarView, setSidebarView] = useState(() => uiState.sidebar_view || "explorer");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => Boolean(uiState.sidebar_collapsed));
  const [workspaceMode, setWorkspaceMode] = useState(() => uiState.workspace_mode || (softwareWorkspaceHasContent(normalized) ? "editor" : "assistant"));
  const [fileQuery, setFileQuery] = useState(() => uiState.file_query || "");
  const [requirementQuery, setRequirementQuery] = useState(() => uiState.requirement_query || "");
  const [selectedRequirementId, setSelectedRequirementId] = useState(() => uiState.selected_requirement_id || "");
  const [openPaths, setOpenPaths] = useState(() => Array.isArray(uiState.open_paths) && uiState.open_paths.length ? uiState.open_paths : (normalized.active_path ? [normalized.active_path] : []));
  const [sidebarWidth, setSidebarWidth] = useState(() => Number.isFinite(Number(uiState.sidebar_width)) ? Number(uiState.sidebar_width) : 288);
  const [assistantWidth, setAssistantWidth] = useState(() => Number.isFinite(Number(uiState.assistant_width)) ? Number(uiState.assistant_width) : 420);
  const [cursor, setCursor] = useState({ line: 1, column: 1 });
  const lineNumberRef = useRef(null);
  const highlightRef = useRef(null);
  const editorRef = useRef(null);
  const agentInputRef = useRef(null);
  const agentMessagesRef = useRef(null);
  const sidebarResizeRef = useRef({ startX: 0, startWidth: 0 });
  const assistantResizeRef = useRef({ startX: 0, startWidth: 0 });
  const latestWorkspaceRef = useRef(normalized);

  const activeContent = normalized.files[normalized.active_path] ?? "";

  useEffect(() => {
    latestWorkspaceRef.current = normalized;
  }, [normalized]);

  useEffect(() => {
    if (typeof window === "undefined") return undefined;
    const flushSoftwareWorkspace = () => onWorkspaceChange?.(latestWorkspaceRef.current);
    window.addEventListener("pagehide", flushSoftwareWorkspace);
    window.addEventListener("beforeunload", flushSoftwareWorkspace);
    return () => {
      window.removeEventListener("pagehide", flushSoftwareWorkspace);
      window.removeEventListener("beforeunload", flushSoftwareWorkspace);
    };
  }, [onWorkspaceChange]);

  useEffect(() => { persistUiState({ composer_draft: agentInput }); }, [agentInput]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { persistUiState({ open_folders: [...openFolders] }); }, [openFolders]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { persistUiState({ sidebar_view: sidebarView, sidebar_collapsed: sidebarCollapsed, file_query: fileQuery, requirement_query: requirementQuery, selected_requirement_id: selectedRequirementId, open_paths: openPaths, workspace_mode: workspaceMode, sidebar_width: sidebarWidth, assistant_width: assistantWidth }); }, [sidebarView, sidebarCollapsed, fileQuery, requirementQuery, selectedRequirementId, openPaths, workspaceMode, sidebarWidth, assistantWidth]); // eslint-disable-line react-hooks/exhaustive-deps
  const fileTree = useMemo(() => softwareFileTree(normalized.files), [normalized.files]);
  const filteredFileTree = useMemo(() => filterFileTree(fileTree, fileQuery), [fileTree, fileQuery]);
  const requirements = useMemo(() => softwareRequirements(architecture, normalized), [architecture, normalized]);
  const filteredRequirements = useMemo(() => {
    const needle = requirementQuery.trim().toLowerCase();
    if (!needle) return requirements;
    return requirements.filter((item) => `${item.title} ${item.statement} ${item.value_label}`.toLowerCase().includes(needle));
  }, [requirements, requirementQuery]);
  const pendingPatch = normalized.pending_patch;
  const validation = normalized.validation || {};
  const hasContent = softwareWorkspaceHasContent(normalized);
  const language = softwareLanguageForPath(normalized.active_path);
  const highlightedSegments = useMemo(
    () => highlightSoftwareCodeSegments(activeContent, normalized.active_path),
    [activeContent, normalized.active_path],
  );

  useEffect(() => {
    if (!softwareWorkspaceHasContent(normalized) || normalized.active_path) return;
    const firstPath = Object.keys(normalized.files)[0];
    if (firstPath) onWorkspaceChange?.(selectSoftwareFile(normalized, firstPath));
  }, [normalized, onWorkspaceChange]);

  useEffect(() => {
    if (!normalized.active_path) return;
    setOpenPaths((current) => current.includes(normalized.active_path) ? current : [...current, normalized.active_path].slice(-8));
  }, [normalized.active_path]);

  useEffect(() => {
    if (!agentMessagesRef.current) return;
    agentMessagesRef.current.scrollTop = agentMessagesRef.current.scrollHeight;
  }, [normalized.chat_messages, generationMessages, generationProgress, agentBusy, pendingPatch]);

  useEffect(() => {
    if (!hasContent) setWorkspaceMode("assistant");
  }, [hasContent]);

  useEffect(() => {
    setAgentInput(uiState.composer_draft || "");
    setOpenFolders(new Set(Array.isArray(uiState.open_folders) && uiState.open_folders.length ? uiState.open_folders : ["include", "src", "config", "firmware", "tools"]));
    setSidebarView(uiState.sidebar_view || "explorer");
    setSidebarCollapsed(Boolean(uiState.sidebar_collapsed));
    setWorkspaceMode(uiState.workspace_mode || (softwareWorkspaceHasContent(normalized) ? "editor" : "assistant"));
    setFileQuery(uiState.file_query || "");
    setRequirementQuery(uiState.requirement_query || "");
    setSelectedRequirementId(uiState.selected_requirement_id || "");
    setOpenPaths(Array.isArray(uiState.open_paths) && uiState.open_paths.length ? uiState.open_paths : (normalized.active_path ? [normalized.active_path] : []));
    setSidebarWidth(Number.isFinite(Number(uiState.sidebar_width)) ? Number(uiState.sidebar_width) : 288);
    setAssistantWidth(Number.isFinite(Number(uiState.assistant_width)) ? Number(uiState.assistant_width) : 420);
  }, [normalized.artifact_id, normalized.source_system_revision]); // eslint-disable-line react-hooks/exhaustive-deps

  const commit = (next) => onWorkspaceChange?.(normalizeSoftwareWorkspace(next));

  const persistUiState = (partial = {}) => commit(setSoftwareWorkspaceUiState(normalized, {
    sidebar_view: sidebarView,
    sidebar_collapsed: sidebarCollapsed,
    sidebar_width: sidebarWidth,
    assistant_width: assistantWidth,
    workspace_mode: workspaceMode,
    open_folders: [...openFolders],
    open_paths: openPaths,
    file_query: fileQuery,
    requirement_query: requirementQuery,
    selected_requirement_id: selectedRequirementId,
    composer_draft: agentInput,
    ...partial,
  }));

  const appendChat = (messages) => {
    const next = appendSoftwareChat(normalized, messages);
    commit(next);
    return next;
  };

  const openFile = (path) => {
    commit(selectSoftwareFile(normalized, path));
    setOpenPaths((current) => current.includes(path) ? current : [...current, path].slice(-8));
  };

  const closeFileTab = (path) => {
    setOpenPaths((current) => {
      const next = current.filter((item) => item !== path);
      if (normalized.active_path === path) {
        const fallback = next[next.length - 1] || Object.keys(normalized.files).find((candidate) => candidate !== path);
        if (fallback) requestAnimationFrame(() => commit(selectSoftwareFile(normalized, fallback)));
      }
      return next;
    });
  };

  const toggleFolder = (path) => setOpenFolders((current) => {
    const next = new Set(current);
    if (next.has(path)) next.delete(path);
    else next.add(path);
    return next;
  });

  const openRequirement = (requirement) => {
    setSelectedRequirementId(requirement.id);
    setSidebarView("requirements");
    if (requirement.related_paths[0] && normalized.files[requirement.related_paths[0]] != null) {
      openFile(requirement.related_paths[0]);
    }
  };

  const startSidebarResize = (event) => {
    sidebarResizeRef.current = { startX: event.clientX, startWidth: sidebarWidth };
    const onMove = (moveEvent) => setSidebarWidth(Math.max(240, Math.min(420, sidebarResizeRef.current.startWidth + (moveEvent.clientX - sidebarResizeRef.current.startX))));
    const onUp = () => { document.body.classList.remove("is-resizing-panel"); window.removeEventListener("pointermove", onMove); window.removeEventListener("pointerup", onUp); };
    document.body.classList.add("is-resizing-panel");
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  const startAssistantResize = (event) => {
    assistantResizeRef.current = { startX: event.clientX, startWidth: assistantWidth };
    const onMove = (moveEvent) => setAssistantWidth(Math.max(360, Math.min(560, assistantResizeRef.current.startWidth - (moveEvent.clientX - assistantResizeRef.current.startX))));
    const onUp = () => { document.body.classList.remove("is-resizing-panel"); window.removeEventListener("pointermove", onMove); window.removeEventListener("pointerup", onUp); };
    document.body.classList.add("is-resizing-panel");
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  const generateFirmware = async (explicitPrompt = "", forceReplace = false) => {
    const prompt = String(explicitPrompt || agentInput).trim();
    if (!prompt || agentBusy || generating) return;
    const replacing = Boolean(forceReplace || (hasContent && regenerateRequested));
    if (replacing) setRegenerateRequested(true);
    const userMessage = { id: uniqueId("software_generation_user"), role: "user", content: prompt };
    setAgentInput("");
    setAgentBusy(true);
    setWorkspaceMode("assistant");
    setGenerationProgress([]);
    setGenerationMessages([userMessage]);
    try {
      const generated = await onGenerate?.({
        prompt,
        replaceExisting: replacing,
        onProgress: (event) => setGenerationProgress((current) => mergeSoftwareGenerationProgress(current, event)),
      });
      if (!generated) {
        setGenerationMessages((current) => [...current, {
          id: uniqueId("software_generation_cancelled"),
          role: "assistant",
          content: replacing ? "Regeneration was cancelled. The existing firmware was left unchanged." : "Firmware generation did not start.",
        }]);
        return;
      }
      const generatedValidation = generated.validation || {};
      const passed = generatedValidation.ok === true || generatedValidation.status === "passed";
      const assistantMessage = {
        id: uniqueId("software_generation_agent"),
        role: "assistant",
        content: passed
          ? `${generated.summary || "Canonical firmware generated."} Manifest, traceability, and locally available syntax preflight passed. Hardware-dependent behavior still requires the listed verification items before flashing.`
          : `${generated.summary || "Canonical firmware generated."} Local preflight still reports blocking issues. Open Validation and repair those issues before downloading or flashing.`,
      };
      const enriched = appendSoftwareChat(generated, [userMessage, assistantMessage]);
      commit(enriched);
      setGenerationMessages([]);
      setGenerationProgress([]);
      setRegenerateRequested(false);
    } catch (error) {
      setGenerationMessages((current) => [...current, {
        id: uniqueId("software_generation_error"),
        role: "assistant",
        content: error?.message || "The Software Agent could not generate the firmware artifact.",
        error: true,
      }]);
    } finally {
      setAgentBusy(false);
    }
  };

  const submitAssistantPrompt = () => {
    if (!hasContent || regenerateRequested) {
      generateFirmware();
      return;
    }
    proposePatch();
  };

  const proposePatch = async () => {
    const prompt = agentInput.trim();
    if (!prompt || agentBusy) return;
    setAgentInput("");
    setAgentBusy(true);
    setWorkspaceMode("assistant");
    const userMessage = { id: uniqueId("software_user"), role: "user", content: prompt };
    let nextWorkspace = appendSoftwareChat(normalized, [userMessage]);
    commit(nextWorkspace);
    try {
      const response = await apiFetch(apiUrl("api/software/patch/propose"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prompt,
          architecture,
          files: nextWorkspace.files,
          bindings: nextWorkspace.bindings,
          file_traceability: nextWorkspace.file_traceability,
          active_path: nextWorkspace.active_path,
          requirements,
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload?.error || "The software agent could not propose a patch.");
      const patch = payload.patch || {};
      const assistantMessage = {
        id: uniqueId("software_agent"),
        role: "assistant",
        content: patch.status === "proposed"
          ? `${patch.summary} I mapped every edit to the canonical system model. Review the exact diff before applying it.`
          : patch.summary || "No safe, traceable firmware change was found for that request.",
      };
      nextWorkspace = appendSoftwareChat(nextWorkspace, [assistantMessage]);
      nextWorkspace = setPendingSoftwarePatch(nextWorkspace, patch.status === "proposed" ? patch : null);
      commit(nextWorkspace);
    } catch (error) {
      commit(appendSoftwareChat(nextWorkspace, [{
        id: uniqueId("software_error"),
        role: "assistant",
        content: error?.message || "The software agent could not propose a patch.",
        error: true,
      }]));
    } finally {
      setAgentBusy(false);
    }
  };

  const approvePatch = () => {
    try {
      const applied = applySoftwarePatch(normalized);
      commit(appendSoftwareChat(applied, [{
        id: uniqueId("software_applied"),
        role: "assistant",
        content: `${pendingPatch?.summary || "Patch"} approved and applied. Validation is now stale; rerun it before downloading or flashing.`,
      }]));
    } catch (error) {
      appendChat([{
        id: uniqueId("software_apply_error"),
        role: "assistant",
        content: error?.message || "The patch could not be applied because the source changed.",
        error: true,
      }]);
    }
  };

  const rejectPatch = () => {
    const rejected = rejectSoftwarePatch(normalized);
    commit(appendSoftwareChat(rejected, [{
      id: uniqueId("software_rejected"),
      role: "assistant",
      content: "Patch rejected. No project files changed.",
    }]));
  };

  const undoPatch = () => {
    if (!normalized.patch_history.length) return;
    const undone = undoSoftwarePatch(normalized);
    commit(appendSoftwareChat(undone, [{
      id: uniqueId("software_undo"),
      role: "assistant",
      content: "The last approved software patch was undone.",
    }]));
  };

  const validate = async () => {
    if (!softwareWorkspaceHasContent(normalized) || validation.status === "running") return;
    setSidebarView("validation");
    setSidebarCollapsed(false);
    let nextWorkspace = setSoftwareValidation(normalized, {
      status: "running",
      ok: null,
      summary: "Running canonical manifest and project syntax validation…",
      issues: [],
    });
    commit(nextWorkspace);
    try {
      const response = await apiFetch(apiUrl("api/software/validate"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ files: normalized.files }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload?.error || "Validation failed to start.");
      nextWorkspace = setSoftwareValidation(nextWorkspace, payload.validation || {});
      commit(nextWorkspace);
    } catch (error) {
      commit(setSoftwareValidation(nextWorkspace, {
        status: "failed",
        ok: false,
        summary: error?.message || "Validation failed.",
        issues: [],
      }));
    }
  };

  const downloadProject = async () => {
    if (!softwareWorkspaceHasContent(normalized) || downloadBusy) return;
    setDownloadBusy(true);
    try {
      const response = await apiFetch(apiUrl("api/software/download"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_name: normalized.project_name, files: normalized.files }),
      });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload?.error || "Project download failed.");
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${normalized.project_name || "maverick-project"}.zip`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (error) {
      appendChat([{
        id: uniqueId("software_download_error"),
        role: "assistant",
        content: error?.message || "Project download failed.",
        error: true,
      }]);
    } finally {
      setDownloadBusy(false);
    }
  };

  const syncEditorScroll = (target) => {
    if (lineNumberRef.current) lineNumberRef.current.scrollTop = target.scrollTop;
    if (highlightRef.current) {
      highlightRef.current.scrollTop = target.scrollTop;
      highlightRef.current.scrollLeft = target.scrollLeft;
    }
  };

  const updateCursorPosition = (target = editorRef.current) => {
    if (!target) return;
    const before = target.value.slice(0, target.selectionStart);
    const line = before.split("\n").length;
    const lastBreak = before.lastIndexOf("\n");
    setCursor({ line, column: target.selectionStart - lastBreak });
  };

  const replaceEditorSelection = (replacement, selectionStart, selectionEnd) => {
    const target = editorRef.current;
    if (!target) return;
    const start = target.selectionStart;
    const end = target.selectionEnd;
    const nextContent = `${activeContent.slice(0, start)}${replacement}${activeContent.slice(end)}`;
    commit(updateSoftwareFile(normalized, normalized.active_path, nextContent));
    requestAnimationFrame(() => {
      target.focus();
      target.setSelectionRange(selectionStart, selectionEnd);
      updateCursorPosition(target);
    });
  };

  const handleEditorKeyDown = (event) => {
    const target = event.currentTarget;
    if (event.key === "Tab") {
      event.preventDefault();
      const start = target.selectionStart;
      const end = target.selectionEnd;
      if (start === end) {
        if (event.shiftKey) {
          const lineStart = activeContent.lastIndexOf("\n", start - 1) + 1;
          const removable = activeContent.slice(lineStart, start).match(/^ {1,2}/)?.[0] || "";
          if (removable) {
            const next = `${activeContent.slice(0, lineStart)}${activeContent.slice(lineStart + removable.length)}`;
            commit(updateSoftwareFile(normalized, normalized.active_path, next));
            requestAnimationFrame(() => target.setSelectionRange(start - removable.length, end - removable.length));
          }
        } else {
          replaceEditorSelection("  ", start + 2, start + 2);
        }
        return;
      }
      const lineStart = activeContent.lastIndexOf("\n", start - 1) + 1;
      const selected = activeContent.slice(lineStart, end);
      const transformed = event.shiftKey
        ? selected.replace(/^ {1,2}/gm, "")
        : selected.replace(/^/gm, "  ");
      const next = `${activeContent.slice(0, lineStart)}${transformed}${activeContent.slice(end)}`;
      commit(updateSoftwareFile(normalized, normalized.active_path, next));
      requestAnimationFrame(() => target.setSelectionRange(lineStart, lineStart + transformed.length));
      return;
    }
    if (event.key === "Enter") {
      const start = target.selectionStart;
      const end = target.selectionEnd;
      const lineStart = activeContent.lastIndexOf("\n", start - 1) + 1;
      const currentLine = activeContent.slice(lineStart, start);
      const indentation = currentLine.match(/^\s*/)?.[0] || "";
      const extra = /(?:\{|:|\(|\[)\s*$/.test(currentLine) ? "  " : "";
      if (indentation || extra) {
        event.preventDefault();
        const inserted = `\n${indentation}${extra}`;
        replaceEditorSelection(inserted, start + inserted.length, start + inserted.length);
      }
      return;
    }
    requestAnimationFrame(() => updateCursorPosition(target));
  };

  const tone = validationTone(validation);
  const workspaceHeader = (showActions = false) => (
    <header className="software-workspace-header unified-software-header">
      <div className="software-workspace-title">
        <button
          type="button"
          className="software-workspace-home"
          onClick={onBackToLifecycle}
          aria-label="Back to Overview"
          title="Back to Overview"
        >
          <MaverickMark />
        </button>
        <Code2 size={17} />
        <div>
          <span>{normalized.artifact_type === "canonical_firmware_model" ? "CANONICAL FIRMWARE" : "SOFTWARE WORKSPACE"}</span>
          <strong>{hasContent ? normalized.project_name : "Firmware"}</strong>
        </div>
        {hasContent ? (
          <em className={normalized.canonical_status === "current" ? "is-current" : ""}>
            System r{normalized.source_system_revision || normalized.architecture_revision}
          </em>
        ) : null}
      </div>

      <div className="software-workspace-actions">
        {showActions ? (
          <>
            <button
              type="button"
              className={`software-ai-assistant ${workspaceMode === "assistant" ? "active" : ""}`}
              onClick={() => {
                setWorkspaceMode((current) => current === "assistant" ? "editor" : "assistant");
                requestAnimationFrame(() => agentInputRef.current?.focus());
              }}
            >
              {workspaceMode === "assistant" ? <X size={15} /> : <Sparkles size={15} />}
              {workspaceMode === "assistant" ? "Hide Assistant" : "AI Assistant"}
            </button>
            <button type="button" className="secondary" onClick={undoPatch} disabled={!normalized.patch_history.length} title="Undo last approved patch">
              <RotateCcw size={15} /> Undo
            </button>
            <button type="button" className={`software-validation-button ${tone}`} onClick={validate} disabled={validation.status === "running"}>
              {validation.status === "running" ? <LoaderCircle className="spin" size={15} /> : <ShieldCheck size={15} />}
              Validate
            </button>
            <button
              type="button"
              className="secondary"
              onClick={() => {
                setWorkspaceMode("assistant");
                generateFirmware(
                  "Regenerate the complete project software from the current canonical system model. Preserve represented controllers, interfaces, control authority, safety topology, requirements, and traceability. Improve completeness and repair locally detectable code issues without inventing pins, ratings, protocols, capabilities, or verification evidence.",
                  true,
                );
              }}
              disabled={generating}
            >
              {generating ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={15} />} Regenerate
            </button>
            <button type="button" onClick={downloadProject} disabled={downloadBusy}>
              {downloadBusy ? <LoaderCircle className="spin" size={15} /> : <Download size={15} />} Download
            </button>
          </>
        ) : (
          <button
            type="button"
            className="software-ai-assistant active"
            onClick={() => {
              setWorkspaceMode("assistant");
              requestAnimationFrame(() => agentInputRef.current?.focus());
            }}
          >
            <Sparkles size={15} /> AI Assistant
          </button>
        )}
      </div>
    </header>
  );

  const lines = activeContent.split("\n");
  const selectedRequirement = requirements.find((item) => item.id === selectedRequirementId);

  const renderSidebar = () => {
    if (sidebarView === "requirements") {
      return (
        <>
          <div className="software-side-panel-title">
            <div><ListChecks size={15} /><span>REQUIREMENTS</span></div>
            <small>{requirements.length}</small>
          </div>
          <label className="software-side-search">
            <Search size={13} />
            <input value={requirementQuery} onChange={(event) => setRequirementQuery(event.target.value)} placeholder="Filter requirements" />
          </label>
          <div className="software-requirement-list">
            <div className="software-panel-kicker">SYSTEM MODEL LINKS</div>
            {filteredRequirements.map((requirement) => (
              <RequirementCard
                key={requirement.id}
                requirement={requirement}
                active={requirement.id === selectedRequirementId}
                onClick={() => openRequirement(requirement)}
              />
            ))}
            {!filteredRequirements.length ? <p className="software-side-empty">No requirements match this filter.</p> : null}
          </div>
          {selectedRequirement ? (
            <div className="software-requirement-detail">
              <strong>{selectedRequirement.title}</strong>
              {selectedRequirement.verification_method ? <p><b>Verify:</b> {selectedRequirement.verification_method}</p> : null}
              {selectedRequirement.acceptance_criteria ? <p><b>Accept:</b> {selectedRequirement.acceptance_criteria}</p> : null}
            </div>
          ) : null}
        </>
      );
    }

    if (sidebarView === "validation") {
      return (
        <>
          <div className="software-side-panel-title">
            <div><ShieldCheck size={15} /><span>VALIDATION</span></div>
            <small className={tone}>{validationLabel(validation)}</small>
          </div>
          <div className={`software-validation-overview ${tone}`}>
            <CircleDot size={14} />
            <div><strong>{validationLabel(validation)}</strong><p>{validation.summary}</p></div>
          </div>
          <div className="software-validation-issues">
            {(validation.issues || []).map((issue, index) => (
              <button key={`${issue.path || "issue"}-${index}`} type="button" onClick={() => issue.path && normalized.files[issue.path] != null && openFile(issue.path)}>
                <strong>{issue.path || "Project"}</strong>
                <span>{issue.message}</span>
              </button>
            ))}
            {!(validation.issues || []).length ? <p className="software-side-empty">No validation issues are currently reported.</p> : null}
          </div>
          {validation.command ? <code className="software-validation-command">{validation.command}</code> : null}
        </>
      );
    }

    return (
      <>
        <div className="software-side-panel-title">
          <div><Files size={15} /><span>EXPLORER</span></div>
          <small>{Object.keys(normalized.files).length}</small>
        </div>
        <label className="software-side-search">
          <Search size={13} />
          <input value={fileQuery} onChange={(event) => setFileQuery(event.target.value)} placeholder="Filter files" />
        </label>
        <div className="software-project-root"><ChevronDown size={13} /><strong>{hasContent ? normalized.project_name : "FIRMWARE"}</strong></div>
        <div className="software-file-tree">
          <FileTreeNodes
            nodes={filteredFileTree}
            activePath={normalized.active_path}
            openFolders={openFolders}
            onToggleFolder={toggleFolder}
            onOpenFile={openFile}
          />
        </div>
        <div className="software-sidebar-bindings">
          <div className="software-panel-kicker">LINKED CONSTANTS</div>
          {normalized.bindings.slice(0, 5).map((binding) => (
            <button key={binding.variable} type="button" onClick={() => openFile(binding.path)}>
              <span><Link2 size={11} />{binding.variable}</span>
              <strong>{formatValue(binding)}</strong>
            </button>
          ))}
          {normalized.bindings.length > 5 ? <small>+{normalized.bindings.length - 5} more in Requirements</small> : null}
        </div>
      </>
    );
  };

  const generationSession = !hasContent || regenerateRequested || Boolean(generating && generationMessages.length);
  const assistantMessages = generationSession ? generationMessages : normalized.chat_messages;
  const assistantBusy = agentBusy || generating;

  const renderAssistantDrawer = () => (
    <aside className="software-assistant-surface software-assistant-drawer" aria-label="Maverick Software Agent" style={{ width: `${assistantWidth}px` }}>
      <div className="assistant-panel-resize-handle" role="separator" aria-orientation="vertical" aria-label="Resize Software assistant" onPointerDown={startAssistantResize} />
      <header className="software-assistant-header software-assistant-header-unified">
        <div className="software-assistant-title-group">
          <span><Sparkles size={15} /> MAVERICK SOFTWARE AGENT · FIRMWARE</span>
          <h2>{generationSession ? (regenerateRequested ? "Regenerate firmware" : "Generate firmware") : "AI Assistant"}</h2>
          <p>
            {generationSession
              ? "Describe the firmware behavior you need. Maverick uses your prompt as implementation intent, grounds every file in the canonical system model, and runs local preflight before showing the project."
              : "Ask about the active file or request a traceable firmware change. Maverick presents an approval-gated diff before writing anything."}
          </p>
        </div>
        {hasContent ? (
          <button
            type="button"
            className="assistant-close software-assistant-close"
            onClick={() => {
              if (assistantBusy) return;
              setWorkspaceMode("editor");
              if (regenerateRequested) setRegenerateRequested(false);
            }}
            disabled={assistantBusy}
            aria-label="Close AI Assistant"
            title="Close AI Assistant"
          ><ChevronRight size={18} /></button>
        ) : null}
      </header>

      <div ref={agentMessagesRef} className="software-assistant-messages">
        <div className="software-assistant-thread">
          {assistantMessages.map((message) => (
            <article key={message.id} className={`software-assistant-message ${message.role} ${message.error ? "error" : ""}`}>
              <div className="software-assistant-avatar">{message.role === "user" ? "You" : <MaverickMark />}</div>
              <div><span>{message.role === "user" ? "YOU" : "MAVERICK"}</span><p>{message.content}</p></div>
            </article>
          ))}

          {!assistantMessages.length && !assistantBusy ? (
            <div className="software-assistant-empty-thread">
              <Bot size={20} />
              <strong>{generationSession ? "Describe the firmware you want" : "Work beside the editor"}</strong>
              <p>
                {generationSession
                  ? "Specify startup behavior, control loops, safety states, communications, diagnostics, and the implementation style you prefer. Unknown pins or ratings stay explicit instead of being invented."
                  : "Ask about the active file, synchronize a canonical binding, or request a review-gated firmware patch."}
              </p>
              {generationSession ? (
                <div className="software-generation-suggestions">
                  {[
                    "Generate a fail-closed bring-up baseline with explicit hardware TODOs.",
                    "Generate the complete controller firmware from the current system design, including safety states and diagnostics.",
                    "Generate a minimal testable firmware project that validates every represented interface before enabling actuators.",
                  ].map((suggestion) => (
                    <button key={suggestion} type="button" onClick={() => { setAgentInput(suggestion); requestAnimationFrame(() => agentInputRef.current?.focus()); }}>
                      {suggestion}
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}

          {generationProgress.length ? (
            <section className="software-generation-progress" aria-label="Firmware generation progress">
              <header><LoaderCircle className={assistantBusy ? "spin" : ""} size={14} /><span>GENERATION</span></header>
              {generationProgress.map((event) => (
                <div key={event.id} className={event.status === "done" ? "done" : "active"}>
                  <span>{event.status === "done" ? <Check size={12} /> : <LoaderCircle className="spin" size={12} />}</span>
                  <p>{event.message}</p>
                </div>
              ))}
            </section>
          ) : null}

          {assistantBusy && !generationProgress.length ? (
            <article className="software-assistant-message assistant thinking">
              <div className="software-assistant-avatar"><MaverickMark /></div>
              <div><span>MAVERICK</span><p><LoaderCircle className="spin" size={14} /> {generationSession ? "Planning and generating the canonical firmware artifact…" : "Reading files, requirements, bindings, and traceability…"}</p></div>
            </article>
          ) : null}

          {!generationSession && pendingPatch ? (
            <section className="software-patch-review software-assistant-patch">
              <div className="software-patch-header">
                <div><GitCompareArrows size={16} /><span>PROPOSED PATCH</span><strong>{pendingPatch.summary}</strong></div>
                <div>
                  <button type="button" className="secondary" onClick={rejectPatch}><X size={14} /> Reject</button>
                  <button type="button" onClick={approvePatch}><Check size={14} /> Approve patch</button>
                </div>
              </div>
              <div className="software-diff-list">
                {(pendingPatch.edits || []).map((edit) => (
                  <article key={`${edit.path}-${edit.variable}`}>
                    <header><code>{edit.path}</code><strong>{edit.variable}</strong></header>
                    <pre className="removed">- {edit.before}</pre>
                    <pre className="added">+ {edit.after}</pre>
                    <p><strong>Why:</strong> {edit.reason}</p>
                    <p><strong>Architecture source:</strong> {edit.requirement}</p>
                    {edit.source_ids?.length ? <p><strong>Source IDs:</strong> {edit.source_ids.join(", ")}</p> : null}
                  </article>
                ))}
              </div>
            </section>
          ) : null}
        </div>
      </div>

      <div className="software-assistant-composer-wrap">
        <div className="software-assistant-composer">
          <div className="software-assistant-composer-context">
            {generationSession ? (
              <>
                <span><Sparkles size={12} /> Generate from prompt</span>
                <span><ListChecks size={12} /> Canonical system model</span>
                <em>Preflight checked</em>
              </>
            ) : (
              <>
                <span><Code2 size={12} /> {normalized.active_path || "project"}</span>
                <span><ListChecks size={12} /> Canonical requirements</span>
                <em>Review-gated</em>
              </>
            )}
          </div>
          <textarea
            ref={agentInputRef}
            value={agentInput}
            onChange={(event) => setAgentInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                submitAssistantPrompt();
              }
            }}
            placeholder={generationSession
              ? "Describe the firmware to generate from this system design…"
              : "Ask about this file or request a firmware change…"}
          />
          <button type="button" onClick={submitAssistantPrompt} disabled={!agentInput.trim() || assistantBusy} aria-label={generationSession ? "Generate firmware" : "Propose software patch"}><Send size={17} /></button>
        </div>
        <p>{generationSession ? "Your prompt guides implementation; canonical hardware and safety constraints remain authoritative." : "Changes are never written silently. Review exact diffs and canonical sources before application."}</p>
      </div>
    </aside>
  );

  const renderGenerationWorkbench = () => {
    const latest = generationProgress[generationProgress.length - 1];
    return (
      <main className="software-editor-workbench software-generation-workbench">
        <div className="software-open-tabs">
          <div className="software-open-tab active software-generation-tab">
            <div className="software-open-tab-main"><FileCode2 size={13} /><span>{generating ? "Generating firmware…" : "Firmware generation"}</span></div>
          </div>
        </div>
        <div className="software-generation-editor-canvas">
          <div className="software-generation-code-grid" aria-hidden="true" />
          <section className="software-generation-editor-card">
            {generating ? <LoaderCircle className="spin" size={25} /> : <Sparkles size={25} />}
            <span>CANONICAL FIRMWARE AGENT</span>
            <h2>{generating ? "Generating from your prompt" : "Start with a firmware prompt"}</h2>
            <p>
              {generating
                ? latest?.message || "Maverick is grounding the target, files, interfaces, safety behavior, and verification obligations in the committed system model."
                : "Use the assistant on the right to describe startup behavior, control logic, communications, safety states, diagnostics, or the project structure you need."}
            </p>
            {generationError ? <div className="software-generation-error">{generationError}</div> : null}
            {!generating ? (
              <button type="button" onClick={() => { setWorkspaceMode("assistant"); requestAnimationFrame(() => agentInputRef.current?.focus()); }}>
                <Sparkles size={15} /> Focus AI Assistant
              </button>
            ) : null}
          </section>
        </div>
        <footer className="software-status-bar">
          <div><span className={`software-status-dot ${generating ? "running" : "idle"}`} />{generating ? "Generating" : "Waiting for prompt"}</div>
          <div><span>Canonical model grounded</span><span>Local preflight after generation</span></div>
        </footer>
      </main>
    );
  };

  const renderEditorWorkbench = () => (
    <main className="software-editor-workbench">
      <div className="software-open-tabs">
        {openPaths.filter((path) => normalized.files[path] != null).map((path) => (
          <div key={path} className={`software-open-tab ${path === normalized.active_path ? "active" : ""}`}>
            <button type="button" className="software-open-tab-main" onClick={() => openFile(path)}>
              <FileCode2 size={13} /><span>{path.split("/").pop()}</span>
              {normalized.canonical_status === "modified" && path === normalized.active_path ? <i /> : null}
            </button>
            <button type="button" className="software-open-tab-close" aria-label={`Close ${path}`} onClick={() => closeFileTab(path)}><X size={12} /></button>
          </div>
        ))}
      </div>
      <div className="software-editor-breadcrumbs">
        {normalized.active_path.split("/").map((part, index, parts) => (
          <span key={`${part}-${index}`}>{index ? <ChevronRight size={11} /> : null}{part}{index === parts.length - 1 && normalized.bindings.some((binding) => binding.path === normalized.active_path) ? <em><Link2 size={11} /> linked</em> : null}</span>
        ))}
      </div>

      <div className="software-code-editor">
        <pre ref={lineNumberRef} className="software-line-numbers" aria-hidden="true">{lines.map((_, index) => `${index + 1}\n`)}</pre>
        <div className="software-code-stage">
          <pre ref={highlightRef} className="software-highlight-layer" aria-hidden="true"><code>{highlightedSegments.map((segment, index) => segment.className ? <span key={`${segment.className}-${index}`} className={`software-token ${segment.className}`}>{segment.text}</span> : segment.text)}</code></pre>
          <textarea
            ref={editorRef}
            aria-label={`Edit ${normalized.active_path}`}
            spellCheck="false"
            value={activeContent}
            onChange={(event) => {
              commit(updateSoftwareFile(normalized, normalized.active_path, event.target.value));
              requestAnimationFrame(() => updateCursorPosition(event.target));
            }}
            onKeyDown={handleEditorKeyDown}
            onScroll={(event) => syncEditorScroll(event.currentTarget)}
            onClick={(event) => updateCursorPosition(event.currentTarget)}
            onSelect={(event) => updateCursorPosition(event.currentTarget)}
          />
        </div>
      </div>

      {pendingPatch ? (
        <button type="button" className="software-pending-patch-banner" onClick={() => setWorkspaceMode("assistant")}>
          <GitCompareArrows size={14} />
          <span><strong>{pendingPatch.summary}</strong> Review and approve the proposed changes in AI Assistant.</span>
          <ChevronRight size={14} />
        </button>
      ) : null}

      <footer className="software-status-bar">
        <div><span className={`software-status-dot ${tone}`} />{validationLabel(validation)}</div>
        <div>
          <span>Ln {cursor.line}, Col {cursor.column}</span>
          <span>Spaces: 2</span>
          <span>UTF-8</span>
          <span>{language}</span>
          <span>{normalized.bindings.filter((binding) => binding.path === normalized.active_path).length} linked constants</span>
        </div>
      </footer>
    </main>
  );

  const assistantVisible = !hasContent || workspaceMode === "assistant";

  return (
    <section className={`software-workspace ${assistantVisible ? "software-assistant-open" : ""}`}>
      {workspaceHeader(hasContent)}

      <div className={`software-ide-shell ${sidebarCollapsed ? "sidebar-collapsed" : ""} ${assistantVisible ? "assistant-drawer-open" : ""}`}>
        <nav className="software-activity-rail" aria-label="Software workspace panels">
          <div>
            <button type="button" className={sidebarView === "explorer" && !sidebarCollapsed ? "active" : ""} onClick={() => { setSidebarView("explorer"); setSidebarCollapsed(false); }} title="Explorer"><Files size={19} /></button>
            <button type="button" className={sidebarView === "requirements" && !sidebarCollapsed ? "active" : ""} onClick={() => { setSidebarView("requirements"); setSidebarCollapsed(false); }} title="Requirements"><ListChecks size={19} /><span>{requirements.length}</span></button>
            <button type="button" className={sidebarView === "validation" && !sidebarCollapsed ? "active" : ""} onClick={() => { setSidebarView("validation"); setSidebarCollapsed(false); }} title="Validation"><ShieldCheck size={19} /><i className={tone} /></button>
            <button type="button" className={assistantVisible ? "active" : ""} onClick={() => { if (hasContent) setWorkspaceMode((current) => current === "assistant" ? "editor" : "assistant"); else setWorkspaceMode("assistant"); requestAnimationFrame(() => agentInputRef.current?.focus()); }} title="AI Assistant"><Bot size={19} /></button>
          </div>
          <button type="button" onClick={() => setSidebarCollapsed((current) => !current)} title={sidebarCollapsed ? "Open side panel" : "Close side panel"}>
            {sidebarCollapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
          </button>
        </nav>

        <aside className="software-side-panel" aria-hidden={sidebarCollapsed} style={{ width: `${sidebarWidth}px` }}>
          {renderSidebar()}
        </aside>
        <div className="sidebar-horizontal-resizer" role="separator" aria-orientation="vertical" aria-label="Resize Firmware menu" onPointerDown={startSidebarResize}><GripVertical size={14} /></div>

        {hasContent ? renderEditorWorkbench() : renderGenerationWorkbench()}
        {assistantVisible ? renderAssistantDrawer() : null}
      </div>
    </section>
  );
}