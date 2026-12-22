import { useState } from "react";
import { Box, CircuitBoard, Code2, GitCompareArrows, GitBranch, Network, Package, Search, Wrench } from "lucide-react";
import { projectArtifactStatusLabel, summarizeProjectWorkspace } from "./projectWorkspace.js";

const ENGINEERING_DISCIPLINES = [
  { id: "architecture", artifactId: "architecture", label: "Architecture", role: "Shared system source", icon: Network, kind: "source" },
  { id: "virtual_prototype", artifactId: "virtual_prototype", label: "Physical Design", role: "Layout, packaging, assembly", icon: Box, kind: "track" },
  { id: "connections", artifactId: "schematic", label: "Schematic", role: "Electrical implementation", icon: CircuitBoard, kind: "track" },
  { id: "software_workspace", artifactId: "software_workspace", label: "Firmware", role: "Software implementation", icon: Code2, kind: "track" },
];

const RELATED_BY_ACTIVE = {
  architecture: [
    { id: "electrical_architecture", label: "Electrical Wiring Map", icon: CircuitBoard },
    { id: "system_map", label: "System Map", icon: GitBranch },
    { id: "interfaces", label: "Interfaces", icon: GitCompareArrows },
    { id: "software_architecture", label: "Software Architecture", icon: Network },
  ],
  virtual_prototype: [
    { id: "cad", label: "Mechanical / CAD", icon: Box },
  ],
  connections: [
    { id: "bom", label: "BOM", icon: Package },
    { id: "schematic_evidence", label: "Evidence Review", icon: Search },
  ],
  software_workspace: [
    { id: "software_architecture", label: "Software Architecture", icon: Network },
    { id: "build_plan", label: "Build Plan", icon: Wrench },
  ],
};

function activeCoreId(viewMode) {
  return ENGINEERING_DISCIPLINES.some((item) => item.id === viewMode) ? viewMode : "";
}

function tone(status) {
  const value = String(status || "not_generated");
  if (["current", "synced", "accepted", "verified"].includes(value)) return "good";
  if (["blocked", "failed"].includes(value)) return "danger";
  if (["stale", "out_of_date", "requires_review", "requires_regeneration"].includes(value)) return "warning";
  return "neutral";
}

export default function UnifiedArtifactTabs({ viewMode, projectContext, projectRevision = 1, onOpenDestination }) {
  const activeId = activeCoreId(viewMode);
  const [relatedTarget, setRelatedTarget] = useState("");
  if (!activeId) return null;
  const summary = summarizeProjectWorkspace(projectContext || { revision: projectRevision });
  const related = RELATED_BY_ACTIVE[activeId] || [];
  const activeDiscipline = ENGINEERING_DISCIPLINES.find((item) => item.id === activeId);

  const openRelated = (event) => {
    const target = event.target.value;
    setRelatedTarget("");
    if (target) onOpenDestination?.(target);
  };

  return (
    <div className="unified-engineering-switcher parallel-editor-switcher">
      <div className="parallel-editor-toolbar">
        <div className="unified-engineering-stage-switch" role="group" aria-label="Engineering lifecycle stage">
          <button type="button" className={["architecture", "virtual_prototype"].includes(activeId) ? "active" : ""} onClick={() => onOpenDestination?.("system_design")}>
            <Network size={14} /><span>System Design</span>
          </button>
          <button type="button" className={["connections", "software_workspace"].includes(activeId) ? "active" : ""} onClick={() => onOpenDestination?.("implementation")}>
            <Wrench size={14} /><span>Implementation</span>
          </button>
        </div>
        <div className="parallel-editor-context">
          <strong>{activeDiscipline?.label}</strong>
          <span>{activeDiscipline?.role}</span>
        </div>
        <div className="parallel-related-select">
          <label htmlFor="maverick-related-view">Related view</label>
          <select id="maverick-related-view" value={relatedTarget} onChange={openRelated}>
            <option value="">Choose…</option>
            {related.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
          </select>
        </div>
        <span className="unified-artifact-revision">Rev {summary.revision || projectRevision}</span>
      </div>

      <nav className="parallel-discipline-switcher" aria-label="Connected engineering disciplines">
        {ENGINEERING_DISCIPLINES.map((tab) => {
          const Icon = tab.icon;
          const artifact = summary.artifacts.find((item) => item.id === tab.artifactId) || {};
          const status = artifact.status || "not_generated";
          return (
            <button
              key={tab.id}
              type="button"
              className={`${tab.kind === "source" ? "is-source" : "is-track"} flow-${tone(status)} ${tab.id === activeId ? "active" : ""}`}
              onClick={() => onOpenDestination?.(tab.id)}
              aria-current={tab.id === activeId ? "page" : undefined}
              title={`${tab.label}: ${projectArtifactStatusLabel(status)}`}
            >
              <span className="parallel-discipline-icon"><Icon size={15} /></span>
              <span className="parallel-discipline-copy"><strong>{tab.label}</strong><small>{tab.role}</small></span>
              <span className={`parallel-discipline-status tone-${tone(status)}`} aria-label={projectArtifactStatusLabel(status)} />
            </button>
          );
        })}
      </nav>
    </div>
  );
}
