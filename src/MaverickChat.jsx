import { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronRight,
  CircuitBoard,
  Check,
  LoaderCircle,
  Menu,
  MessageSquare,
  Network,
  PenLine,
  Plus,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import MaverickMark from "./MaverickMark";
import AgentComposer from "./AgentComposer";
import ProjectWorkflowWorkspace from "./ProjectWorkflowWorkspace.jsx";
import { buildProjectChangeRequest, shouldTreatAsProjectChange, summarizeProjectWorkspace } from "./projectWorkspace.js";
import { normalizeSystemPatchPreview } from "./systemPatch.js";
import { projectWorkflowIssueCount } from "./projectWorkflow.js";
import { API_BASE_URL, apiFetch, apiUrl } from "./apiConfig";
import { normalizeChangeWorkflowMemory } from "./workspacePersistence.js";
import {
  attachDesignIntentReference,
  hasCompleteDesignIntentReference,
  normalizeDesignIntentRevision,
  postDesignIntentExtractionWithLegacyReview,
} from "./designIntent.js";
import {
  ConfirmDialog,
  ItemActionsMenu,
  TextInputDialog,
  WorkspaceAccount,
  WorkspaceSectionBadge,
} from "./WorkspaceChrome";

const IDEA_STREAM_URL = apiUrl("api/idea/chat/stream");
const REQUIREMENT_EXTRACTION_URL = apiUrl("api/idea/requirements/extract");
const SYSTEM_CHANGE_PREVIEW_URL = apiUrl("api/system/change/preview");
const SYSTEM_PATCH_APPLY_URL = apiUrl("api/system/patch/apply");
const STORAGE_KEY = "maverick.idea.conversations.v1";
const CHAT_SIDEBAR_WIDTH_KEY = "maverick.idea.sidebarWidth.v1";

const STARTER_PROMPTS = [
  "Design a 5-inch analog FPV drone under 800 g",
  "Design a 24 V indoor delivery rover for a 20 lb payload",
  "Build an ESP32 camera device with power, firmware, and verification",
];

const WAITING_STATUSES = [
  "Understanding the project goal",
  "Considering useful features and constraints",
  "Comparing practical hardware directions",
  "Preparing questions and recommendations",
];

function makeId(prefix) {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function createConversation() {
  const now = Date.now();
  return {
    id: makeId("idea"),
    title: "New hardware idea",
    createdAt: now,
    updatedAt: now,
    linkedWorkspaceId: null,
    linkedWorkspaceIds: [],
    messages: [],
  };
}

function conversationWorkspaceIds(conversation) {
  const ids = [
    ...(Array.isArray(conversation?.linkedWorkspaceIds) ? conversation.linkedWorkspaceIds : []),
    conversation?.linkedWorkspaceId,
  ].filter(Boolean);
  return [...new Set(ids)];
}

function normalizeConversation(conversation) {
  if (!conversation || typeof conversation.id !== "string" || !Array.isArray(conversation.messages)) {
    return null;
  }
  const linkedWorkspaceIds = conversationWorkspaceIds(conversation);
  return {
    ...conversation,
    linkedWorkspaceIds,
    linkedWorkspaceId: linkedWorkspaceIds[0] || null,
    ...(conversation.designIntentRevision
      ? { designIntentRevision: normalizeDesignIntentRevision(conversation.designIntentRevision) }
      : {}),
  };
}

function aggregateConversationSections(conversation, workspaceSummaries) {
  const linked = conversationWorkspaceIds(conversation)
    .map((workspaceId) => workspaceSummaries?.[workspaceId])
    .filter(Boolean);
  if (!linked.length) return null;
  return {
    chat: true,
    architecture: linked.some((workspace) => workspace.sections?.architecture),
    connections: linked.some((workspace) => workspace.sections?.connections),
  };
}

function compactConversationsForStorage(conversations) {
  return (Array.isArray(conversations) ? conversations : [])
    .filter((conversation) => (conversation.messages || []).length > 0)
    .slice(-30)
    .map((conversation) => ({
      ...conversation,
      messages: (conversation.messages || []).slice(-50).map((message) => ({
        ...message,
        content: String(message.content || "").slice(0, 16000),
        attachments: (message.attachments || []).map((item) => ({
          attachment_id: item.attachment_id,
          evidence_id: item.evidence_id,
          filename: item.filename,
          mime_type: item.mime_type,
          size_bytes: item.size_bytes,
          page_count: item.page_count,
          sha256: item.sha256,
          uploaded_at: item.uploaded_at,
          summary: String(item.summary || "").slice(0, 1000),
        })),
      })),
    }));
}

function saveStoredConversations(conversations, storage = typeof window !== "undefined" ? window.localStorage : null) {
  if (!storage) return false;
  try {
    storage.setItem(STORAGE_KEY, JSON.stringify(compactConversationsForStorage(conversations)));
    return true;
  } catch (error) {
    console.warn("Maverick could not persist the latest chat snapshot.", error);
    return false;
  }
}

function loadStoredConversations() {
  if (typeof window === "undefined") return [createConversation()];
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "[]");
    const valid = Array.isArray(parsed)
      ? parsed.map(normalizeConversation).filter(Boolean)
      : [];
    return valid.length ? valid : [createConversation()];
  } catch {
    return [createConversation()];
  }
}

function titleFromPrompt(prompt) {
  const cleaned = String(prompt || "").replace(/\s+/g, " ").trim();
  if (!cleaned) return "New hardware idea";
  return cleaned.length > 44 ? `${cleaned.slice(0, 44).trim()}…` : cleaned;
}

function formatElapsed(totalSeconds) {
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function formatAssistantError(error) {
  const message = error?.message || "";
  if (message === "Failed to fetch" || error instanceof TypeError) {
    return `Cannot reach the backend at ${API_BASE_URL}. Start the backend and confirm the configured model is available.`;
  }
  return message || "Maverick could not complete the response.";
}

function useElapsedTimer(active, startedAt) {
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    if (!active || !startedAt) {
      if (!active) setElapsed(0);
      return undefined;
    }

    const update = () => setElapsed(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    update();
    const interval = window.setInterval(update, 1000);
    return () => window.clearInterval(interval);
  }, [active, startedAt]);

  return elapsed;
}

function normalizeProgressEvent(event) {
  if (!event) return null;
  return {
    id: event.id || `${event.message || "progress"}-${Date.now()}`,
    message: event.message || "Working on the idea",
    elapsed: Number.isFinite(event.elapsed) ? event.elapsed : 0,
  };
}

function mergeProgressEvent(current, event) {
  const normalized = normalizeProgressEvent(event);
  if (!normalized || current.some((item) => item.id === normalized.id)) return current;
  return [...current, normalized];
}

function messageContentForModel(message) {
  const content = String(message?.content || "").trim();
  const selectedText = String(message?.selectionContext?.text || "").trim();
  if (!selectedText) return content;

  const instruction =
    message.selectionContext?.mode === "write"
      ? "The user selected the following text as source material for a writing request."
      : "The user is asking about the following selected text from the conversation.";

  return [
    instruction,
    "<selected_text>",
    selectedText,
    "</selected_text>",
    content,
  ]
    .filter(Boolean)
    .join("\n\n");
}

