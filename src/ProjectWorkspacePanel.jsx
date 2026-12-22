import { useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  ChevronDown,
  ChevronUp,
  CircleDot,
  FileCheck2,
  GitBranch,
  ListChecks,
  Network,
  RefreshCw,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import {
  projectArtifactStatusLabel,
  summarizeProjectWorkspace,
} from "./projectWorkspace.js";

function HealthMetric({ label, value, tone = "neutral" }) {
  return (
    <div className={`project-health-metric tone-${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function RequirementRow({ requirement, onChangeRequirement }) {
  return (
    <div className="project-requirement-row">
      <span className={`project-requirement-state state-${requirement.status}`}>
        {requirement.status.replaceAll("_", " ")}
      </span>
      <div>
        <strong>{requirement.text}</strong>
        <p>
          {requirement.priority ? `${requirement.priority} priority` : "Priority not set"}
          {requirement.verificationMethod ? ` · ${requirement.verificationMethod}` : ""}
        </p>
      </div>
      <button type="button" onClick={() => onChangeRequirement?.(requirement)}>
        Change
      </button>
    </div>
  );
}

function ArtifactRow({ artifact, onOpenSection }) {
  const needsAttention = ["stale", "out_of_date", "requires_review", "requires_regeneration", "blocked", "failed"].includes(artifact.status);
  return (
    <button
      type="button"
      className={`project-artifact-row ${needsAttention ? "needs-attention" : ""}`}
      onClick={() => onOpenSection?.(artifact.section)}
    >
      <span className="project-artifact-icon">
        {artifact.id === "architecture" ? <Network size={15} /> : artifact.id === "schematic" ? <GitBranch size={15} /> : artifact.id === "software_workspace" ? <FileCheck2 size={15} /> : <CircleDot size={15} />}
      </span>
      <span className="project-artifact-copy">
        <strong>{artifact.label}</strong>
        <small>{artifact.reason}</small>
      </span>
      <span className={`project-artifact-status status-${artifact.status}`}>
        {projectArtifactStatusLabel(artifact.status)}
      </span>
      <ArrowRight size={14} />
    </button>
  );
}

export default function ProjectWorkspacePanel({
  projectContext,
  latestChange = null,
  onOpenSection,
  onChangeRequirement,
  onStartChange,
  compact = false,
}) {
  const [requirementsOpen, setRequirementsOpen] = useState(false);
  const [artifactsOpen, setArtifactsOpen] = useState(Boolean(latestChange));
  const summary = useMemo(
    () => summarizeProjectWorkspace(projectContext || {}),
    [projectContext],
  );

  if (!summary.linked) return null;

  return (
    <section className={`project-workspace-panel ${compact ? "is-compact" : ""}`} aria-label="Project command center">
      <header className="project-workspace-header">
        <div>
          <span className="project-workspace-kicker">Current trusted baseline</span>
          <h2>{summary.title}</h2>
          <p>System Revision {summary.revision} remains authoritative until an approved candidate is applied.</p>
        </div>
        <div className={`project-health-badge health-${summary.health}`}>
          {summary.health === "healthy" ? <ShieldCheck size={16} /> : <AlertTriangle size={16} />}
          {summary.health === "healthy" ? "Healthy" : summary.health === "blocked" ? "Blocked" : "Attention needed"}
        </div>
      </header>

      <div className="project-health-grid">
        <HealthMetric label="Accepted requirements" value={summary.acceptedRequirementCount || summary.requirements.length} />
        <HealthMetric label="Proposed requirements" value={summary.proposedRequirementCount} tone={summary.proposedRequirementCount ? "warning" : "neutral"} />
        <HealthMetric label="Validation blockers" value={summary.blockers} tone={summary.blockers ? "danger" : "success"} />
        <HealthMetric label="Artifact updates" value={summary.attentionArtifacts.length} tone={summary.attentionArtifacts.length ? "warning" : "success"} />
      </div>

      {latestChange ? (
        <div className="project-latest-change">
          <div>
            <Sparkles size={16} />
            <span>
              <strong>Latest approved change</strong>
              <small>{latestChange.message || `Revision ${latestChange.design_revision_after || summary.revision} created.`}</small>
            </span>
          </div>
          <button type="button" onClick={() => setArtifactsOpen(true)}>Review downstream updates</button>
        </div>
      ) : null}

      <div className="project-workspace-actions">
        <button type="button" className="primary" onClick={onStartChange}>
          <RefreshCw size={15} /> Propose a change
        </button>
        <button type="button" onClick={() => setRequirementsOpen((open) => !open)}>
          <ListChecks size={15} /> Review requirements
          {requirementsOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
        </button>
        <button type="button" onClick={() => setArtifactsOpen((open) => !open)}>
          <GitBranch size={15} /> Artifact status
          {artifactsOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
        </button>
      </div>

      {requirementsOpen ? (
        <div className="project-requirements-list">
          <div className="project-panel-section-heading">
            <div><strong>Requirements</strong><span>Editable at any point in the project</span></div>
            <button type="button" onClick={onStartChange}>Add requirement</button>
          </div>
          {summary.requirements.length ? summary.requirements.map((requirement) => (
            <RequirementRow key={requirement.id} requirement={requirement} onChangeRequirement={onChangeRequirement} />
          )) : (
            <div className="project-empty-state">No typed requirements were found. Ask Maverick to extract them from the current project.</div>
          )}
        </div>
      ) : null}

      {artifactsOpen ? (
        <div className="project-artifact-list">
          <div className="project-panel-section-heading">
            <div><strong>Downstream artifact queue</strong><span>Accepted baseline and update obligations</span></div>
            <Check size={15} />
          </div>
          {summary.artifacts.map((artifact) => (
            <ArtifactRow key={artifact.id} artifact={artifact} onOpenSection={onOpenSection} />
          ))}
        </div>
      ) : null}
    </section>
  );
}
