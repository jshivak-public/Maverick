import {
  GitPullRequestArrow,
  History,
  MessageSquareText,
  Network,
  Settings,
  ShieldCheck,
  Target,
} from "lucide-react";
import MaverickMark from "./MaverickMark.jsx";

/*
 * Keep the rail intentionally small. These destinations map to Maverick's
 * unique engineering loop instead of mirroring generic project-management
 * software:
 *
 *   Chat -> Intent -> System -> Update -> Verify
 *
 * Artifact access lives inside System and Update. Findings and approvals live
 * inside Verify and Update. This keeps the rail readable on laptop screens and
 * prevents the same project state from being repeated across several pages.
 */
export const PROJECT_WORKFLOW_ITEMS = Object.freeze([
  { id: "conversation", label: "Chat", icon: MessageSquareText },
  { id: "intent", label: "Intent", icon: Target },
  { id: "system", label: "System", icon: Network },
  { id: "update", label: "Update", icon: GitPullRequestArrow },
  { id: "verify", label: "Verify", icon: ShieldCheck },
]);

function NavigationButton({ item, active, badge, onClick }) {
  const Icon = item.icon;
  return (
    <button
      type="button"
      className={active ? "active" : ""}
      onClick={() => onClick?.(item.id)}
      aria-current={active ? "page" : undefined}
      aria-label={item.label}
      data-label={item.label}
      title={item.label}
    >
      <Icon size={22} strokeWidth={1.85} />
      <span className="project-workflow-nav-label">{item.label}</span>
      {badge ? <span className="project-workflow-nav-badge">{badge}</span> : null}
    </button>
  );
}

export default function ProjectWorkflowSidebar({
  activeView = "conversation",
  onViewChange,
  summary,
  issueCount = 0,
  patchPending = false,
  historyOpen = false,
  onToggleHistory,
  projectLinked = false,
}) {
  const artifactCount = Number(summary?.attentionArtifacts?.length || 0);
  const badges = {
    intent: Number(summary?.proposedRequirementCount || 0),
    system: artifactCount,
    update: patchPending ? 1 : artifactCount,
    verify: issueCount,
  };

  return (
    <aside className={`project-workflow-sidebar ${projectLinked ? "is-linked" : "is-unlinked"}`} aria-label="Maverick engineering workflow">
      <div className="project-workflow-brand">
        <button
          type="button"
          onClick={() => onViewChange?.("conversation")}
          aria-label="Open Maverick Chat"
          title="Maverick Chat"
        >
          <MaverickMark className="project-workflow-mark" />
        </button>
      </div>

      <nav className="project-workflow-nav" aria-label="Engineering workflow">
        {PROJECT_WORKFLOW_ITEMS.map((item) => (
          <NavigationButton
            key={item.id}
            item={item}
            active={activeView === item.id}
            badge={badges[item.id]}
            onClick={onViewChange}
          />
        ))}
      </nav>

      <div className="project-workflow-footer">
        <button
          type="button"
          className={`project-workflow-history-toggle ${historyOpen ? "is-open" : ""}`}
          onClick={onToggleHistory}
          aria-expanded={historyOpen}
          aria-label={historyOpen ? "Hide chat history" : "Show chat history"}
          data-label={historyOpen ? "Hide chat history" : "Chat history"}
          title={historyOpen ? "Hide chat history" : "Chat history"}
        >
          <History size={22} strokeWidth={1.85} />
          <span className="project-workflow-nav-label">Chat history</span>
        </button>
        <NavigationButton
          item={{ id: "settings", label: "Project settings", icon: Settings }}
          active={activeView === "settings"}
          onClick={onViewChange}
        />
      </div>
    </aside>
  );
}
