import { useMemo, useState } from "react";
import {
  Clock3,
  FolderKanban,
  MessageSquareText,
  MoreHorizontal,
  Plus,
  Search,
  Save,
  Trash2,
} from "lucide-react";
import MaverickMark from "./MaverickMark.jsx";
import { ItemActionsMenu, WorkspaceSectionBadge } from "./WorkspaceChrome.jsx";
import { formatWorkspaceUpdatedAt, workspaceSummary } from "./workspacePersistence.js";

function normalizeText(value) {
  return String(value || "").trim().toLowerCase();
}

function conversationWorkspaceIds(conversation) {
  return [...new Set([
    ...(Array.isArray(conversation?.linkedWorkspaceIds) ? conversation.linkedWorkspaceIds : []),
    conversation?.linkedWorkspaceId,
  ].filter(Boolean))];
}

function projectSearchText(workspace) {
  return [
    workspace?.title,
    workspace?.sourceConversationTitle,
    workspace?.architecture?.title,
    workspace?.architecture?.summary,
    workspace?.architecture?.project_summary,
  ].filter(Boolean).join(" ").toLowerCase();
}

function ProjectRow({ workspace, active, onOpen, onRename, onDelete, onDelink }) {
  const summary = workspaceSummary(workspace);
  const revision = Number(
    workspace?.architecture?.architecture_revision
      || workspace?.architecture?.revision
      || workspace?.architecture?.model?.revision
      || 1,
  ) || 1;

  return (
    <article className={`project-library-row ${active ? "is-active" : ""}`}>
      <button type="button" className="project-library-open" onClick={() => onOpen?.(workspace.id)}>
        <span className="project-library-mark"><MaverickMark /></span>
        <span className="project-library-copy">
          <strong>{workspace.title || "Untitled hardware project"}</strong>
          <small>
            <Clock3 size={12} /> {formatWorkspaceUpdatedAt(workspace.updatedAt)}
            <span aria-hidden="true">·</span>
            Revision {revision}
          </small>
        </span>
        <WorkspaceSectionBadge sections={summary?.sections} compact />
      </button>
      <ItemActionsMenu
        label={workspace.title || "project"}
        onRename={() => onRename?.(workspace.id)}
        onDelete={() => onDelete?.(workspace.id)}
        onDelink={() => onDelink?.(workspace.id)}
        canDelink={Boolean(workspace.sourceConversationId)}
      />
    </article>
  );
}

function DraftConversationRow({ conversation, onOpen, onDelete }) {
  return (
    <article className="project-library-row project-library-draft-row">
      <button type="button" className="project-library-open" onClick={() => onOpen?.(conversation.id)}>
        <span className="project-library-mark is-chat"><MessageSquareText size={18} /></span>
        <span className="project-library-copy">
          <strong>{conversation.title || "Untitled conversation"}</strong>
          <small>
            <Clock3 size={12} /> {formatWorkspaceUpdatedAt(conversation.updatedAt)}
            <span aria-hidden="true">·</span>
            {conversation.messageCount || 0} message{conversation.messageCount === 1 ? "" : "s"}
          </small>
        </span>
        <span className="project-library-draft-label">Draft chat</span>
      </button>
      <button
        type="button"
        className="project-library-delete-draft"
        onClick={() => onDelete?.(conversation.id)}
        aria-label={`Delete ${conversation.title || "conversation"}`}
        title="Delete conversation"
      >
        <Trash2 size={15} />
      </button>
    </article>
  );
}

export default function ProjectLibraryWorkspace({
  workspaces = [],
  activeWorkspaceId = null,
  conversations = [],
  onOpenProject,
  onOpenConversation,
  onCreateProject,
  onRenameProject,
  onDeleteProject,
  onDelinkProject,
  onDeleteConversation,
  onSaveProject,
  saveStatus = "",
}) {
  const [query, setQuery] = useState("");
  const normalizedQuery = normalizeText(query);

  const projects = useMemo(
    () => [...workspaces]
      .sort((a, b) => (Number(b?.updatedAt) || 0) - (Number(a?.updatedAt) || 0))
      .filter((workspace) => !normalizedQuery || projectSearchText(workspace).includes(normalizedQuery)),
    [workspaces, normalizedQuery],
  );

  const drafts = useMemo(
    () => [...conversations]
      .filter((conversation) => !conversationWorkspaceIds(conversation).length)
      .filter((conversation) => (conversation.messageCount || 0) > 0)
      .sort((a, b) => (Number(b?.updatedAt) || 0) - (Number(a?.updatedAt) || 0))
      .filter((conversation) => {
        if (!normalizedQuery) return true;
        return [conversation.title, conversation.preview].filter(Boolean).join(" ").toLowerCase().includes(normalizedQuery);
      }),
    [conversations, normalizedQuery],
  );

  return (
    <section className="project-library-workspace" aria-label="Project library">
      <header className="project-library-header">
        <div>
          <span className="project-library-eyebrow">Workspace</span>
          <h1>Project library</h1>
          <p>Open a saved project or return to an unlinked hardware conversation.</p>
        </div>
        <div className="project-library-header-actions">
          <button
            type="button"
            className="project-library-save"
            onClick={onSaveProject}
            disabled={!activeWorkspaceId}
            title={activeWorkspaceId ? "Save the complete active project now" : "Open a project before saving"}
          >
            <Save size={16} /> {saveStatus || "Save active project"}
          </button>
          <button type="button" className="project-library-new" onClick={onCreateProject}>
            <Plus size={16} /> New project
          </button>
        </div>
      </header>

      <div className="project-library-toolbar">
        <label className="project-library-search">
          <Search size={16} />
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search projects and drafts" />
        </label>
        <span>{projects.length} project{projects.length === 1 ? "" : "s"}</span>
      </div>

      <div className="project-library-content">
        <section className="project-library-section">
          <div className="project-library-section-heading">
            <FolderKanban size={16} />
            <div><strong>Saved projects</strong><small>Canonical project state and linked engineering artifacts</small></div>
          </div>
          <div className="project-library-list">
            {projects.map((workspace) => (
              <ProjectRow
                key={workspace.id}
                workspace={workspace}
                active={workspace.id === activeWorkspaceId}
                onOpen={onOpenProject}
                onRename={onRenameProject}
                onDelete={onDeleteProject}
                onDelink={onDelinkProject}
              />
            ))}
            {!projects.length ? (
              <div className="project-library-empty">
                <MaverickMark />
                <strong>No saved projects found</strong>
                <p>Start a project in Maverick Chat, then establish its architecture baseline.</p>
                <button type="button" onClick={onCreateProject}><Plus size={15} /> New project</button>
              </div>
            ) : null}
          </div>
        </section>

        {drafts.length ? (
          <section className="project-library-section">
            <div className="project-library-section-heading">
              <MessageSquareText size={16} />
              <div><strong>Draft conversations</strong><small>Chats that have not been converted into a saved project</small></div>
            </div>
            <div className="project-library-list">
              {drafts.map((conversation) => (
                <DraftConversationRow
                  key={conversation.id}
                  conversation={conversation}
                  onOpen={onOpenConversation}
                  onDelete={onDeleteConversation}
                />
              ))}
            </div>
          </section>
        ) : null}
      </div>
    </section>
  );
}
