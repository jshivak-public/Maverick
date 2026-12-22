import { useEffect, useState } from "react";
import {
  Bot,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  CircuitBoard,
  ClipboardCheck,
  Code2,
  Cpu,
  FileCode2,
  FolderOpen,
  GitCompareArrows,
  GitPullRequestArrow,
  Home,
  ListChecks,
  MessageSquareText,
  Network,
  Package,
  Settings,
  Wrench,
} from "lucide-react";
import MaverickMark from "./MaverickMark.jsx";
import { projectArtifactStatusLabel, summarizeProjectWorkspace } from "./projectWorkspace.js";

const NAV_COLLAPSED_KEY = "maverick.unifiedNavigation.collapsed.v1";

export const UNIFIED_LIFECYCLE_ITEMS = Object.freeze([
  { id: "overview", label: "Overview", icon: Home },
  { id: "requirements", label: "Requirements", icon: ListChecks },
  { id: "system_design", label: "System Design", icon: Network },
  { id: "implementation", label: "Implementation", icon: Wrench },
  { id: "verification", label: "Verification", icon: ClipboardCheck },
  { id: "changes", label: "Changes", icon: GitPullRequestArrow },
]);

const ENGINEERING_CHILDREN = Object.freeze({
  system_design: [
    { id: "system_map", artifactId: "architecture", label: "System Map", icon: Network },
    { id: "electrical_architecture", artifactId: "architecture", label: "Electrical Wiring Map", icon: CircuitBoard },
  ],
  implementation: [
    { id: "bom", label: "BOM", icon: Package },
    { id: "connections", artifactId: "schematic", label: "Schematic", icon: CircuitBoard },
    { id: "software_workspace", artifactId: "software_workspace", label: "Firmware", icon: Code2 },
    { id: "cad", artifactId: "virtual_prototype", label: "Mechanical / CAD", icon: FileCode2 },
    { id: "build_plan", label: "Build Plan", icon: Wrench },
  ],
});

export function lifecycleSectionForView(viewMode = "overview") {
  if (["architecture", "electrical_architecture", "system_map", "interfaces", "software_architecture", "virtual_prototype", "system_design"].includes(viewMode)) return "system_design";
  if (["bom", "connections", "software_workspace", "cad", "build_plan", "implementation"].includes(viewMode)) return "implementation";
  if (viewMode === "requirements") return "requirements";
  if (viewMode === "verification") return "verification";
  if (viewMode === "changes") return "changes";
  if (viewMode === "project_library" || viewMode === "project_history") return "project_library";
  if (viewMode === "project_settings") return "project_settings";
  if (viewMode === "chat") return "chat";
  return "overview";
}

function NavButton({ item, active, badge, collapsed, onClick, className = "" }) {
  const Icon = item.icon;
  return (
    <button
      type="button"
      className={`${className} ${active ? "active" : ""}`.trim()}
      onClick={onClick}
      aria-current={active ? "page" : undefined}
      title={collapsed ? item.label : undefined}
    >
      <span className="unified-nav-icon"><Icon size={18} /></span>
      <span className="unified-nav-label">{item.label}</span>
      {badge ? <strong aria-label={`${badge} items requiring attention`}>{badge}</strong> : null}
    </button>
  );
}

function ChildNavButton({ item, artifact, active, collapsed, onClick }) {
  const Icon = item.icon;
  const status = item.artifactId ? artifact?.status || "not_generated" : "view";
  const statusLabel = item.artifactId ? projectArtifactStatusLabel(status) : "Open view";
  return (
    <button
      type="button"
      className={`unified-engineering-child status-${String(status).replaceAll("_", "-")} ${active ? "active" : ""}`}
      onClick={onClick}
      aria-current={active ? "page" : undefined}
      title={collapsed ? `${item.label} · ${statusLabel}` : undefined}
    >
      <span className="unified-engineering-connector" aria-hidden="true" />
      <span className="unified-nav-icon"><Icon size={15} /></span>
      <span className="unified-engineering-child-copy">
        <strong>{item.label}</strong>
        {item.artifactId ? <small>{statusLabel}</small> : null}
      </span>
      {item.artifactId ? <span className="unified-engineering-status-dot" aria-label={statusLabel} /> : null}
    </button>
  );
}

function LifecycleGroup({ item, activeSection, viewMode, badge, collapsed, summary, onNavigate }) {
  const children = ENGINEERING_CHILDREN[item.id] || [];
  const open = activeSection === item.id;
  return (
    <div className={`unified-lifecycle-group ${open ? "is-active is-open" : ""}`}>
      <NavButton
        item={{ ...item, icon: item.icon }}
        active={open && !children.some((child) => child.id === viewMode)}
        badge={badge}
        collapsed={collapsed}
        onClick={() => onNavigate?.(item.id)}
        className="unified-lifecycle-parent"
      />
      {!collapsed ? <ChevronDown size={13} className="unified-lifecycle-chevron" aria-hidden="true" /> : null}
      <div className="unified-engineering-children" aria-label={`${item.label} workspaces`} hidden={collapsed || !open}>
        {children.map((child) => (
          <ChildNavButton
            key={child.id}
            item={child}
            artifact={summary.artifacts.find((artifact) => artifact.id === child.artifactId)}
            active={viewMode === child.id}
            collapsed={collapsed}
            onClick={() => onNavigate?.(child.id)}
          />
        ))}
      </div>
    </div>
  );
}