function buildArchitecturePrompt(conversation, throughIndex) {
  const messages = (conversation?.messages || []).slice(0, throughIndex + 1);
  const userRequirements = messages
    .filter((message) => message.role === "user")
    .slice(-8)
    .map((message) => String(message.content || "").replace(/\s+/g, " ").trim())
    .filter(Boolean)
    .map((content) => content.slice(0, 1400));

  const selectedAssistant = [...messages]
    .reverse()
    .find((message) => message.role === "assistant" && String(message.content || "").trim());
  const ideaContext = String(selectedAssistant?.content || "")
    .trim()
    .slice(0, 8000);
  const uploadedDocuments = messages
    .flatMap((message) => Array.isArray(message.attachments) ? message.attachments : [])
    .filter((item, index, list) => item?.attachment_id && list.findIndex((candidate) => candidate?.attachment_id === item.attachment_id) === index)
    .map((item) => `- ${item.filename || "Uploaded PDF"}: ${String(item.summary || "User-supplied evidence").slice(0, 1200)}`);

  return [
    "Create a new concrete, complete typed Maverick hardware architecture from this idea-phase handoff.",
    "The user-authored requirements block is authoritative. The idea context is advisory: use it to resolve references and preserve decisions, but do not turn excluded, optional, future, or merely discussed features into requirements.",
    "Generate the normal Maverick architecture, exact-part BoM, connections, workflow, safety notes, and validation output. Resolve reasonable unspecified details with explicit assumptions instead of continuing the brainstorm.",
    "",
    "BEGIN_MAVERICK_USER_REQUIREMENTS",
    ...(userRequirements.length
      ? userRequirements.map((requirement) => `- ${requirement}`)
      : ["- Build the hardware concept described in the selected idea response."]),
    "END_MAVERICK_USER_REQUIREMENTS",
    "",
    "BEGIN_MAVERICK_IDEA_CONTEXT",
    ideaContext || "No additional assistant context was selected.",
    "END_MAVERICK_IDEA_CONTEXT",
    "",
    "BEGIN_MAVERICK_UPLOADED_DOCUMENTS",
    ...(uploadedDocuments.length ? uploadedDocuments : ["- No uploaded documents."]),
    "END_MAVERICK_UPLOADED_DOCUMENTS",
  ].join("\n");
}

function ThinkingState({ elapsed, events }) {
  const latest = events[events.length - 1]?.message;
  const fallback = WAITING_STATUSES[Math.min(WAITING_STATUSES.length - 1, Math.floor(elapsed / 4))];

  return (
    <div className="idea-thinking" aria-live="polite">
      <div className="idea-thinking-heading">
        <span className="idea-thinking-shimmer">Thinking</span>
        <span>{formatElapsed(elapsed)}</span>
      </div>
      <p>{latest || fallback}</p>
    </div>
  );
}

function ConversationSidebar({
  open,
  conversations,
  activeConversationId,
  search,
  onSearchChange,
  onSelect,
  onDelete,
  onRename,
  onDelink,
  onNew,
  onClose,
  deleteDisabled,
  workspaceSummaries,
  width,
  onResizeStart,
}) {
  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    return [...conversations]
      .filter((conversation) => (conversation.messages || []).length > 0)
      .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
      .filter((conversation) => {
        if (!query) return true;
        const haystack = [
          conversation.title,
          ...(conversation.messages || []).map((message) => message.content),
        ]
          .join(" ")
          .toLowerCase();
        return haystack.includes(query);
      });
  }, [conversations, search]);

  return (
    <aside
      className={`idea-history-sidebar ${open ? "is-open" : ""}`}
      aria-hidden={!open}
      style={open ? { width, minWidth: width, flexBasis: width } : undefined}
    >
      <div className="idea-history-sidebar-main">
        <div className="idea-history-header">
          <div className="idea-history-brand">
            <span><MaverickMark className="idea-brand-mark" /></span>
            <strong>Maverick</strong>
          </div>
          <button type="button" onClick={onClose} aria-label="Close chat history">
            <X size={17} />
          </button>
        </div>

        <button type="button" className="idea-new-chat-button" onClick={onNew}>
          <Plus size={17} />
          New chat
        </button>

        <label className="idea-chat-search">
          <Search size={15} />
          <input
            value={search}
            onChange={(event) => onSearchChange(event.target.value)}
            placeholder="Search chats"
          />
        </label>

        <div className="idea-history-label">Chats</div>
        <div className="idea-history-list">
          {filtered.map((conversation) => {
            const linkedWorkspaceIds = conversationWorkspaceIds(conversation);
            const linkedSections = aggregateConversationSections(conversation, workspaceSummaries);
            return (
              <div
                key={conversation.id}
                className={`idea-history-item ${
                  conversation.id === activeConversationId ? "active" : ""
                } ${linkedSections ? "is-linked" : ""}`}
              >
                <button
                  type="button"
                  className="idea-history-select"
                  onClick={() => onSelect(conversation)}
                >
                  <MessageSquare size={15} />
                  <span className="idea-history-item-copy">
                    <span>{conversation.title || "New hardware idea"}</span>
                    {linkedSections ? <WorkspaceSectionBadge sections={linkedSections} compact /> : null}
                  </span>
                </button>
                <ItemActionsMenu
                  label={conversation.title || "chat"}
                  onRename={() => onRename(conversation.id)}
                  onDelete={() => onDelete(conversation.id)}
                  onDelink={() => onDelink(conversation.id)}
                  canDelink={linkedWorkspaceIds.length > 0}
                  disabled={deleteDisabled}
                />
              </div>
            );
          })}
          {filtered.length === 0 ? <p>No conversations found.</p> : null}
        </div>
      </div>

      <WorkspaceAccount projectCount={Object.keys(workspaceSummaries || {}).length} className="idea-account-box" />
      <div
        className="idea-history-resize-handle"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize chat history"
        onPointerDown={onResizeStart}
      />
    </aside>
  );
}


function ChatMessage({ message }) {
  if (message.role === "user") {
    return (
      <div className="idea-message-row idea-message-user">
        <div className="idea-user-bubble">
          {message.selectionContext?.text ? (
            <div className="idea-message-selection-quote">
              <span>{message.selectionContext.mode === "write" ? "Write" : "Asked about"}</span>
              <p>{message.selectionContext.text}</p>
            </div>
          ) : null}
          <div>{message.content}</div>
          {Array.isArray(message.attachments) && message.attachments.length ? (
            <div className="idea-message-attachments">{message.attachments.map((item) => <span key={item.attachment_id}>{item.filename || "PDF"}</span>)}</div>
          ) : null}
        </div>
      </div>
    );
  }

  return (
    <div className="idea-message-row idea-message-assistant">
      <div className="idea-assistant-avatar"><MaverickMark className="idea-avatar-mark" /></div>
      <div className="idea-assistant-body">
        {Number.isFinite(message.elapsedSeconds) ? (
          <div className="idea-response-time">Thought for {formatElapsed(message.elapsedSeconds)}</div>
        ) : null}
        <div className="idea-assistant-copy">{message.content}</div>
      </div>
    </div>
  );
}