export default function UnifiedProjectNavigation({
  viewMode = "overview",
  projectContext,
  pendingChange = false,
  onNavigate,
  onOpenAssistant,
}) {
  const summary = summarizeProjectWorkspace(projectContext || {});
  const activeSection = lifecycleSectionForView(viewMode);
  const [collapsed, setCollapsed] = useState(() => {
    if (typeof window === "undefined") return false;
    return window.localStorage.getItem(NAV_COLLAPSED_KEY) === "1";
  });

  useEffect(() => {
    if (typeof window === "undefined") return;
    window.localStorage.setItem(NAV_COLLAPSED_KEY, collapsed ? "1" : "0");
  }, [collapsed]);

  const badges = {
    requirements: summary.proposedRequirementCount || 0,
    implementation: summary.attentionArtifacts.filter((artifact) => ["schematic", "software_workspace", "virtual_prototype"].includes(artifact.id)).length || 0,
    verification: summary.blockers || 0,
    changes: pendingChange ? 1 : 0,
  };

  return (
    <aside className={`unified-project-nav ${collapsed ? "is-collapsed" : ""}`} aria-label="Maverick project lifecycle">
      <div className="unified-project-brand-row">
        <button type="button" className="unified-project-brand" onClick={() => onNavigate?.("overview")} title="Maverick overview">
          <span className="unified-project-mark"><MaverickMark /></span>
          <span className="unified-brand-copy"><strong>Maverick</strong><small>Hardware engineering workspace</small></span>
        </button>
        <button
          type="button"
          className="unified-nav-collapse"
          onClick={() => setCollapsed((current) => !current)}
          aria-label={collapsed ? "Expand project navigation" : "Collapse project navigation"}
          title={collapsed ? "Expand navigation" : "Collapse navigation"}
        >
          {collapsed ? <ChevronRight size={15} /> : <ChevronLeft size={15} />}
        </button>
      </div>


      <div className="unified-nav-section-label">Project workflow</div>
      <nav className="unified-lifecycle-nav">
        <NavButton item={UNIFIED_LIFECYCLE_ITEMS[0]} active={activeSection === "overview"} collapsed={collapsed} onClick={() => onNavigate?.("overview")} />
        <NavButton item={UNIFIED_LIFECYCLE_ITEMS[1]} active={activeSection === "requirements"} badge={badges.requirements} collapsed={collapsed} onClick={() => onNavigate?.("requirements")} />
        <LifecycleGroup item={UNIFIED_LIFECYCLE_ITEMS[2]} activeSection={activeSection} viewMode={viewMode} collapsed={collapsed} summary={summary} onNavigate={onNavigate} />
        <LifecycleGroup item={UNIFIED_LIFECYCLE_ITEMS[3]} activeSection={activeSection} viewMode={viewMode} badge={badges.implementation} collapsed={collapsed} summary={summary} onNavigate={onNavigate} />
        <NavButton item={UNIFIED_LIFECYCLE_ITEMS[4]} active={activeSection === "verification"} badge={badges.verification} collapsed={collapsed} onClick={() => onNavigate?.("verification")} />
        <NavButton item={UNIFIED_LIFECYCLE_ITEMS[5]} active={activeSection === "changes"} badge={badges.changes} collapsed={collapsed} onClick={() => onNavigate?.("changes")} />
      </nav>

      <div className="unified-project-nav-bottom">
        <button
          type="button"
          className={activeSection === "chat" ? "unified-assistant-entry active" : "unified-assistant-entry"}
          onClick={onOpenAssistant}
          title={collapsed ? "Maverick Assistant" : undefined}
        >
          <span className="unified-nav-icon"><MessageSquareText size={18} /></span>
          <span className="unified-assistant-copy"><strong>Maverick Assistant</strong><small>Ask, import, or propose a change</small></span>
          <Bot size={15} className="unified-assistant-bot" />
        </button>
        <button
          type="button"
          className={activeSection === "project_library" ? "unified-settings-entry active" : "unified-settings-entry"}
          onClick={() => onNavigate?.("project_library")}
          title={collapsed ? "Project library" : undefined}
          aria-current={activeSection === "project_library" ? "page" : undefined}
        >
          <span className="unified-nav-icon"><FolderOpen size={17} /></span><span className="unified-nav-label">Project library</span>
        </button>
        <button
          type="button"
          className={activeSection === "project_settings" ? "unified-settings-entry active" : "unified-settings-entry"}
          onClick={() => onNavigate?.("project_settings")}
          title={collapsed ? "Project settings" : undefined}
        >
          <span className="unified-nav-icon"><Settings size={17} /></span><span className="unified-nav-label">Project settings</span>
        </button>
      </div>
    </aside>
  );
}