export default function MaverickChat({
  active,
  currentSection = "chat",
  onSectionChange,
  onConversationStateChange,
  onConvertToArchitecture,
  workspaceSummaries = {},
  requestedConversationId = null,
  onOpenWorkspace,
  onConversationSelected,
  onConversationDeleted,
  onConversationDelinked,
  onConversationRenamed,
  onConversationLibraryChange,
  workspaceLinkEvent = null,
  projectContext = null,
  onApplySystemPatch,
  onOpenProjectSection,
  onProjectWorkflowStateChange,
  initialProjectWorkflowState = null,
  onRequirementsExtracted,
  workflowActionRequest = null,
}) {
  const initialRef = useRef(null);
  if (!initialRef.current) {
    const conversations = loadStoredConversations();
    initialRef.current = { conversations, activeId: conversations[0].id };
  }
  const initialWorkflowRef = useRef(null);
  if (!initialWorkflowRef.current) {
    initialWorkflowRef.current = normalizeChangeWorkflowMemory(initialProjectWorkflowState || {});
  }

  const [conversations, setConversations] = useState(initialRef.current.conversations);
  const [activeConversationId, setActiveConversationId] = useState(initialRef.current.activeId);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [promptStartedAt, setPromptStartedAt] = useState(null);
  const [progressEvents, setProgressEvents] = useState([]);
  const [error, setError] = useState("");
  const [selectionMenu, setSelectionMenu] = useState(null);
  const [composerContext, setComposerContext] = useState(null);
  const [pendingAttachments, setPendingAttachments] = useState([]);
  const [pendingDeleteConversationId, setPendingDeleteConversationId] = useState(null);
  const [pendingDelinkConversationId, setPendingDelinkConversationId] = useState(null);
  const [pendingRenameConversationId, setPendingRenameConversationId] = useState(null);
  const [projectChangeMode, setProjectChangeMode] = useState(initialWorkflowRef.current.projectChangeMode);
  const [projectWorkflowView, setProjectWorkflowView] = useState(initialWorkflowRef.current.projectWorkflowView);
  const [systemPatchPreview, setSystemPatchPreview] = useState(initialWorkflowRef.current.systemPatchPreview);
  const [systemPatchBusy, setSystemPatchBusy] = useState(false);
  const [systemPatchError, setSystemPatchError] = useState(initialWorkflowRef.current.systemPatchError);
  const [lastSystemPatchResult, setLastSystemPatchResult] = useState(initialWorkflowRef.current.lastSystemPatchResult);
  const [systemPatchSourceConversationId, setSystemPatchSourceConversationId] = useState(null);
  const [sidebarWidth, setSidebarWidth] = useState(() => {
    if (typeof window === "undefined") return 284;
    try {
      const stored = Number(window.localStorage.getItem(CHAT_SIDEBAR_WIDTH_KEY));
      return Number.isFinite(stored) ? Math.min(520, Math.max(238, stored)) : 284;
    } catch {
      return 284;
    }
  });
  const scrollRef = useRef(null);
  const textareaRef = useRef(null);
  const wasActiveRef = useRef(active);
  const requestControllerRef = useRef(null);
  const workflowWorkspaceRef = useRef(null);
  const handledWorkflowActionRef = useRef(null);
  const workflowMemoryWorkspaceRef = useRef(projectContext?.workspaceId || "");
  const elapsed = useElapsedTimer(loading, promptStartedAt);

  const activeConversation =
    conversations.find((conversation) => conversation.id === activeConversationId) || conversations[0];
  const messages = activeConversation?.messages || [];
  const activeWorkspaceIds = conversationWorkspaceIds(activeConversation);
  const projectLinked = Boolean(
    projectContext?.workspaceId
      && activeWorkspaceIds.includes(projectContext.workspaceId)
      && projectContext?.architecture,
  );
  const effectiveProjectContext = projectLinked ? projectContext : null;
  const projectSummary = useMemo(
    () => summarizeProjectWorkspace(effectiveProjectContext || {}),
    [effectiveProjectContext],
  );
  const projectIssueCount = useMemo(
    () => projectWorkflowIssueCount(effectiveProjectContext || {}),
    [effectiveProjectContext],
  );
  const projectWorkflowActive = projectWorkflowView !== "conversation";
  const conversationStarted = messages.length > 0 || loading || projectLinked;
  const canConvertCurrentChat = Boolean(
    !projectLinked
      && !loading
      && messages.some((message) =>
        message?.role === "user"
        && (String(message?.content || "").trim() || message?.attachments?.length),
      ),
  );

  useEffect(() => {
    onConversationStateChange?.(conversationStarted);
  }, [conversationStarted, onConversationStateChange]);

  useEffect(() => {
    if (!projectLinked) {
      workflowWorkspaceRef.current = null;
      return;
    }
    workflowWorkspaceRef.current = projectContext?.workspaceId
      || activeConversation?.linkedWorkspaceId
      || "linked-project";
  }, [projectLinked, projectContext?.workspaceId, activeConversation?.linkedWorkspaceId]);

  useEffect(() => {
    saveStoredConversations(conversations);
  }, [conversations]);

  useEffect(() => {
    onConversationLibraryChange?.(
      conversations
        .filter((conversation) => (conversation.messages || []).length > 0)
        .map((conversation) => ({
          id: conversation.id,
          title: conversation.title || "Untitled conversation",
          updatedAt: conversation.updatedAt || conversation.createdAt || 0,
          messageCount: (conversation.messages || []).length,
          preview: String((conversation.messages || []).at(-1)?.content || "").slice(0, 240),
          linkedWorkspaceId: conversation.linkedWorkspaceId || null,
          linkedWorkspaceIds: conversationWorkspaceIds(conversation),
          // Requirements are extracted in parallel with the assistant response.
          // Keep them in the App-level library projection so a reload or a switch
          // back to an unconverted chat does not make the Requirements workspace
          // appear empty even though the conversation snapshot still owns them.
          derivedRequirements: Array.isArray(conversation.derivedRequirements)
            ? conversation.derivedRequirements
            : [],
        })),
    );
  }, [conversations, onConversationLibraryChange]);

  useEffect(() => {
    if (active && !wasActiveRef.current) setSidebarOpen(true);
    if (!active) {
      setSelectionMenu(null);
      setComposerContext(null);
    }
    wasActiveRef.current = active;
  }, [active]);


  useEffect(() => {
    if (!requestedConversationId) return;
    if (conversations.some((conversation) => conversation.id === requestedConversationId)) {
      setActiveConversationId(requestedConversationId);
    }
  }, [requestedConversationId, conversations]);

  useEffect(() => {
    if (systemPatchSourceConversationId && systemPatchSourceConversationId !== activeConversationId) {
      setSystemPatchPreview(null);
      setSystemPatchError("");
      setLastSystemPatchResult(null);
      setSystemPatchSourceConversationId(null);
    }
  }, [activeConversationId, systemPatchSourceConversationId]);

  // Workspace links are removed only by explicit delete/delink events. This avoids
  // stripping a newly created link during the render where App is still adding
  // the new workspace summary.

  useEffect(() => {
    if (!workspaceLinkEvent?.id) return;

    if (workspaceLinkEvent.type === "unlink-workspace") {
      setConversations((current) =>
        current.map((conversation) => {
          const linkedWorkspaceIds = conversationWorkspaceIds(conversation).filter(
            (workspaceId) => workspaceId !== workspaceLinkEvent.workspaceId,
          );
          return {
            ...conversation,
            linkedWorkspaceIds,
            linkedWorkspaceId: linkedWorkspaceIds[0] || null,
          };
        }),
      );
      return;
    }

    if (workspaceLinkEvent.type === "delete-conversation" || workspaceLinkEvent.type === "delete-project") {
      const conversationId = workspaceLinkEvent.conversationId || null;
      const deletedWorkspaceIds = new Set(workspaceLinkEvent.workspaceIds || []);
      setConversations((current) => {
        let remaining = current
          .filter((conversation) => !conversationId || conversation.id !== conversationId)
          .map((conversation) => {
            if (!deletedWorkspaceIds.size) return conversation;
            const linkedWorkspaceIds = conversationWorkspaceIds(conversation).filter((workspaceId) => !deletedWorkspaceIds.has(workspaceId));
            return {
              ...conversation,
              linkedWorkspaceIds,
              linkedWorkspaceId: linkedWorkspaceIds[0] || null,
            };
          });
        if (!remaining.length) remaining = [createConversation()];
        if (conversationId && conversationId === activeConversationId) {
          const next = remaining[0];
          setActiveConversationId(next.id);
          setProjectWorkflowView("conversation");
          setSystemPatchPreview(null);
          setLastSystemPatchResult(null);
          setSystemPatchSourceConversationId(null);
        }
        return remaining;
      });
      return;
    }

    if (workspaceLinkEvent.type === "rename-conversation") {
      setConversations((current) =>
        current.map((conversation) =>
          conversation.id === workspaceLinkEvent.conversationId
            ? {
                ...conversation,
                title: workspaceLinkEvent.title,
                updatedAt: Date.now(),
              }
            : conversation,
        ),
      );
    }
  }, [workspaceLinkEvent]);

  useEffect(() => {
    const dismissSelectionMenu = (event) => {
      if (event.target.closest?.(".idea-selection-menu")) return;
      setSelectionMenu(null);
    };
    document.addEventListener("pointerdown", dismissSelectionMenu);
    return () => document.removeEventListener("pointerdown", dismissSelectionMenu);
  }, []);

  useEffect(() => {
    if (!active) return;
    const container = scrollRef.current;
    if (!container) return;
    requestAnimationFrame(() => {
      container.scrollTop = container.scrollHeight;
    });
  }, [active, activeConversationId, messages.length, progressEvents.length, loading]);

  const updateConversation = (conversationId, updater) => {
    setConversations((current) => {
      const next = current.map((conversation) =>
        conversation.id === conversationId ? updater(conversation) : conversation,
      );
      // Persist in the same state transaction so a refresh immediately after a
      // streamed response cannot keep the user prompt while dropping the reply.
      saveStoredConversations(next);
      return next;
    });
  };

  const resetComposerState = () => {
    setInput("");
    setSearch("");
    setError("");
    setProgressEvents([]);
    setSelectionMenu(null);
    setComposerContext(null);
  };

  const selectConversation = (conversation) => {
    if (!conversation) return;
    const linkedWorkspaceIds = conversationWorkspaceIds(conversation);
    const workspaceId = linkedWorkspaceIds[0] || null;
    setActiveConversationId(conversation.id);
    setProjectWorkflowView("conversation");
    resetComposerState();
    onConversationSelected?.({
      conversationId: conversation.id,
      workspaceId,
      workspaceIds: linkedWorkspaceIds,
    });
    if (workspaceId) onOpenWorkspace?.(workspaceId, "chat");
  };

  const startNewChat = () => {
    if (loading) return;
    const conversation = createConversation();
    setConversations((current) => [
      conversation,
      ...current.filter((item) => (item.messages || []).length > 0),
    ]);
    setActiveConversationId(conversation.id);
    setProjectWorkflowView("conversation");
    setSystemPatchPreview(null);
    setLastSystemPatchResult(null);
    setSystemPatchSourceConversationId(null);
    resetComposerState();
    onConversationSelected?.({ conversationId: conversation.id, workspaceId: null });
    requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const deleteConversation = (conversationId) => {
    if (loading) return;
    setPendingDeleteConversationId(conversationId);
  };

  const confirmDeleteConversation = () => {
    const conversationId = pendingDeleteConversationId;
    if (!conversationId) return;
    const deleted = conversations.find((item) => item.id === conversationId);
    let remaining = conversations.filter((item) => item.id !== conversationId);
    if (!remaining.length) remaining = [createConversation()];
    setConversations(remaining);
    setPendingDeleteConversationId(null);
    onConversationDeleted?.({
      conversationId,
      workspaceIds: conversationWorkspaceIds(deleted),
      workspaceId: deleted?.linkedWorkspaceId || null,
    });

    if (conversationId === activeConversationId) {
      const next = remaining[0];
      setActiveConversationId(next.id);
      resetComposerState();
      const nextWorkspaceId = conversationWorkspaceIds(next)[0] || null;
      onConversationSelected?.({
        conversationId: next.id,
        workspaceId: nextWorkspaceId,
      });
      if (nextWorkspaceId) onOpenWorkspace?.(nextWorkspaceId, "chat");
    }
  };

  const delinkConversation = (conversationId) => {
    if (loading) return;
    setPendingDelinkConversationId(conversationId);
  };

  const confirmDelinkConversation = () => {
    const conversationId = pendingDelinkConversationId;
    if (!conversationId) return;
    const conversation = conversations.find((item) => item.id === conversationId);
    const workspaceIds = conversationWorkspaceIds(conversation);
    updateConversation(conversationId, (current) => ({
      ...current,
      linkedWorkspaceIds: [],
      linkedWorkspaceId: null,
      updatedAt: Date.now(),
    }));
    onConversationDelinked?.({ conversationId, workspaceIds });
    setPendingDelinkConversationId(null);
  };

  const renameConversation = (title) => {
    const conversationId = pendingRenameConversationId;
    if (!conversationId) return;
    updateConversation(conversationId, (conversation) => ({
      ...conversation,
      title,
      updatedAt: Date.now(),
    }));
    onConversationRenamed?.({ conversationId, title });
    setPendingRenameConversationId(null);
  };

  const stopThinking = () => {
    requestControllerRef.current?.abort();
  };

  const startSidebarResize = (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const startX = event.clientX;
    const startWidth = sidebarWidth;
    const move = (moveEvent) => {
      const next = Math.min(520, Math.max(238, startWidth + moveEvent.clientX - startX));
      setSidebarWidth(next);
    };
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      document.body.classList.remove("is-resizing-panel");
    };
    document.body.classList.add("is-resizing-panel");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop, { once: true });
  };

  useEffect(() => {
    if (typeof window === "undefined") return;
    try { window.localStorage.setItem(CHAT_SIDEBAR_WIDTH_KEY, String(Math.round(sidebarWidth))); } catch { /* non-critical preference */ }
  }, [sidebarWidth]);

  const captureTextSelection = () => {
    window.requestAnimationFrame(() => {
      const selection = window.getSelection();
      if (!selection || selection.isCollapsed || !selection.rangeCount) {
        setSelectionMenu(null);
        return;
      }

      const selectedText = selection
        .toString()
        .trim()
        .replace(/[ \t]+/g, " ")
        .replace(/\n{3,}/g, "\n\n");
      const range = selection.getRangeAt(0);
      const commonNode =
        range.commonAncestorContainer.nodeType === Node.TEXT_NODE
          ? range.commonAncestorContainer.parentElement
          : range.commonAncestorContainer;
      const selectableMessage = commonNode?.closest?.(
        ".idea-assistant-copy, .idea-user-bubble",
      );

      if (!selectedText || !selectableMessage || !scrollRef.current?.contains(selectableMessage)) {
        setSelectionMenu(null);
        return;
      }

      const rects = range.getClientRects();
      const rect = rects.length ? rects[rects.length - 1] : range.getBoundingClientRect();
      const toolbarWidth = 218;
      const toolbarHeight = 42;
      const left = Math.min(
        window.innerWidth - toolbarWidth / 2 - 10,
        Math.max(toolbarWidth / 2 + 10, rect.left + rect.width / 2),
      );
      const top =
        rect.bottom + toolbarHeight + 12 < window.innerHeight
          ? rect.bottom + 8
          : Math.max(8, rect.top - toolbarHeight - 8);

      setSelectionMenu({
        text: selectedText.slice(0, 6000),
        left,
        top,
      });
    });
  };

  const attachSelectedText = (mode) => {
    if (!selectionMenu?.text) return;
    setComposerContext({ text: selectionMenu.text, mode });
    setSelectionMenu(null);
    window.getSelection()?.removeAllRanges();
    requestAnimationFrame(() => {
      textareaRef.current?.focus();
      textareaRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  };

  const resizeTextarea = () => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = "0px";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 190)}px`;
  };

  useEffect(resizeTextarea, [input]);

  const appendAssistantMessage = (conversationId, content, extra = {}) => {
    updateConversation(conversationId, (conversation) => ({
      ...conversation,
      updatedAt: Date.now(),
      messages: [
        ...conversation.messages,
        {
          id: makeId("message"),
          role: "assistant",
          content,
          ...extra,
        },
      ],
    }));
  };

  const requestSystemChangePreview = async ({ userRequest, attachments, signal }) => {
    if (!projectLinked || !projectContext?.architecture) return null;
    const response = await apiFetch(SYSTEM_CHANGE_PREVIEW_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal,
      body: JSON.stringify({
        workspace_id: projectContext.workspaceId || activeConversation?.linkedWorkspaceId || activeConversation?.id,
        architecture: projectContext.architecture,
        design_revision: Number(projectContext.revision || projectContext.architecture?.architecture_revision || 1),
        user_request: buildProjectChangeRequest(userRequest, attachments),
        reasoning_mode: "hybrid_llm",
        artifacts: projectContext.artifacts || null,
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok && !payload?.handled) {
      throw new Error(payload?.message || payload?.error || `Impact analysis failed: ${response.status}`);
    }
    return payload?.handled ? normalizeSystemPatchPreview({ ...payload, user_request: userRequest }) : null;
  };

  const rejectSystemPatch = () => {
    if (!systemPatchPreview) return;
    appendAssistantMessage(
      systemPatchSourceConversationId || activeConversationId,
      "Rejected the proposed change. The trusted project baseline remains unchanged.",
      { projectEvent: "system_patch_rejected" },
    );
    setSystemPatchPreview(null);
    setSystemPatchError("");
  };

  const editSystemPatchRequest = () => {
    const requestText = systemPatchPreview?.user_request
      || systemPatchPreview?.impact_analysis?.request?.summary
      || systemPatchPreview?.system_patch?.intent_summary
      || "";
    setSystemPatchPreview(null);
    setSystemPatchError("");
    setProjectChangeMode("change");
    setInput(requestText);
    requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const applyPendingSystemPatch = async () => {
    if (!systemPatchPreview || systemPatchBusy || !projectContext?.architecture) return false;
    setSystemPatchBusy(true);
    setSystemPatchError("");
    setError("");
    try {
      const response = await apiFetch(SYSTEM_PATCH_APPLY_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workspace_id: projectContext.workspaceId || activeConversation?.linkedWorkspaceId || activeConversation?.id,
          architecture: projectContext.architecture,
          design_revision: Number(projectContext.revision || projectContext.architecture?.architecture_revision || 1),
          impact_analysis: systemPatchPreview.impact_analysis,
          system_patch: systemPatchPreview.system_patch,
          user_request: systemPatchPreview.user_request
            || systemPatchPreview.impact_analysis?.request?.summary
            || systemPatchPreview.system_patch?.intent_summary
            || "",
          artifacts: projectContext.artifacts || null,
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload?.ok) {
        const fallback = response.status === 413
          ? "The approved change is larger than the current system-update request budget. Restart the backend after applying the latest patch, then try again."
          : `The system patch was not committed (${response.status}).`;
        throw new Error(payload?.error || payload?.message || fallback);
      }
      await onApplySystemPatch?.(payload, systemPatchPreview);
      const message = payload.message
        || `Committed canonical Revision ${payload.design_revision_after}. Review the propagation graph for outputs that were updated, invalidated, accepted unchanged, or left pending.`;
      appendAssistantMessage(
        systemPatchSourceConversationId || activeConversationId,
        message,
        { projectEvent: "system_patch_applied", designRevision: payload.design_revision_after },
      );
      setLastSystemPatchResult({
        ...payload,
        message,
        status: "propagating",
        user_request: systemPatchPreview.user_request
          || systemPatchPreview.impact_analysis?.request?.summary
          || systemPatchPreview.system_patch?.intent_summary
          || "",
        intent_summary: payload.intent_summary || systemPatchPreview.system_patch?.intent_summary || "",
        affected_artifacts: systemPatchPreview.impact_analysis?.affected_artifacts || [],
        impact_analysis: {
          affected_artifacts: systemPatchPreview.impact_analysis?.affected_artifacts || [],
        },
      });
      setSystemPatchPreview(null);
      setSystemPatchError("");
      setProjectWorkflowView("update");
      return true;
    } catch (applyError) {
      const message = applyError?.message || "The proposed change could not be applied.";
      setSystemPatchError(message);
      setError(message);
      return false;
    } finally {
      setSystemPatchBusy(false);
    }
  };

  const startProjectChange = (requirementOrPrompt = null, mode = "change") => {
    setProjectChangeMode(mode);
    const nextPrompt = typeof requirementOrPrompt === "string"
      ? requirementOrPrompt
      : requirementOrPrompt?.text
        ? `Change this requirement: ${requirementOrPrompt.text}`
        : mode === "change"
          ? "Describe the requirement or system change you want Maverick to analyze."
          : "Ask Maverick about the current project.";
    setInput(nextPrompt);
    requestAnimationFrame(() => {
      textareaRef.current?.focus();
      textareaRef.current?.select?.();
    });
  };

  useEffect(() => {
    const memory = normalizeChangeWorkflowMemory(initialProjectWorkflowState || {});
    const workspaceId = projectContext?.workspaceId || "";
    const workspaceChanged = workflowMemoryWorkspaceRef.current !== workspaceId;
    if (workspaceChanged) {
      workflowMemoryWorkspaceRef.current = workspaceId;
      setProjectChangeMode(memory.projectChangeMode);
      setProjectWorkflowView(memory.projectWorkflowView);
      setSystemPatchPreview(memory.systemPatchPreview);
      setSystemPatchBusy(false);
      setSystemPatchError(memory.systemPatchError);
      setLastSystemPatchResult(memory.lastSystemPatchResult);
      return;
    }

    const externalLast = memory.lastSystemPatchResult;
    const externalRevision = Number(externalLast?.design_revision_after || externalLast?.revision || 0);
    const localRevision = Number(lastSystemPatchResult?.design_revision_after || lastSystemPatchResult?.revision || 0);
    if (externalLast?.status === "complete" && externalRevision && externalRevision === localRevision && lastSystemPatchResult?.status !== "complete") {
      setLastSystemPatchResult((current) => ({ ...current, ...externalLast, status: "complete" }));
    }
  }, [initialProjectWorkflowState, projectContext?.workspaceId, lastSystemPatchResult?.design_revision_after, lastSystemPatchResult?.revision, lastSystemPatchResult?.status]);

  useEffect(() => {
    onProjectWorkflowStateChange?.({
      projectChangeMode,
      projectWorkflowView,
      systemPatchPreview,
      systemPatchBusy,
      systemPatchError,
      lastSystemPatchResult,
    });
  }, [projectChangeMode, projectWorkflowView, systemPatchPreview, systemPatchBusy, systemPatchError, lastSystemPatchResult, onProjectWorkflowStateChange]);

  useEffect(() => {
    if (!workflowActionRequest?.id || handledWorkflowActionRef.current === workflowActionRequest.id) return;
    const action = workflowActionRequest.action;
    if (action === "approve") {
      // The Changes page can dispatch approval while Chat is mounted but hidden.
      // Do not consume the command until the preview and current project are ready.
      if (!systemPatchPreview || systemPatchBusy || !projectContext?.architecture) return;
      handledWorkflowActionRef.current = workflowActionRequest.id;
      void applyPendingSystemPatch();
      return;
    }
    handledWorkflowActionRef.current = workflowActionRequest.id;
    if (action === "reject") {
      rejectSystemPatch();
      return;
    }
    if (action === "edit") {
      editSystemPatchRequest();
      setProjectWorkflowView("conversation");
      return;
    }
    if (action === "start_change") {
      setProjectWorkflowView("conversation");
      startProjectChange(workflowActionRequest.prompt, workflowActionRequest.mode || "change");
      return;
    }
    if (action === "new_project") {
      startNewChat();
    }
  }, [
    workflowActionRequest,
    systemPatchPreview,
    systemPatchBusy,
    projectContext?.architecture,
  ]);

  const sendMessage = async (text) => {
    const trimmed = text.trim();
    if (!trimmed || loading || !activeConversation) return;

    // Sending a message always returns to the conversation surface. Workflow
    // pages remain available in the rail and can reopen after impact analysis.
    setProjectWorkflowView("conversation");

    const conversationId = activeConversation.id;
    const userMessage = {
      id: makeId("message"),
      role: "user",
      content: trimmed,
      attachments: pendingAttachments,
      ...(composerContext ? { selectionContext: composerContext } : {}),
    };
    const allRequestMessages = [...activeConversation.messages, userMessage];
    const requestMessages = allRequestMessages.map((message) => ({
      role: message.role,
      content: messageContentForModel(message),
    }));
    const requestAttachments = allRequestMessages
      .flatMap((message) => Array.isArray(message.attachments) ? message.attachments : [])
      .filter((item, index, list) => item?.attachment_id && list.findIndex((candidate) => candidate?.attachment_id === item.attachment_id) === index);
    const startedAt = Date.now();
    const requestId = makeId("idea_request");

    updateConversation(conversationId, (conversation) => ({
      ...conversation,
      title:
        conversation.messages.length === 0 || conversation.title === "New hardware idea"
          ? titleFromPrompt(trimmed)
          : conversation.title,
      updatedAt: startedAt,
      messages: [...conversation.messages, userMessage],
    }));
    setInput("");
    setComposerContext(null);
    setPendingAttachments([]);
    setSelectionMenu(null);
    setLoading(true);
    setPromptStartedAt(startedAt);
    setProgressEvents([]);
    setError("");
    const controller = new AbortController();
    requestControllerRef.current = controller;

    const existingRequirements = Array.isArray(projectContext?.architecture?.requirements)
      ? projectContext.architecture.requirements
      : Array.isArray(projectContext?.architecture?.system_model?.requirements)
        ? projectContext.architecture.system_model.requirements
        : Array.isArray(activeConversation?.derivedRequirements)
          ? activeConversation.derivedRequirements
          : [];
    const commitDesignIntentRevision = async () => {
      const requestPayload = {
        latest_message: trimmed,
        conversation: requestMessages.slice(-8),
        existing_requirements: existingRequirements,
        project_id: projectContext?.workspaceId || activeConversation?.linkedWorkspaceId || conversationId,
        source_message_ids: allRequestMessages.map((message) => message.id).filter(Boolean),
        previous_design_intent_revision: activeConversation?.designIntentRevision || null,
        attachments: requestAttachments,
      };
      try {
        const { response, payload } = await postDesignIntentExtractionWithLegacyReview({
          url: REQUIREMENT_EXTRACTION_URL,
          payload: requestPayload,
          signal: controller.signal,
          fetcher: apiFetch,
        });
        if (!response.ok || payload?.ok === false) {
          throw new Error(payload?.error || "Maverick could not commit the design intent for this message.");
        }
        const requirements = Array.isArray(payload?.requirements) ? payload.requirements : [];
        const designIntentRevision = normalizeDesignIntentRevision(payload?.design_intent_revision || {});
        if (!hasCompleteDesignIntentReference(designIntentRevision) || !designIntentRevision.committed) {
          throw new Error("The requirements service did not return an immutable committed design-intent revision.");
        }
        const authoritativeConversationRequirements = [
          ...(Array.isArray(designIntentRevision.explicit_requirements) ? designIntentRevision.explicit_requirements : []),
          ...(Array.isArray(designIntentRevision.derived_obligations) ? designIntentRevision.derived_obligations : []),
        ];
        updateConversation(conversationId, (conversation) => ({
          ...conversation,
          // The committed revision replaces the old append-only projection so
          // explicit retractions and superseded values cannot remain visible.
          derivedRequirements: authoritativeConversationRequirements,
          designIntentRevision,
          updatedAt: Date.now(),
        }));
        onRequirementsExtracted?.({
          conversationId,
          workspaceId: projectContext?.workspaceId || activeConversation?.linkedWorkspaceId || null,
          requirements,
          designIntentRevision,
        });
        return { requirements, designIntentRevision };
      } catch (extractionError) {
        if (extractionError?.name !== "AbortError") console.warn("Design-intent commit failed", extractionError);
        throw extractionError;
      }
    };

    try {
      const shouldAnalyzeChange = projectLinked && shouldTreatAsProjectChange(trimmed, projectChangeMode);
      if (shouldAnalyzeChange) {
        setProgressEvents([{ id: `impact-${requestId}`, message: "Tracing the change across requirements, architecture, implementation, and verification", elapsed: 0 }]);
        const preview = await requestSystemChangePreview({
          userRequest: trimmed,
          attachments: userMessage.attachments,
          signal: controller.signal,
        });
        if (preview) {
          setSystemPatchError("");
          setSystemPatchPreview(preview);
          setSystemPatchSourceConversationId(conversationId);
          setProjectWorkflowView("update");
          appendAssistantMessage(
            conversationId,
            "I interpreted this as a proposed project change. The current baseline is unchanged. Review the impact, then use Update system to propagate the approved change across the complete project.",
            {
              elapsedSeconds: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
              projectEvent: "system_patch_preview",
            },
          );
          return;
        }
      }

      if (projectLinked) setProjectWorkflowView("conversation");

      // The chat explanation is generated only after the immutable revision is
      // committed, and receives that exact revision as its sole intent source.
      const requirementExtraction = commitDesignIntentRevision();
      const { designIntentRevision } = await requirementExtraction;
      const ideaRequest = attachDesignIntentReference({
        request_id: requestId,
        messages: requestMessages,
        attachments: requestAttachments,
        design_intent_revision: designIntentRevision,
      }, designIntentRevision);
      const response = await apiFetch(IDEA_STREAM_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(ideaRequest),
        signal: controller.signal,
      });

      if (!response.ok) {
        let failure = null;
        try {
          failure = await response.json();
        } catch {
          // Preserve the status fallback when a proxy returns a non-JSON body.
        }
        throw new Error(failure?.error || `Request failed: ${response.status}`);
      }
      if (!response.body) throw new Error("Streaming response body was unavailable");

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finalData = null;

      const handlePacket = (packet) => {
        if (!packet || typeof packet !== "object") return false;
        if (packet.type === "progress") {
          setProgressEvents((current) => mergeProgressEvent(current, packet.event));
          return false;
        }
        if (packet.type === "final") {
          finalData = packet.data;
          return true;
        }
        if (packet.type === "error") {
          throw new Error(packet.error || "Idea chat failed");
        }
        return false;
      };

      streamLoop: while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";
        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line) continue;
          if (handlePacket(JSON.parse(line))) break streamLoop;
        }
      }

      if (!finalData && buffer.trim()) handlePacket(JSON.parse(buffer.trim()));
      if (!finalData) throw new Error("Backend stream ended without a final response");

      try {
        await reader.cancel();
      } catch {
        // The server may already have closed the stream.
      }

      const assistantMessage = {
        id: makeId("message"),
        role: "assistant",
        content: finalData.message || "I could not form a response.",
        elapsedSeconds: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
        designIntentRevisionId: designIntentRevision.revision_id,
        designIntentContentHash: designIntentRevision.content_hash,
      };

      updateConversation(conversationId, (conversation) => ({
        ...conversation,
        updatedAt: Date.now(),
        messages: [...conversation.messages, assistantMessage],
      }));
    } catch (requestError) {
      if (requestError?.name === "AbortError") {
        updateConversation(conversationId, (conversation) => ({
          ...conversation,
          updatedAt: Date.now(),
          messages: [
            ...conversation.messages,
            {
              id: makeId("message"),
              role: "assistant",
              content: "Response stopped.",
              elapsedSeconds: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
              stopped: true,
            },
          ],
        }));
      } else {
        const message = formatAssistantError(requestError);
        setError(message);
        updateConversation(conversationId, (conversation) => ({
          ...conversation,
          updatedAt: Date.now(),
          messages: [
            ...conversation.messages,
            {
              id: makeId("message"),
              role: "assistant",
              content: message,
              elapsedSeconds: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
            },
          ],
        }));
      }
    } finally {
      if (requestControllerRef.current === controller) requestControllerRef.current = null;
      setLoading(false);
      setPromptStartedAt(null);
    }
  };

  const convertMessage = async (messageIndex) => {
    if (!activeConversation) return;
    const designIntentRevision = normalizeDesignIntentRevision(activeConversation.designIntentRevision || {});
    if (!hasCompleteDesignIntentReference(designIntentRevision) || !designIntentRevision.committed) {
      setError("This chat does not yet have a committed design-intent revision. Send one more message so Maverick can commit the current intent before conversion.");
      return;
    }
    const prompt = buildArchitecturePrompt(activeConversation, messageIndex);
    const workspaceId = await Promise.resolve(
      onConvertToArchitecture?.({
        prompt,
        conversationId: activeConversation.id,
        conversationTitle: activeConversation.title,
        throughMessageId: activeConversation.messages?.[messageIndex]?.id || null,
        designIntentRevision,
      }),
    );
    if (workspaceId) {
      updateConversation(activeConversation.id, (conversation) => {
        const linkedWorkspaceIds = [
          workspaceId,
          ...conversationWorkspaceIds(conversation).filter((id) => id !== workspaceId),
        ];
        return {
          ...conversation,
          linkedWorkspaceIds,
          linkedWorkspaceId: workspaceId,
          updatedAt: Date.now(),
        };
      });
    }
  };

  const convertCurrentConversation = () => {
    if (!canConvertCurrentChat || !activeConversation?.messages?.length) return;
    convertMessage(activeConversation.messages.length - 1);
  };

  const lastPropagationSummary = lastSystemPatchResult?.change_propagation_graph?.summary
    || lastSystemPatchResult?.propagation_summary
    || {};
  const lastPropagationAllCurrent = Boolean(lastPropagationSummary.all_current);
  const lastPropagationComplete = Boolean(lastPropagationSummary.complete);
  const lastPropagationUnresolved = Number(lastPropagationSummary.unresolved_count || 0) || 0;
  const lastPropagationTitle = lastPropagationAllCurrent
    ? "Change propagation resolved"
    : lastPropagationComplete && lastPropagationUnresolved
      ? "Propagation closed with unresolved items"
      : "Canonical revision committed";
  const lastPropagationDetail = lastPropagationAllCurrent
    ? `Revision ${lastSystemPatchResult?.design_revision_after} · every affected output has an explicit terminal resolution.`
    : lastPropagationComplete && lastPropagationUnresolved
      ? `Revision ${lastSystemPatchResult?.design_revision_after} · ${lastPropagationUnresolved} affected node${lastPropagationUnresolved === 1 ? " remains" : "s remain"} explicitly unresolved.`
      : `Revision ${lastSystemPatchResult?.design_revision_after} · downstream outputs remain pending until regenerated, accepted unchanged, or marked unresolved.`;

  return (
    <section
      className={`idea-chat-workspace ${active ? "is-active" : ""}`}
      aria-hidden={!active}
      onPointerDown={(event) => {
        if (!event.target.closest?.(".idea-selection-menu")) setSelectionMenu(null);
        event.stopPropagation();
      }}
    >
      <div className="idea-chat-main">
        <header className="idea-chat-topbar unified-chat-topbar">
          <div className="idea-topbar-leading">
            <div className="idea-chat-title">
              <MaverickMark className="idea-title-mark" />
              <span><strong>Maverick Assistant</strong><small>Ask, import, or propose a project change</small></span>
            </div>
          </div>

          <button type="button" className="idea-topbar-new" onClick={startNewChat} disabled={loading}>
            <Plus size={16} />
            New chat
          </button>
        </header>

        <div
          className={`idea-chat-scroll ${conversationStarted ? "has-content" : "is-empty"}`}
          ref={scrollRef}
          onMouseUp={captureTextSelection}
          onKeyUp={captureTextSelection}
          onScroll={() => setSelectionMenu(null)}
        >
          {projectWorkflowActive ? (
            <ProjectWorkflowWorkspace
              view={projectWorkflowView}
              projectContext={effectiveProjectContext}
              latestChange={lastSystemPatchResult}
              systemPatchPreview={systemPatchPreview}
              systemPatchBusy={systemPatchBusy}
              onViewChange={setProjectWorkflowView}
              onOpenSection={onOpenProjectSection || onSectionChange}
              onChangeRequirement={startProjectChange}
              onStartChange={startProjectChange}
              onApproveSystemPatch={applyPendingSystemPatch}
              onRejectSystemPatch={rejectSystemPatch}
              onEditSystemPatch={editSystemPatchRequest}
            />
          ) : !conversationStarted ? (
            <div className="idea-chat-empty">
              <div className="idea-chat-mark"><MaverickMark className="idea-empty-mark" /></div>
              <h1>Turn a hardware idea into a validated system design.</h1>
              <p>
                Maverick creates the requirements, architecture, BOM, schematic, firmware workspace, and verification plan—then keeps every artifact linked when the design changes.
              </p>
              <div className="idea-starter-grid">
                {STARTER_PROMPTS.map((prompt) => (
                  <button key={prompt} type="button" onClick={() => sendMessage(prompt)}>
                    {prompt}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="idea-chat-thread">
              {projectLinked && systemPatchPreview ? (
                <button type="button" className="idea-pending-change-banner" onClick={() => setProjectWorkflowView("update")}>
                  <CircuitBoard size={16} />
                  <span><strong>Project change awaiting update</strong><small>The trusted baseline is unchanged until you approve the complete system update.</small></span>
                  Review impact
                </button>
              ) : null}

              {messages.map((message, index) => (
                <ChatMessage
                  key={message.id || `${message.role}-${index}`}
                  message={message}
                />
              ))}

              {loading ? (
                <div className="idea-message-row idea-message-assistant">
                  <div className="idea-assistant-avatar is-loading"><LoaderCircle size={16} /></div>
                  <ThinkingState elapsed={elapsed} events={progressEvents} />
                </div>
              ) : null}

              {projectLinked && lastSystemPatchResult ? (
                <div className={`idea-system-patch-applied ${lastPropagationAllCurrent ? "is-resolved" : lastPropagationComplete ? "is-unresolved" : "is-pending"}`} role="status">
                  {lastPropagationAllCurrent ? <Check size={16} /> : <CircuitBoard size={16} />}
                  <div>
                    <strong>{lastPropagationTitle}</strong>
                    <span>{lastPropagationDetail}</span>
                  </div>
                  <button type="button" onClick={() => setProjectWorkflowView("update")}>Review propagation <CircuitBoard size={14} /></button>
                </div>
              ) : null}
            </div>
          )}
        </div>

        {projectLinked && systemPatchPreview ? (
          <section className={`idea-update-system-bar ${systemPatchError ? "has-error" : ""}`} role="region" aria-label="Approve proposed system update">
            <div>
              <CircuitBoard size={17} />
              <span>
                <strong>{systemPatchError ? "System update failed" : "Proposed change is ready"}</strong>
                <small>{systemPatchError || "Update requirements, architecture, BoM, implementation artifacts, and verification together."}</small>
              </span>
            </div>
            <button
              type="button"
              onClick={applyPendingSystemPatch}
              disabled={systemPatchBusy}
            >
              <Check size={15} /> {systemPatchBusy ? "Updating system…" : "Update system"}
            </button>
          </section>
        ) : null}

        <div className="idea-composer-shell">
          {canConvertCurrentChat && !projectWorkflowActive ? (
            <button
              type="button"
              className="idea-architecture-handoff"
              onClick={convertCurrentConversation}
              aria-label="Convert this chat into an architecture"
            >
              <span className="idea-architecture-handoff-icon"><Network size={18} /></span>
              <span className="idea-architecture-handoff-copy">
                <strong>Convert chat to Architecture</strong>
                <small>Generate a typed system architecture from this conversation and its uploaded project files.</small>
              </span>
              <ChevronRight size={17} />
            </button>
          ) : null}
          {composerContext ? (
            <div className="idea-composer-context">
              <div>
                <span>{composerContext.mode === "write" ? "Write" : "Ask Maverick"}</span>
                <button
                  type="button"
                  onClick={() => setComposerContext(null)}
                  aria-label="Remove selected text"
                >
                  <X size={14} />
                </button>
              </div>
              <p>{composerContext.text}</p>
            </div>
          ) : null}
          {projectLinked ? (
            <div className="idea-project-composer-mode" role="group" aria-label="Project assistant mode">
              <button type="button" className={projectChangeMode === "ask" ? "active" : ""} onClick={() => setProjectChangeMode("ask")}>Ask</button>
              <button type="button" className={projectChangeMode === "auto" ? "active" : ""} onClick={() => setProjectChangeMode("auto")}>Auto-detect</button>
              <button type="button" className={projectChangeMode === "change" ? "active" : ""} onClick={() => setProjectChangeMode("change")}>Propose change</button>
              <span>{projectChangeMode === "change" ? "Creates an impact preview before mutation" : projectChangeMode === "ask" ? "Answers without changing project state" : "Maverick distinguishes questions from changes"}</span>
            </div>
          ) : null}
          <AgentComposer
            value={input}
            onChange={setInput}
            onSubmit={() => sendMessage(input)}
            placeholder={
              composerContext?.mode === "write"
                ? "Tell Maverick what to write"
                : composerContext
                  ? "Ask Maverick about the selected text"
                  : projectLinked && projectChangeMode === "change"
                    ? "Describe a requirement or system change"
                    : "Ask Maverick"
            }
            attachments={pendingAttachments}
            onAttachmentsChange={setPendingAttachments}
            attachmentScope="idea_chat"
            attachmentOwnerId={activeConversation?.id || "new_idea"}
            disabled={loading}
            busy={loading}
            onStop={stopThinking}
            ariaLabel={projectLinked ? "Message the Maverick project command center" : "Message Maverick Ideas"}
            className="idea-gpt-composer"
            inputRef={textareaRef}
          />
          {error ? <p className="idea-chat-error">{error}</p> : null}
        </div>
      </div>

      {selectionMenu ? (
        <div
          className="idea-selection-menu"
          style={{ left: selectionMenu.left, top: selectionMenu.top }}
          onPointerDown={(event) => event.preventDefault()}
          role="toolbar"
          aria-label="Selected text actions"
        >
          <button type="button" onClick={() => attachSelectedText("ask")}>
            <Sparkles size={15} />
            Ask Maverick
          </button>
          <span aria-hidden="true" />
          <button type="button" onClick={() => attachSelectedText("write")}>
            <PenLine size={15} />
            Write
          </button>
        </div>
      ) : null}

      <ConfirmDialog
        open={Boolean(pendingDeleteConversationId)}
        title={`Delete “${
          conversations.find((conversation) => conversation.id === pendingDeleteConversationId)?.title || "this chat"
        }”?`}
        description="The chat will be removed. Any saved architecture remains available as its own project."
        confirmLabel="Delete chat"
        onCancel={() => setPendingDeleteConversationId(null)}
        onConfirm={confirmDeleteConversation}
      />

      <ConfirmDialog
        open={Boolean(pendingDelinkConversationId)}
        title="Delink this chat?"
        description="The chat and every linked architecture will remain saved, but they will become separate projects and will no longer open together."
        confirmLabel="Delink chat"
        destructive={false}
        onConfirm={confirmDelinkConversation}
        onCancel={() => setPendingDelinkConversationId(null)}
      />

      <TextInputDialog
        open={Boolean(pendingRenameConversationId)}
        title="Rename chat"
        description="Linked chat, architecture, and schematic histories will use the same name."
        initialValue={
          conversations.find((conversation) => conversation.id === pendingRenameConversationId)?.title || ""
        }
        onConfirm={renameConversation}
        onCancel={() => setPendingRenameConversationId(null)}
      />
    </section>
  );
}
