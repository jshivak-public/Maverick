import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Box,
  Boxes,
  CheckCircle2,
  CircuitBoard,
  ClipboardCheck,
  Code2,
  Cpu,
  FileCheck2,
  FileCode2,
  FileText,
  GitBranch,
  GitCompareArrows,
  GitPullRequestArrow,
  History,
  ListChecks,
  MessageSquareText,
  Network,
  Package,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Target,
  Trash2,
  Unlink,
  Wrench,
  XCircle,
} from "lucide-react";
import SystemPatchPreview from "./SystemPatchPreview.jsx";
import { projectArtifactStatusLabel, summarizeProjectWorkspace } from "./projectWorkspace.js";
import { EVIDENCE_STATE_META, evidenceRestrictionLabel, evidenceSourceLabel } from "./evidenceModel.js";
import {
  collectBuildSteps,
  collectProjectAssumptions,
  collectProjectComponents,
  collectProjectInterfaces,
  collectProjectRisks,
  collectRevisionHistory,
  collectValidationIssues,
  summarizeChangeSynchronization,
} from "./projectWorkflow.js";

function statusTone(status) {
  const value = String(status || "").toLowerCase();
  if (["current", "accepted", "verified", "synced", "healthy", "implemented", "passed", "defined", "complete", "updated", "applied", "recalculated", "regenerated", "accepted_unchanged", "unaffected", "deterministically_checked", "simulation_verified", "test_verified"].includes(value)) return "good";
  if (["failed", "critical", "error", "blocking", "blocker", "high", "conflicting_evidence"].includes(value)) return "danger";
  if (["stale", "out_of_date", "requires_review", "requires_regeneration", "warning", "warn", "proposed", "candidate", "draft", "blocked", "invalidated", "substitution_required", "unchanged_requires_acceptance", "unaffected_requires_acceptance", "unresolved", "requires_confirmation"].includes(value)) return "warning";
  if (value === "document_supported") return "info";
  return "neutral";
}

function Status({ status, children }) {
  return <span className={`unified-status tone-${statusTone(status)}`}>{children || projectArtifactStatusLabel(status)}</span>;
}

function EvidenceState({ state }) {
  const meta = EVIDENCE_STATE_META[state] || EVIDENCE_STATE_META.proposed;
  return <span className={`unified-status tone-${meta.tone}`} title={meta.description}>{meta.label}</span>;
}

function EvidenceLedger({ claims }) {
  const visible = Array.isArray(claims) ? claims.slice(0, 12) : [];
  if (!visible.length) {
    return (
      <div className="unified-inline-empty">
        <ClipboardCheck size={19} />
        <span><strong>No claim-level evidence yet</strong><small>Generated proposals, document conclusions, deterministic checks, simulations, and physical tests will appear here with different authority.</small></span>
      </div>
    );
  }
  return (
    <div className="unified-evidence-ledger">
      {visible.map((claim) => {
        const normalizedValue = claim.verification?.normalized_value;
        const normalizedText = normalizedValue == null || normalizedValue === ""
          ? ""
          : `${typeof normalizedValue === "object" ? JSON.stringify(normalizedValue) : normalizedValue}${claim.verification?.unit ? ` ${claim.verification.unit}` : ""}`;
        return (
          <article key={claim.id} className={`unified-evidence-claim tone-${statusTone(claim.authorityState)}`}>
            <div className="unified-evidence-claim-main">
              <div className="unified-evidence-claim-title"><strong>{claim.claim}</strong><EvidenceState state={claim.authorityState} /></div>
              <p>{evidenceSourceLabel(claim)}</p>
              <div className="unified-evidence-claim-meta">
                <span><b>Extraction</b>{String(claim.extraction?.method || "Not recorded").replaceAll("_", " ")}</span>
                <span><b>Verification</b>{String(claim.verification?.method || "Not checked").replaceAll("_", " ")}{normalizedText ? ` · ${normalizedText}` : ""}</span>
                <span><b>Confidence</b>{claim.confidenceLevel} · {Math.round((claim.confidenceScore || 0) * 100)}%</span>
              </div>
            </div>
            <small className="unified-evidence-restriction">{evidenceRestrictionLabel(claim)}</small>
          </article>
        );
      })}
    </div>
  );
}

function PageHeader({ eyebrow, title, description, action, context }) {
  return (
    <header className="unified-workspace-page-header">
      <div className="unified-page-heading-copy">
        <span>{eyebrow}</span>
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
      <div className="unified-page-heading-side">
        {context ? <div className="unified-page-context">{context}</div> : null}
        {action}
      </div>
    </header>
  );
}

function Metric({ label, value, tone = "neutral", detail = "" }) {
  return (
    <div className={`unified-metric tone-${tone}`}>
      <strong>{value}</strong>
      <span>{label}</span>
      {detail ? <small>{detail}</small> : null}
    </div>
  );
}

function ActionCard({ icon: Icon, title, description, status, meta, actionLabel = "Open workspace", onClick }) {
  return (
    <button type="button" className="unified-action-card" onClick={onClick}>
      <span className="unified-action-icon"><Icon size={19} /></span>
      <span className="unified-action-copy">
        <strong>{title}</strong>
        <small>{description}</small>
        {meta ? <em>{meta}</em> : null}
      </span>
      {status ? <Status status={status} /> : null}
      <span className="unified-action-open">{actionLabel}<ArrowRight size={14} /></span>
    </button>
  );
}



const CORE_ENGINEERING_FLOW = [
  { id: "architecture", artifactId: "architecture", label: "System Architecture", subtitle: "Shared source for every engineering discipline", icon: Network, kind: "source" },
  { id: "virtual_prototype", artifactId: "virtual_prototype", label: "Physical Design", subtitle: "Layout, packaging, assembly, and virtual prototype", icon: Box, kind: "track" },
  { id: "connections", artifactId: "schematic", label: "Schematic", subtitle: "Electrical implementation and BOM decisions", icon: CircuitBoard, kind: "track" },
  { id: "software_workspace", artifactId: "software_workspace", label: "Firmware", subtitle: "Software behavior, configuration, and source", icon: Code2, kind: "track" },
];

function artifactActionLabel(status) {
  const value = String(status || "not_generated");
  if (["stale", "out_of_date", "requires_review"].includes(value)) return "Review update";
  if (value === "requires_regeneration") return "Regenerate";
  if (["blocked", "failed"].includes(value)) return "Resolve";
  if (value === "not_generated") return "Create";
  return "Open";
}

function EngineeringTrackCard({ item, artifact, onOpenDestination, compact }) {
  const Icon = item.icon;
  return (
    <button
      type="button"
      className={`unified-discipline-card tone-${statusTone(artifact.status)}`}
      onClick={() => onOpenDestination(item.id)}
    >
      <span className="unified-discipline-icon"><Icon size={18} /></span>
      <span className="unified-discipline-copy">
        <strong>{item.label}</strong>
        <small>{item.subtitle}</small>
        {!compact ? <em>{artifact.reason || "Linked to the accepted system architecture."}</em> : null}
      </span>
      <Status status={artifact.status || "not_generated"} />
      <span className="unified-discipline-action">{artifactActionLabel(artifact.status)} <ArrowRight size={13} /></span>
    </button>
  );
}

function EngineeringArtifactFlow({ summary, onOpenDestination, emphasis = "all", compact = false }) {
  const source = CORE_ENGINEERING_FLOW[0];
  const sourceArtifact = summary.artifacts.find((entry) => entry.id === source.artifactId) || {};
  const tracks = CORE_ENGINEERING_FLOW.slice(1);
  return (
    <section className={`unified-parallel-engineering ${compact ? "is-compact" : ""} emphasis-${emphasis}`}>
      <header>
        <div>
          <strong>Connected engineering disciplines</strong>
          <span>Architecture is the shared source. Physical, electrical, and software design develop in parallel and remain revision-linked.</span>
        </div>
      </header>
      <div className="unified-parallel-engineering-body">
        <button type="button" className={`unified-architecture-source tone-${statusTone(sourceArtifact.status)}`} onClick={() => onOpenDestination(source.id)}>
          <span className="unified-architecture-source-icon"><Network size={20} /></span>
          <span className="unified-architecture-source-copy">
            <small>Shared source</small>
            <strong>System Architecture</strong>
            {!compact ? <em>Requirements, functions, components, interfaces, decisions, and cross-domain budgets.</em> : null}
          </span>
          <Status status={sourceArtifact.status || "not_generated"} />
          <span className="unified-discipline-action">{artifactActionLabel(sourceArtifact.status)} <ArrowRight size={13} /></span>
        </button>
        <div className="unified-parallel-connector" aria-hidden="true"><span>Synchronizes</span></div>
        <div className="unified-parallel-track-grid">
          {tracks.map((item) => {
            const artifact = summary.artifacts.find((entry) => entry.id === item.artifactId) || {};
            return <EngineeringTrackCard key={item.id} item={item} artifact={artifact} onOpenDestination={onOpenDestination} compact={compact} />;
          })}
        </div>
      </div>
    </section>
  );
}

function EmptyBaseline({ onOpenAssistant, onUploadProject }) {
  return (
    <div className="unified-empty-baseline">
      <span><Sparkles size={23} /></span>
      <h2>Start your engineering project</h2>
      <p>Upload an existing project or describe what you are building. Maverick will extract draft requirements, assumptions, unresolved decisions, and architecture scope before anything becomes authoritative.</p>
      <div className="unified-empty-actions">
        <button type="button" className="unified-primary-action" onClick={onUploadProject}><FileCode2 size={15} /> Upload a project</button>
        <button type="button" className="unified-secondary-action" onClick={onOpenAssistant}><MessageSquareText size={15} /> Start a chat</button>
      </div>
    </div>
  );
}

function WorkspaceTabs({ items, active, onChange, label }) {
  return (
    <div className="unified-section-tabs" role="tablist" aria-label={label}>
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          role="tab"
          aria-selected={active === item.id}
          className={active === item.id ? "active" : ""}
          onClick={() => onChange(item.id)}
        >
          {item.icon ? <item.icon size={14} /> : null}
          <span>{item.label}</span>
          {Number(item.count || 0) ? <strong>{item.count}</strong> : null}
        </button>
      ))}
    </div>
  );
}

function ProjectStateContext({ summary, pendingChange }) {
  return (
    <>
      <span><strong>Rev {summary.revision}</strong> trusted</span>
      <span className={summary.health === "blocked" ? "is-danger" : summary.health === "attention" ? "is-warning" : "is-good"}>
        {summary.health === "blocked" ? "Blocked" : summary.health === "attention" ? "Needs synchronization" : "On track"}
      </span>
      {pendingChange ? <span className="is-warning">Candidate in review</span> : null}
    </>
  );
}

function AttentionRow({ icon: Icon, title, detail, status, onClick }) {
  const Element = onClick ? "button" : "div";
  return (
    <Element type={onClick ? "button" : undefined} className="unified-row" onClick={onClick}>
      <Icon size={16} />
      <span><strong>{title}</strong><small>{detail}</small></span>
      <Status status={status} />
    </Element>
  );
}

function relativeUpdatedAt(timestamp) {
  const value = Number(timestamp || 0);
  if (!value) return "Update time unavailable";
  const elapsed = Math.max(0, Date.now() - value);
  const minutes = Math.floor(elapsed / 60000);
  if (minutes < 1) return "Updated just now";
  if (minutes < 60) return `Updated ${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `Updated ${hours} hour${hours === 1 ? "" : "s"} ago`;
  const days = Math.floor(hours / 24);
  if (days < 7) return `Updated ${days} day${days === 1 ? "" : "s"} ago`;
  return `Updated ${new Date(value).toLocaleDateString(undefined, { month: "short", day: "numeric" })}`;
}

function explicitPhaseLabel(projectContext = {}) {
  const value = projectContext?.phase
    || projectContext?.projectPhase
    || projectContext?.lifecycleStage
    || projectContext?.architecture?.project_phase
    || projectContext?.architecture?.lifecycle_stage;
  if (!value) return "Phase not set";
  return String(value).replaceAll("_", " ").replace(/\b\w/g, (character) => character.toUpperCase());
}

function overviewHealth(summary) {
  if (summary.health === "blocked") return { label: "Blocked", status: "blocked" };
  if (summary.health === "attention") return { label: "Needs attention", status: "requires_review" };
  return { label: "On track", status: "current" };
}

function routeForIssue(issue = {}) {
  const domain = String(issue.domain || "").toLowerCase();
  if (/schematic|electrical|power|circuit|connector|pcb/.test(domain)) return "connections";
  if (/firmware|software|code|controller|gpio|protocol/.test(domain)) return "software_workspace";
  if (/physical|mechanical|cad|assembly|mass|thermal/.test(domain)) return "virtual_prototype";
  if (/requirement/.test(domain)) return "requirements";
  return "live_analysis";
}

function artifactOverviewRows({ summary, architecture, components, buildSteps }) {
  const artifact = (id) => summary.artifacts.find((entry) => entry.id === id) || {};
  const architectureArtifact = artifact("architecture");
  const schematicArtifact = artifact("schematic");
  const firmwareArtifact = artifact("software_workspace");
  const prototypeArtifact = artifact("virtual_prototype");
  const requirementCount = summary.requirements.length;
  const proofCount = summary.requirements.filter((item) => item.verificationMethod).length;
  const bomExists = components.length > 0 || Array.isArray(architecture?.bom) && architecture.bom.length > 0;
  const testPlanStatus = !requirementCount
    ? "not_generated"
    : proofCount >= requirementCount
      ? "current"
      : proofCount
        ? "requires_review"
        : "not_generated";
  return [
    {
      id: "architecture",
      label: "System architecture",
      status: architectureArtifact.status || "not_generated",
      changed: architectureArtifact.sourceRevision ? `Revision ${architectureArtifact.sourceRevision}` : `Revision ${summary.revision}`,
      target: "architecture",
    },
    {
      id: "bom",
      label: "BOM",
      status: bomExists ? "current" : "not_generated",
      changed: bomExists ? `Revision ${summary.revision}` : "—",
      target: "bom",
    },
    {
      id: "schematic",
      label: "Schematic",
      status: schematicArtifact.status || "not_generated",
      changed: ["stale", "out_of_date", "requires_review"].includes(schematicArtifact.status)
        ? schematicArtifact.reason || "Architecture changed"
        : schematicArtifact.sourceRevision
          ? `Revision ${schematicArtifact.sourceRevision}`
          : schematicArtifact.status === "current"
            ? `Revision ${summary.revision}`
            : "—",
      target: "connections",
    },
    {
      id: "firmware",
      label: "Firmware",
      status: firmwareArtifact.status || "not_generated",
      changed: firmwareArtifact.sourceRevision
        ? `Revision ${firmwareArtifact.sourceRevision}`
        : firmwareArtifact.status === "current"
          ? `Revision ${summary.revision}`
          : "—",
      target: "software_workspace",
    },
    {
      id: "virtual_prototype",
      label: "Virtual prototype",
      status: prototypeArtifact.status || "not_generated",
      changed: prototypeArtifact.sourceRevision
        ? `Revision ${prototypeArtifact.sourceRevision}`
        : prototypeArtifact.status === "current"
          ? `Revision ${summary.revision}`
          : "—",
      target: "virtual_prototype",
    },
    {
      id: "test_plan",
      label: "Test plan",
      status: testPlanStatus,
      changed: !requirementCount
        ? "Requirements not defined"
        : proofCount >= requirementCount
          ? `Revision ${summary.revision}`
          : `${requirementCount - proofCount} check${requirementCount - proofCount === 1 ? "" : "s"} missing`,
      target: "verification",
    },
  ];
}

function currentEngineeringFocus({ summary, issues, pendingChange, artifactRows, needsChatFinalization, chatDraft }) {
  if (needsChatFinalization) {
    const draftMessages = Number(chatDraft?.messageCount || 0);
    const draftRequirements = Number(chatDraft?.requirementCount || 0);
    const preserved = [
      draftMessages ? `${draftMessages} chat message${draftMessages === 1 ? "" : "s"}` : "",
      draftRequirements ? `${draftRequirements} extracted requirement${draftRequirements === 1 ? "" : "s"}` : "",
    ].filter(Boolean).join(" and ");
    return {
      title: draftMessages || draftRequirements ? "Finish the project definition in chat" : "Define the project in chat",
      why: "The saved workspace is still a draft reconstruction. BOM, schematic, firmware, and physical-design work should not begin until the architecture is generated and accepted from the project chat.",
      complete: preserved
        ? `${preserved} are preserved with this project.`
        : "The project workspace and reconstructed visual draft are preserved.",
      next: "Return to the linked chat, resolve or accept the remaining assumptions, then generate and finalize the system architecture.",
      target: "chat",
      action: "Continue in chat",
    };
  }
  const actionableIssue = issues.find((issue) => !["info", "informational", "note"].includes(String(issue.severity || "").toLowerCase()));
  if (actionableIssue) {
    const target = routeForIssue(actionableIssue);
    return {
      title: actionableIssue.title,
      why: actionableIssue.resolution || `This ${String(actionableIssue.domain || "system").replaceAll("_", " ")} finding can block implementation or invalidate downstream verification.`,
      complete: summary.currentArtifactCount
        ? `${summary.currentArtifactCount} tracked artifact${summary.currentArtifactCount === 1 ? " is" : "s are"} current with Revision ${summary.revision}.`
        : `The trusted system architecture is available at Revision ${summary.revision}.`,
      next: "Open the affected workspace, confirm the engineering constraint, and resolve or explicitly waive the finding.",
      target,
      action: target === "connections" ? "Open schematic" : target === "software_workspace" ? "Open firmware" : target === "virtual_prototype" ? "Open physical design" : "Open analysis",
    };
  }
  if (pendingChange) {
    return {
      title: "Review the proposed system change",
      why: "The current baseline remains trusted until the impact analysis and bounded artifact updates are approved.",
      complete: `Revision ${summary.revision} remains unchanged and available for comparison.`,
      next: "Review the affected requirements, architecture decisions, stale evidence, and prepared updates.",
      target: "changes",
      action: "Review change",
    };
  }
  const attentionArtifact = summary.attentionArtifacts[0];
  if (attentionArtifact) {
    return {
      title: `Synchronize ${attentionArtifact.label.toLowerCase()} with Revision ${summary.revision}`,
      why: attentionArtifact.reason || "This artifact no longer matches the accepted system architecture.",
      complete: "Unrelated engineering work remains preserved in the current artifact.",
      next: "Review the bounded update and confirm that the artifact matches the trusted architecture.",
      target: attentionArtifact.section,
      action: attentionArtifact.section === "connections" ? "Open schematic" : attentionArtifact.section === "software_workspace" ? "Open firmware" : "Review update",
    };
  }
  const missingArtifact = artifactRows.find((item) => item.status === "not_generated" && item.id !== "test_plan");
  if (missingArtifact) {
    return {
      title: `Create the ${missingArtifact.label.toLowerCase()} from the accepted architecture`,
      why: `${missingArtifact.label} is not yet represented in the connected project baseline.`,
      complete: `System Architecture Revision ${summary.revision} is ready to serve as the source.`,
      next: `Open ${missingArtifact.label.toLowerCase()} and generate the first revision-linked implementation.`,
      target: missingArtifact.target,
      action: `Open ${missingArtifact.label.toLowerCase()}`,
    };
  }
  return {
    title: "Verify the next accepted requirement",
    why: "The core engineering artifacts are current, but the project only becomes trustworthy when implementation is connected to evidence.",
    complete: `${summary.currentArtifactCount} tracked artifacts are current with Revision ${summary.revision}.`,
    next: "Open Verification and complete the next missing test or analysis obligation.",
    target: "verification",
    action: "Open verification",
  };
}

function overviewAttentionItems({ summary, issues, pendingChange }) {
  const items = [];
  for (const issue of issues) {
    if (["info", "informational", "note"].includes(String(issue.severity || "").toLowerCase())) continue;
    const target = routeForIssue(issue);
    items.push({
      id: `issue-${issue.id}`,
      issue: issue.title,
      impact: issue.resolution || `${String(issue.domain || "System").replaceAll("_", " ")} validation is incomplete or inconsistent with the trusted revision.`,
      action: target === "connections" ? "Review component" : target === "software_workspace" ? "Open firmware" : target === "virtual_prototype" ? "Open design" : "Open analysis",
      target,
    });
  }
  if (pendingChange) items.push({ id: "pending-change", issue: "Proposed system change awaiting approval", impact: "Downstream artifacts and evidence cannot be synchronized until the candidate is reviewed.", action: "Review change", target: "changes" });
  for (const artifact of summary.attentionArtifacts) {
    items.push({ id: `artifact-${artifact.id}`, issue: `${artifact.label} requires attention`, impact: artifact.reason || "The artifact may not match the trusted system revision.", action: "Review update", target: artifact.section });
  }
  const seen = new Set();
  return items.filter((item) => {
    const key = `${item.issue}:${item.target}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).slice(0, 3);
}

function overviewWorkflowStages({ summary, artifactRows, buildSteps }) {
  const requirementCount = summary.requirements.length;
  const accepted = summary.acceptedRequirementCount;
  const unresolved = Math.max(0, requirementCount - accepted);
  const architecture = artifactRows.find((item) => item.id === "architecture");
  const implementationIds = new Set(["bom", "schematic", "firmware", "virtual_prototype"]);
  const implementationRows = artifactRows.filter((item) => implementationIds.has(item.id));
  const currentImplementation = implementationRows.filter((item) => ["current", "synced", "accepted", "verified"].includes(item.status)).length + (buildSteps.length ? 1 : 0);
  const implementationTotal = implementationRows.length + 1;
  const verified = summary.requirements.filter((item) => item.status === "verified").length;
  return [
    { id: "requirements", label: "Requirements", detail: requirementCount ? `${accepted} accepted · ${unresolved} unresolved` : "Not defined", state: requirementCount && unresolved === 0 ? "complete" : requirementCount ? "attention" : "empty" },
    { id: "system_design", label: "System Design", detail: architecture?.status === "current" ? "Complete" : projectArtifactStatusLabel(architecture?.status), state: architecture?.status === "current" ? "complete" : "attention" },
    { id: "implementation", label: "Implementation", detail: currentImplementation ? `${currentImplementation} of ${implementationTotal} artifacts current` : "Not started", state: currentImplementation === implementationTotal ? "complete" : currentImplementation ? "attention" : "empty" },
    { id: "verification", label: "Verification", detail: !requirementCount ? "Not defined" : verified ? `${verified} of ${requirementCount} checks passed` : "Not started", state: requirementCount && verified === requirementCount ? "complete" : verified ? "attention" : "empty" },
  ];
}

function overviewRecentEvents({ summary, latestChange, revisionHistory }) {
  const events = [];
  if (latestChange) events.push({ id: "latest-change", title: latestChange.message || latestChange.intent_summary || `Revision ${latestChange.design_revision_after || summary.revision} created`, meta: latestChange.created_at || "Latest approved change" });
  for (const artifact of summary.attentionArtifacts) events.push({ id: `artifact-${artifact.id}`, title: `${artifact.label} marked ${projectArtifactStatusLabel(artifact.status).toLowerCase()}`, meta: artifact.reason || `Compared with Revision ${summary.revision}` });
  for (const revision of revisionHistory) events.push({ id: revision.id, title: revision.title, meta: revision.createdAt || (revision.revision ? `Revision ${revision.revision}` : "Revision history") });
  const seen = new Set();
  return events.filter((event) => {
    const key = event.title.toLowerCase();
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).slice(0, 3);
}

function projectHasBaseline({ summary, architecture, components, buildSteps }) {
  const architectureArtifact = summary.artifacts.find((item) => item.id === "architecture");
  return Boolean(
    summary.requirements.length
    || components.length
    || buildSteps.length
    || Array.isArray(architecture?.connections) && architecture.connections.length
    || Array.isArray(architecture?.system_map?.nodes) && architecture.system_map.nodes.length
    || architectureArtifact?.status && architectureArtifact.status !== "not_generated"
  );
}

function overviewNextActions({ summary, issues, pendingChange, artifactRows, buildSteps, needsChatFinalization, chatDraft }) {
  if (needsChatFinalization) {
    const requirementCount = Number(chatDraft?.requirementCount || summary.requirements.length || 0);
    return [
      {
        id: "finalize-in-chat",
        title: "Finalize the system architecture in chat",
        detail: "Continue the linked conversation, settle the remaining assumptions, and accept the generated architecture before creating implementation artifacts.",
        target: "chat",
        action: "Continue in chat",
      },
      {
        id: "review-draft-requirements",
        title: requirementCount ? `Review ${requirementCount} draft requirement${requirementCount === 1 ? "" : "s"}` : "Review the draft requirements",
        detail: "Confirm that the extracted requirements reflect the intended product before the architecture becomes authoritative.",
        target: "requirements",
        action: "Review requirements",
      },
    ];
  }
  const actions = [];
  const actionableIssue = issues.find((issue) => !["info", "informational", "note"].includes(String(issue.severity || "").toLowerCase()));
  if (actionableIssue) {
    const target = routeForIssue(actionableIssue);
    actions.push({
      id: `issue-${actionableIssue.id}`,
      title: actionableIssue.title,
      detail: actionableIssue.resolution || "Resolve the highest-impact engineering finding before relying on downstream artifacts.",
      target,
      action: target === "connections" ? "Open schematic" : target === "software_workspace" ? "Open firmware" : target === "virtual_prototype" ? "Open physical design" : "Open analysis",
    });
  }
  if (pendingChange) actions.push({ id: "candidate", title: "Review the proposed system change", detail: "Approve or reject the candidate before synchronizing implementation artifacts.", target: "changes", action: "Review change" });
  for (const artifact of summary.attentionArtifacts) {
    if (actions.length >= 3) break;
    actions.push({ id: `sync-${artifact.id}`, title: `Synchronize ${artifact.label}`, detail: artifact.reason || `Bring this artifact forward to trusted Revision ${summary.revision}.`, target: artifact.section, action: "Review update" });
  }
  for (const artifact of artifactRows) {
    if (actions.length >= 3) break;
    if (artifact.status !== "not_generated" || artifact.id === "test_plan") continue;
    actions.push({ id: `create-${artifact.id}`, title: `Create ${artifact.label}`, detail: "Generate the first revision-linked artifact from the accepted architecture.", target: artifact.target, action: "Open workspace" });
  }
  if (actions.length < 3 && buildSteps.length) actions.push({ id: "build-plan", title: "Review the integration sequence", detail: `${buildSteps.length} build steps are ready. Confirm dependencies, required evidence, and the first safe bring-up task.`, target: "build_plan", action: "Open build plan" });
  if (actions.length < 3) actions.push({ id: "verification", title: "Complete the next verification obligation", detail: "Connect the next accepted requirement to measured or documented evidence.", target: "verification", action: "Open verification" });
  if (actions.length < 3) actions.push({ id: "requirements", title: "Review requirement coverage", detail: "Confirm priorities, acceptance criteria, and unresolved assumptions before implementation drifts.", target: "requirements", action: "Open requirements" });
  const seen = new Set();
  return actions.filter((action) => {
    const key = `${action.target}:${action.title}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).slice(0, 3);
}

function Overview({ summary, projectContext, architecture, components, buildSteps, issues, revisionHistory, onOpenDestination, onOpenAssistant, onCreateProject, onStartChange, onProjectAction, latestChange, pendingChange }) {
  const hasBaseline = projectHasBaseline({ summary, architecture, components, buildSteps });
  if (!summary.linked || !hasBaseline) {
    return (
      <EmptyBaseline
        onOpenAssistant={onOpenAssistant}
        onUploadProject={() => onStartChange?.("Attach or upload the existing project files you want Maverick to import, then describe which artifacts are authoritative. Do not create a baseline until the files have been reviewed.", "ask")}
      />
    );
  }
  const health = overviewHealth(summary);
  const artifactRows = artifactOverviewRows({ summary, architecture, components, buildSteps });
  const needsChatFinalization = Boolean(projectContext?.needsChatFinalization || projectContext?.architectureFinalized === false);
  const focus = currentEngineeringFocus({ summary, issues, pendingChange, artifactRows, needsChatFinalization, chatDraft: projectContext?.chatDraft });
  const nextActions = overviewNextActions({ summary, issues, pendingChange, artifactRows, buildSteps, needsChatFinalization, chatDraft: projectContext?.chatDraft });
  const attentionItems = overviewAttentionItems({ summary, issues, pendingChange });
  const workflowStages = overviewWorkflowStages({ summary, artifactRows, buildSteps });
  const recentEvents = overviewRecentEvents({ summary, latestChange, revisionHistory });
  const phase = explicitPhaseLabel(projectContext);

  return (
    <div className="unified-control-overview">
      <header className="unified-control-header">
        <div className="unified-control-title">
          <h1>
            <button
              type="button"
              className="unified-project-title-button"
              onClick={() => onProjectAction?.("rename")}
              aria-label={`Rename project ${summary.title}`}
              title="Rename project"
            >
              <span>{summary.title}</span>
              <Pencil size={18} aria-hidden="true" />
            </button>
          </h1>
          <p>{summary.description}</p>
          <div className="unified-control-metadata" aria-label="Project status">
            <span>Revision {summary.revision}</span>
            <span>{phase}</span>
            <span>{relativeUpdatedAt(summary.updatedAt)}</span>
            <button type="button" className="unified-metadata-status" onClick={() => onOpenDestination("verification")}><Status status={health.status}>{health.label}</Status></button>
          </div>
        </div>
        <div className="unified-control-actions">
          <button type="button" className="unified-primary-action" onClick={() => onOpenDestination(focus.target)}>Continue work <ArrowRight size={14} /></button>
          <button type="button" className="unified-secondary-action" onClick={onCreateProject}><Plus size={14} /> New project</button>
          <button type="button" className="unified-icon-action" onClick={() => onOpenDestination("changes")} aria-label="Open project history" title="Project history"><History size={16} /></button>
        </div>
      </header>

      <section className="unified-focus-panel">
        <div className="unified-focus-heading">
          <span>Current engineering focus</span>
          <h2>{focus.title}</h2>
        </div>
        <dl className="unified-focus-details">
          <div><dt>Why this matters</dt><dd>{focus.why}</dd></div>
          <div><dt>Already complete</dt><dd>{focus.complete}</dd></div>
          <div><dt>Next action</dt><dd>{focus.next}</dd></div>
        </dl>
        <button type="button" className="unified-primary-action" onClick={() => onOpenDestination(focus.target)}>{focus.action} <ArrowRight size={14} /></button>
      </section>

      <section className="unified-next-actions-panel">
        <header><div><strong>What to do next</strong><span>Ordered by dependency and engineering risk</span></div></header>
        <div className="unified-next-actions-list">
          {nextActions.map((action, index) => (
            <button type="button" key={action.id} onClick={() => onOpenDestination(action.target)}>
              <em>{index + 1}</em>
              <span><strong>{action.title}</strong><small>{action.detail}</small></span>
              <b>{action.action}<ArrowRight size={12} /></b>
            </button>
          ))}
        </div>
      </section>

      <section className="unified-attention-panel">
        <header><div><strong>Needs attention{attentionItems.length ? ` — ${attentionItems.length}` : ""}</strong><span>Only items that require an engineering action</span></div></header>
        {attentionItems.length ? (
          <div className="unified-attention-table">
            <div className="unified-attention-table-head"><span>Issue</span><span>Impact</span><span>Action</span></div>
            {attentionItems.map((item) => (
              <button type="button" key={item.id} onClick={() => onOpenDestination(item.target)}>
                <strong>{item.issue}</strong><span>{item.impact}</span><em>{item.action}<ArrowRight size={12} /></em>
              </button>
            ))}
          </div>
        ) : <button type="button" className="unified-no-issues" onClick={() => onOpenDestination("verification")}><CheckCircle2 size={15} /><span>No blocking issues in the current revision</span><ArrowRight size={13} /></button>}
      </section>

      <nav className="unified-workflow-status" aria-label="Project workflow status">
        {workflowStages.map((stage, index) => (
          <button type="button" key={stage.id} className={`state-${stage.state}`} onClick={() => onOpenDestination(stage.id)}>
            <span>{stage.label}</span><strong>{stage.detail}</strong>{index < workflowStages.length - 1 ? <ArrowRight size={13} aria-hidden="true" /> : null}
          </button>
        ))}
      </nav>

      <div className="unified-overview-data-grid">
        <section className="unified-artifact-health">
          <header><strong>Artifact health</strong><span>Deliverables Maverick is keeping consistent</span></header>
          <div className="unified-artifact-health-table">
            <div className="unified-artifact-health-head"><span>Artifact</span><span>Status</span><span>Last changed</span></div>
            {artifactRows.map((artifact) => (
              <button type="button" key={artifact.id} onClick={() => onOpenDestination(artifact.target)}>
                <strong>{artifact.label}</strong><Status status={artifact.status}>{artifact.status === "not_generated" ? "Not started" : undefined}</Status><span>{artifact.changed}</span>
              </button>
            ))}
          </div>
        </section>

        <section className="unified-recent-changes">
          <header><strong>Recent changes</strong><button type="button" onClick={() => onOpenDestination("changes")}>View full history <ArrowRight size={12} /></button></header>
          {recentEvents.length ? <div className="unified-recent-change-list">{recentEvents.map((event) => <button type="button" key={event.id} onClick={() => onOpenDestination("changes")}><GitBranch size={14} /><span><strong>{event.title}</strong><small>{event.meta}</small></span></button>)}</div> : <div className="unified-empty-history"><History size={16} /><span>No recorded project changes yet.</span></div>}
        </section>
      </div>
    </div>
  );
}

function requirementField(requirement, ...keys) {
  for (const key of keys) {
    const value = requirement?.[key];
    if (value !== undefined && value !== null && String(value).trim()) return String(value);
  }
  return "Not recorded";
}

function RequirementWorkbench({ summary, interfaces, onChangeRequirement, onStartChange }) {
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState(summary.requirements[0]?.id || "");
  useEffect(() => {
    if (!summary.requirements.some((item) => item.id === selectedId)) setSelectedId(summary.requirements[0]?.id || "");
  }, [summary.requirements, selectedId]);

  if (!summary.requirements.length) return <div className="unified-inline-empty"><FileText size={19} /><span><strong>No typed requirements yet</strong><small>Ask Maverick to extract them from the project conversation or uploaded evidence.</small></span><button type="button" onClick={() => onStartChange?.("Extract a draft set of typed requirements, assumptions, constraints, and verification methods from the current project conversation and uploaded evidence. Do not accept them automatically.", "ask")}>Extract draft</button></div>;

  const normalizedQuery = query.trim().toLowerCase();
  const filtered = summary.requirements.filter((requirement) => !normalizedQuery || `${requirement.id} ${requirement.text} ${requirement.status} ${requirement.priority}`.toLowerCase().includes(normalizedQuery));
  const selected = summary.requirements.find((item) => item.id === selectedId) || filtered[0] || summary.requirements[0];
  const acceptance = requirementField(selected, "acceptanceCriteria", "acceptance_criteria");
  const source = requirementField(selected, "source", "sourceText", "source_text");
  const owner = requirementField(selected, "owner");
  const introduced = requirementField(selected, "revisionIntroduced", "revision_introduced");

  return (
    <div className="unified-requirements-workbench">
      <section className="unified-requirement-browser">
        <div className="unified-requirement-search">
          <Search size={14} />
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search requirements" aria-label="Search requirements" />
          <span>{filtered.length}</span>
        </div>
        <div className="unified-requirement-table" role="listbox" aria-label="Project requirements">
          <div className="unified-requirement-table-head"><span>ID / requirement</span><span>Priority</span><span>Status</span></div>
          {filtered.map((requirement) => (
            <button
              type="button"
              role="option"
              aria-selected={selected?.id === requirement.id}
              key={requirement.id}
              className={selected?.id === requirement.id ? "active" : ""}
              onClick={() => setSelectedId(requirement.id)}
            >
              <span><small>{requirement.id}</small><strong>{requirement.text}</strong></span>
              <em>{requirement.priority || "—"}</em>
              <Status status={requirement.status}>{requirement.status}</Status>
            </button>
          ))}
          {!filtered.length ? <div className="unified-requirement-no-results">No requirements match “{query}”.</div> : null}
        </div>
      </section>

      <aside className="unified-requirement-inspector">
        <div className="unified-requirement-inspector-head">
          <div><small>{selected.id}</small><h2>{selected.text}</h2></div>
          <button type="button" className="unified-primary-action" onClick={() => onChangeRequirement?.(selected)}><Pencil size={14} /> Propose change</button>
        </div>
        <dl className="unified-requirement-properties">
          <div><dt>Status</dt><dd><Status status={selected.status}>{selected.status}</Status></dd></div>
          <div><dt>Priority</dt><dd>{selected.priority || "Not set"}</dd></div>
          <div><dt>Type</dt><dd>{requirementField(selected, "type", "requirementType", "requirement_type")}</dd></div>
          <div><dt>Owner</dt><dd>{owner}</dd></div>
          <div><dt>Source</dt><dd>{source}</dd></div>
          <div><dt>Revision introduced</dt><dd>{introduced}</dd></div>
        </dl>
        <section><h3>Acceptance criteria</h3><p>{acceptance}</p></section>
        <section><h3>Verification method</h3><p>{selected.verificationMethod || "Not defined"}</p></section>
        <section><h3>Connected engineering state</h3><div className="unified-requirement-link-summary"><span><strong>{interfaces.length}</strong> interfaces in project</span><span><strong>{summary.artifacts.length}</strong> tracked artifacts</span><span><strong>{summary.revision}</strong> trusted revision</span></div></section>
      </aside>
    </div>
  );
}

function AssumptionRows({ assumptions, onStartChange }) {
  if (!assumptions.length) return <div className="unified-inline-empty"><Target size={19} /><span><strong>No explicit assumptions recorded</strong><small>Surface inferred values before they become hidden design dependencies.</small></span><button type="button" onClick={() => onStartChange?.("Identify every material assumption in the current project, show what depends on it, and do not change the accepted baseline.", "ask")}>Find assumptions</button></div>;
  return <div className="unified-detail-list">{assumptions.map((item) => <div key={item.id}><Status status={item.status}>{item.status}</Status><span><strong>{item.text}</strong><small>{item.rationale || item.source || "Dependency and owner not recorded"}</small></span><Target size={14} /></div>)}</div>;
}

function RiskRows({ risks, onStartChange }) {
  if (!risks.length) return <div className="unified-inline-empty"><AlertTriangle size={19} /><span><strong>No explicit risks recorded</strong><small>Review the architecture for failure modes, integration risks, and evidence gaps.</small></span><button type="button" onClick={() => onStartChange?.("Review the current project for the highest-value technical and integration risks. Do not modify the project.", "ask")}>Review risks</button></div>;
  return <div className="unified-detail-list">{risks.map((item) => <div key={item.id}><Status status={item.status}>{item.status}</Status><span><strong>{item.text}</strong><small>{item.rationale || item.owner || "Mitigation and detection method not recorded"}</small></span><AlertTriangle size={14} /></div>)}</div>;
}


function Requirements({ summary, assumptions, risks, interfaces, onChangeRequirement, onStartChange, onOpenAssistant, pendingChange }) {
  const [tab, setTab] = useState("requirements");
  const tabs = [
    { id: "requirements", label: "Requirements", icon: ListChecks, count: summary.requirements.length },
    { id: "assumptions", label: "Assumptions", icon: Target, count: assumptions.length },
    { id: "risks", label: "Risks", icon: AlertTriangle, count: risks.length },
  ];
  return (
    <>
      <PageHeader
        eyebrow="Product contract"
        title="Requirements"
        description="Define what the product must do, keep assumptions explicit, and trace every accepted statement into design and proof."
        action={<button type="button" className="unified-primary-action" onClick={() => onStartChange?.("Propose a new project requirement: ", "change")}><Plus size={15} /> Propose requirement</button>}
      />
      <WorkspaceTabs items={tabs} active={tab} onChange={setTab} label="Requirements sections" />
      {tab === "requirements" ? <RequirementWorkbench summary={summary} interfaces={interfaces} onChangeRequirement={onChangeRequirement} onStartChange={onStartChange} /> : null}
      {tab === "assumptions" ? <section className="unified-panel unified-tab-panel"><header><div><strong>Assumptions</strong><span>Values used because the project did not state them explicitly</span></div><button type="button" onClick={() => onStartChange?.("Review the current assumptions and tell me which ones create the most engineering risk. Do not modify the project.", "ask")}><Search size={14} /> Review assumptions</button></header><AssumptionRows assumptions={assumptions} onStartChange={onStartChange} /></section> : null}
      {tab === "risks" ? <section className="unified-panel unified-tab-panel"><header><div><strong>Risks</strong><span>Conditions that could invalidate the current design or evidence</span></div><button type="button" onClick={() => onStartChange?.("Review the current project for the highest-value technical and integration risks. Do not modify the project.", "ask")}><Search size={14} /> Review risks</button></header><RiskRows risks={risks} onStartChange={onStartChange} /></section> : null}
    </>
  );
}

const SYSTEM_WORKSPACES = [
  { id: "electrical_architecture", title: "Electrical Wiring Map", icon: CircuitBoard, description: "Power distribution, protection, buses, signals, endpoint wiring, and electrical compatibility in one connected map." },
  { id: "system_map", title: "System Map", icon: GitBranch, description: "Trace requirements through functions, components, interfaces, artifacts, and evidence." },
  { id: "interfaces", title: "Interface Map", icon: GitCompareArrows, description: "Typed electrical and logical contracts across system boundaries." },
  { id: "software_architecture", title: "Software Architecture", icon: Cpu, description: "Control responsibilities, drivers, safety behavior, and module boundaries." },
];

function SystemDesign({ summary, interfaces, components, onOpenDestination, onStartChange, pendingChange }) {
  return (
    <>
      <PageHeader
        eyebrow="Canonical system model"
        title="System Design"
        description="System Architecture is the shared source. Physical, electrical, and software design remain connected while developing in parallel."
        action={<button type="button" className="unified-primary-action" onClick={() => onStartChange?.("Describe the system design change you want Maverick to analyze: ", "change")}><GitPullRequestArrow size={15} /> Propose design change</button>}
      />
      <section className="unified-system-summary-strip">
        <div><strong>{components.length}</strong><span>Components</span></div>
        <div><strong>{interfaces.length}</strong><span>Interfaces</span></div>
        <div><strong>{summary.requirements.length}</strong><span>Requirements traced</span></div>
        <div><strong>3</strong><span>Parallel disciplines</span></div>
      </section>
      <EngineeringArtifactFlow summary={summary} onOpenDestination={onOpenDestination} emphasis="design" />
      <section className="unified-panel unified-related-workspaces">
        <header><div><strong>System design views</strong><span>Inspect the same canonical model from electrical, interface, software, and traceability perspectives</span></div></header>
        <div className="unified-card-grid two">
          {SYSTEM_WORKSPACES.map((workspace) => {
            const status = workspace.id === "interfaces" && !interfaces.length ? "requires_review" : "current";
            const meta = workspace.id === "interfaces" ? `${interfaces.length} contracts` : "Canonical projection";
            return <ActionCard key={workspace.id} icon={workspace.icon} title={workspace.title} description={workspace.description} meta={meta} status={status} onClick={() => onOpenDestination(workspace.id)} />;
          })}
        </div>
      </section>
    </>
  );
}

const IMPLEMENTATION_WORKSPACES = [
  { id: "bom", title: "BOM", icon: Package, artifactIndex: 0, description: "Parts, alternatives, qualification, cost, availability, and datasheet evidence." },
  { id: "cad", title: "Mechanical / CAD Handoff", icon: FileCode2, artifactIndex: 2, description: "Physical assembly, CAD parameters, feature history, exports, and constraints." },
  { id: "build_plan", title: "Build Plan", icon: Wrench, description: "Risk-aware vertical integration sequence, dependencies, and bring-up obligations." },
];

function Implementation({ summary, buildSteps, onOpenDestination, pendingChange }) {
  return (
    <>
      <PageHeader
        eyebrow="Buildable product"
        title="Implementation"
        description="BOM, Schematic, Firmware, CAD handoff, and build planning implement the accepted design without becoming separate sources of truth."
        action={<button type="button" className="unified-secondary-action" onClick={() => onOpenDestination("changes")}>Review synchronization <RefreshCw size={15} /></button>}
      />
      <EngineeringArtifactFlow summary={summary} onOpenDestination={onOpenDestination} emphasis="implementation" />
      <section className="unified-panel unified-related-workspaces">
        <header><div><strong>Build and release support</strong><span>Sourcing, CAD handoff, and build order remain connected to the same revision</span></div><button type="button" onClick={() => onOpenDestination("changes")}>Open update queue</button></header>
        <div className="unified-card-grid two">
          {IMPLEMENTATION_WORKSPACES.map((workspace) => {
            const status = Number.isInteger(workspace.artifactIndex) ? summary.artifacts[workspace.artifactIndex]?.status : buildSteps.length ? "current" : "requires_review";
            const meta = workspace.id === "build_plan" ? `${buildSteps.length} planned steps` : Number.isInteger(workspace.artifactIndex) ? summary.artifacts[workspace.artifactIndex]?.reason : "Implementation workspace";
            return <ActionCard key={workspace.id} icon={workspace.icon} title={workspace.title} description={workspace.description} meta={meta} status={status} onClick={() => onOpenDestination(workspace.id)} />;
          })}
        </div>
      </section>
    </>
  );
}

function Verification({ summary, issues, onOpenDestination, onStartChange, pendingChange }) {
  const proofRequirements = summary.requirements.filter((item) => item.verificationMethod);
  const stale = summary.attentionArtifacts;
  const evidence = summary.evidenceSummary || { total: 0, unresolved: 0, verified: 0, documentSupported: 0 };
  return (
    <>
      <PageHeader
        eyebrow="Live trust state"
        title="Verification"
        description="Separate deterministic validation, engineering review, test evidence, and physical proof so the project never looks more trusted than it is."
        action={<button type="button" className="unified-primary-action" onClick={() => onOpenDestination("live_analysis")}><ShieldCheck size={15} /> Open Live Analysis</button>}
      />
      <section className="unified-metric-grid">
        <Metric label="Blocking findings" value={summary.blockers} tone={summary.blockers ? "danger" : "good"} />
        <Metric label="All findings" value={issues.length} tone={issues.length ? "warning" : "good"} />
        <Metric label="Proof methods" value={`${proofRequirements.length}/${Math.max(summary.requirements.length, 1)}`} tone={proofRequirements.length < summary.requirements.length ? "warning" : "good"} />
        <Metric label="Evidence claims" value={evidence.total} tone={evidence.unresolved ? "warning" : evidence.total ? "good" : "neutral"} detail={`${evidence.verified || 0} checked · ${evidence.documentSupported || 0} document-only`} />
      </section>
      <section className="unified-panel unified-evidence-panel">
        <header><div><strong>Claim-level evidence ledger</strong><span>Authority reflects the strongest explicit proof step, never the confidence of the language model</span></div><button type="button" onClick={() => onOpenDestination("schematic_evidence")}>Open evidence review</button></header>
        <EvidenceLedger claims={summary.evidenceClaims} />
      </section>
      <div className="unified-verification-layout">
        <section className="unified-panel">
          <header><div><strong>Current findings</strong><span>Deterministic issues for the trusted baseline</span></div><button type="button" onClick={() => onOpenDestination("live_analysis")}>View all</button></header>
          <div className="unified-row-list">
            {issues.length ? issues.slice(0, 8).map((issue) => <AttentionRow key={issue.id} icon={statusTone(issue.severity) === "danger" ? XCircle : AlertTriangle} title={issue.title} detail={`${issue.domain}${issue.resolution ? ` · ${issue.resolution}` : ""}`} status={issue.severity} onClick={() => onOpenDestination("live_analysis")} />) : <AttentionRow icon={CheckCircle2} title="No structured validation findings" detail="Run the architecture and schematic reviewers to refresh this state." status="current" />}
          </div>
        </section>
        <section className="unified-panel">
          <header><div><strong>Review tools</strong><span>Open the real validation and evidence workspaces</span></div></header>
          <div className="unified-review-tool-list">
            <ActionCard icon={ShieldCheck} title="Architecture Design Review" description="Run the architecture auditor and inspect deterministic system findings." actionLabel="Open auditor" onClick={() => onOpenDestination("architecture_auditor")} />
            <ActionCard icon={ClipboardCheck} title="Schematic Evidence Review" description="Review datasheets, electrical evidence, blockers, and test obligations." actionLabel="Open evidence" onClick={() => onOpenDestination("schematic_evidence")} />
            <ActionCard icon={FileCheck2} title="Draft verification plan" description="Ask Maverick to define proof methods and acceptance criteria without marking anything verified." actionLabel="Ask Maverick" onClick={() => onStartChange?.("Draft a verification method and acceptance criteria for every accepted requirement. Do not mark anything verified.", "ask")} />
          </div>
        </section>
      </div>
      <section className="unified-panel">
        <header><div><strong>Re-verification queue</strong><span>Changes preserve old evidence but mark exactly when it stopped applying</span></div></header>
        <div className="unified-artifact-table">
          {stale.length ? stale.map((artifact) => <button type="button" key={artifact.id} onClick={() => onOpenDestination(artifact.section)}><span><strong>{artifact.label}</strong><small>{artifact.reason}</small></span><Status status={artifact.status} /><ArrowRight size={14} /></button>) : <div className="unified-inline-empty"><CheckCircle2 size={19} /><span><strong>No stale project projections</strong><small>Tracked artifacts agree with the trusted baseline.</small></span></div>}
        </div>
      </section>
    </>
  );
}

const SYNCHRONIZABLE_ARTIFACT_STATUSES = new Set([
  "not_generated",
  "stale",
  "out_of_date",
  "requires_review",
  "requires_regeneration",
  "invalidated",
  "substitution_required",
  "blocked",
  "failed",
]);

const ACCEPTANCE_ARTIFACT_STATUSES = new Set([
  "unchanged_requires_acceptance",
  "unaffected_requires_acceptance",
  "still_valid_requires_acceptance",
]);

function artifactQueueAction(status, canSynchronize, artifactExists = false) {
  if (!canSynchronize) return "Open";
  const value = String(status || "not_generated").toLowerCase();
  if (value === "not_generated" && !artifactExists) return "Generate";
  if (["blocked", "failed"].includes(value)) return "Retry update";
  return "Regenerate";
}

function ChangeQueue({
  summary,
  preview,
  latestChange,
  revisionHistory,
  synchronization,
  onOpenDestination,
  onSynchronizeArtifact,
  synchronizingArtifact,
  onResolvePropagation,
  resolvingPropagationNode,
}) {
  const candidateAffected = preview?.impact_analysis?.affected_artifacts || [];
  const graphAffected = synchronization?.displayArtifacts || synchronization?.affectedArtifacts || [];
  const affected = graphAffected.length ? graphAffected : candidateAffected;
  const hasPendingArtifactWork = summary.artifacts.some((artifact) =>
    artifact.id !== "architecture"
      && SYNCHRONIZABLE_ARTIFACT_STATUSES.has(String(artifact.status || "").toLowerCase()),
  );
  if (!preview && !latestChange && !hasPendingArtifactWork && !synchronization?.graph) return null;

  const renderArtifact = (artifact, index = 0, candidate = false) => {
    const rawId = String(artifact.artifactType || artifact.artifact_type || artifact.id || artifact.artifact || "artifact").toLowerCase();
    const artifactId = rawId.includes("schematic")
      ? "schematic"
      : rawId.includes("software") || rawId.includes("firmware")
        ? "software_workspace"
        : rawId.includes("prototype") || rawId.includes("cad") || rawId.includes("mechanical")
          ? "virtual_prototype"
          : rawId.includes("architecture") || rawId.includes("requirement") || rawId.includes("system_map")
            ? "architecture"
            : rawId;
    const target = artifact.section || (artifactId === "schematic"
      ? "connections"
      : artifactId === "software_workspace"
        ? "software_workspace"
        : artifactId === "virtual_prototype"
          ? "virtual_prototype"
          : artifactId === "architecture"
            ? "architecture"
            : artifactId === "bom"
              ? "bom"
              : artifactId === "build_plan"
                ? "build_plan"
                : artifactId === "test_plan" || artifactId === "flight_time_test"
                  ? "verification"
                  : "implementation");
    const status = String(artifact.status || "requires_review").toLowerCase();
    const resolution = String(artifact.resolution || "").toLowerCase();
    const nodeId = String(artifact.propagationNodeId || artifact.node_id || artifact.id || "");
    const pendingAcceptance = !candidate && (resolution === "pending_acceptance" || ACCEPTANCE_ARTIFACT_STATUSES.has(status));
    const canSynchronize = !candidate
      && !artifact.terminal
      && ["schematic", "software_workspace", "virtual_prototype"].includes(artifactId)
      && SYNCHRONIZABLE_ARTIFACT_STATUSES.has(status)
      && typeof onSynchronizeArtifact === "function";
    const canResolve = !candidate
      && !artifact.terminal
      && nodeId
      && typeof onResolvePropagation === "function";
    const isSynchronizing = synchronizingArtifact === artifactId;
    const isResolving = resolvingPropagationNode === nodeId;
    const artifactExists = artifact.exists === true;
    const label = artifact.label || String(artifact.artifact || "Artifact").replaceAll("_", " ");
    const detail = artifact.reason || (candidate ? "Affected by the proposed change." : "Open this propagation node.");
    const statusLabel = isSynchronizing ? "Regenerating" : isResolving ? "Recording" : undefined;

    const runPrimaryAction = () => {
      if (isSynchronizing || isResolving) return;
      if (pendingAcceptance && canResolve) {
        onResolvePropagation({ ...artifact, propagationNodeId: nodeId }, "accepted_unchanged");
        return;
      }
      if (canSynchronize) {
        onSynchronizeArtifact({ ...artifact, id: artifactId, label, section: target, status, reason: detail });
        return;
      }
      onOpenDestination(target);
    };

    return (
      <div
        key={`${nodeId || artifactId}-${index}`}
        className={`unified-propagation-row ${artifact.terminal ? "is-terminal" : "is-pending"}`}
      >
        <button
          type="button"
          className="unified-propagation-main"
          onClick={() => onOpenDestination(target)}
          aria-label={`Open ${label}`}
        >
          <span className="unified-propagation-branch" aria-hidden="true" />
          <span className="unified-propagation-copy">
            <strong>{label}</strong>
            <small>{detail}</small>
            {artifact.sourceRevision ? <em>Generated from Revision {artifact.sourceRevision}{artifact.targetRevision && artifact.sourceRevision !== artifact.targetRevision ? ` · target Revision ${artifact.targetRevision}` : ""}</em> : null}
          </span>
          <Status status={statusLabel ? "requires_review" : status}>{statusLabel}</Status>
        </button>
        <div className="unified-propagation-actions">
          <button
            type="button"
            className={pendingAcceptance || canSynchronize ? "primary" : ""}
            onClick={runPrimaryAction}
            disabled={isSynchronizing || isResolving}
          >
            {isSynchronizing ? <><RefreshCw size={13} className="spin" /> Regenerating…</>
              : isResolving ? <><RefreshCw size={13} className="spin" /> Recording…</>
                : pendingAcceptance ? <>Accept unchanged<CheckCircle2 size={13} /></>
                  : canSynchronize ? <>{artifactQueueAction(status, true, artifactExists)}<RefreshCw size={13} /></>
                    : <>Open<ArrowRight size={13} /></>}
          </button>
          {canResolve && !pendingAcceptance ? (
            <button
              type="button"
              className="secondary"
              onClick={() => onResolvePropagation({ ...artifact, propagationNodeId: nodeId }, "unresolved")}
              disabled={isSynchronizing || isResolving}
            >
              Mark unresolved
            </button>
          ) : null}
          {canResolve && pendingAcceptance ? (
            <button
              type="button"
              className="secondary"
              onClick={() => onResolvePropagation({ ...artifact, propagationNodeId: nodeId }, "unresolved")}
              disabled={isResolving}
            >
              Leave unresolved
            </button>
          ) : null}
        </div>
      </div>
    );
  };

  const allCurrent = Boolean(synchronization?.complete && synchronization?.allCurrent);
  const completeWithUnresolved = Boolean(synchronization?.complete && !synchronization?.allCurrent && synchronization?.unresolvedCount);
  const heading = preview
    ? "Proposed propagation graph"
    : allCurrent
      ? "Change propagation complete"
      : completeWithUnresolved
        ? "Propagation closed with unresolved items"
        : "Change propagation queue";
  const headingDetail = preview
    ? "Review the exact outputs this candidate revision would update, invalidate, or leave pending."
    : allCurrent
      ? `Every affected node for Revision ${synchronization.revision || summary.revision} was regenerated, recalculated, or explicitly accepted unchanged.`
      : completeWithUnresolved
        ? `${synchronization.unresolvedCount} affected node${synchronization.unresolvedCount === 1 ? " is" : "s are"} explicitly unresolved and remain visible in the revision record.`
        : `${synchronization.completedCount || 0} of ${synchronization.totalCount || affected.length} affected nodes have a recorded outcome.`;

  return (
    <section className={`unified-panel unified-change-queue ${allCurrent ? "is-complete" : ""} ${completeWithUnresolved ? "has-unresolved" : ""}`}>
      <header>
        <div><strong>{heading}</strong><span>{headingDetail}</span></div>
        {allCurrent ? <Status status="complete">Resolved</Status> : completeWithUnresolved ? <Status status="unresolved">Unresolved</Status> : null}
      </header>
      {synchronization?.rootNodes?.length ? (
        <div className="unified-propagation-roots" aria-label="Approved change roots">
          {synchronization.rootNodes.map((root, index) => (
            <div key={root.id || index}>
              <GitPullRequestArrow size={15} />
              <span><strong>{root.label || "Approved system change"}</strong><small>Committed to canonical Revision {synchronization.revision || summary.revision}</small></span>
              <Status status="applied">Changed</Status>
            </div>
          ))}
        </div>
      ) : null}
      {allCurrent ? (
        <div className="unified-change-complete-banner" role="status">
          <CheckCircle2 size={18} />
          <span><strong>Propagation resolved</strong><small>No affected artifact is silently treated as current; each node has an explicit terminal outcome.</small></span>
        </div>
      ) : completeWithUnresolved ? (
        <div className="unified-change-complete-banner is-unresolved" role="status">
          <AlertTriangle size={18} />
          <span><strong>Propagation accounted for, not all current</strong><small>Unresolved nodes remain amber and continue to appear in the revision and evidence trail.</small></span>
        </div>
      ) : null}
      <div className={`unified-artifact-table ${synchronization?.rootNodes?.length ? "is-propagation-tree" : ""}`}>
        {affected.length
          ? affected.map((artifact, index) => renderArtifact(artifact, index, Boolean(preview)))
          : summary.artifacts.map((artifact, index) => renderArtifact(artifact, index, false))}
      </div>
      {revisionHistory.length ? <div className="unified-revision-preview"><History size={15} /><span><strong>Latest recorded revision</strong><small>{revisionHistory[0].title}</small></span><Status status={revisionHistory[0].status}>{revisionHistory[0].revision ? `Rev ${revisionHistory[0].revision}` : revisionHistory[0].status}</Status></div> : null}
    </section>
  );
}

function Changes({ summary, preview, busy, error, latestChange, revisionHistory, synchronization, onStartChange, onWorkflowAction, onOpenDestination, onSynchronizeArtifact, synchronizingArtifact, onResolvePropagation, resolvingPropagationNode, pendingChange }) {
  return (
    <>
      <PageHeader
        eyebrow="Controlled engineering change"
        title="Changes"
        description="Interpret the request, approve a bounded canonical patch, then resolve every downstream dependency through regeneration, explicit acceptance, or a visible unresolved disposition."
        action={<button type="button" className="unified-primary-action" onClick={() => onStartChange?.("Describe the project change you want Maverick to analyze: ", "change")}><Plus size={15} /> New change</button>}
      />
      {preview ? (
        <div className="unified-change-layout">
          <div className="unified-change-preview-wrap">
            <SystemPatchPreview
              preview={preview}
              currentRevision={summary.revision}
              busy={busy}
              error={error}
              onApprove={() => onWorkflowAction?.("approve")}
              onReject={() => onWorkflowAction?.("reject")}
              onEdit={() => onWorkflowAction?.("edit")}
            />
          </div>
          <aside className="unified-change-guidance">
            <div className="unified-change-guidance-heading">
              <div><span>Candidate workflow</span><strong>Review before commit</strong></div>
              <em>1 of 5</em>
            </div>
            <p>The trusted baseline stays unchanged until you approve this impact preview.</p>
            <div className="unified-change-progress" aria-hidden="true"><span /></div>
            <ol>
              <li className="current"><strong>1</strong><div><b>Impact review</b><small>Inspect scope, assumptions, and blockers</small></div></li>
              <li><strong>2</strong><div><b>Architecture approval</b><small>Create the candidate revision</small></div></li>
              <li><strong>3</strong><div><b>Artifact updates</b><small>Apply only bounded patches</small></div></li>
              <li><strong>4</strong><div><b>Revalidation</b><small>Refresh findings and evidence</small></div></li>
              <li><strong>5</strong><div><b>Promotion</b><small>Establish the trusted baseline</small></div></li>
            </ol>
          </aside>
        </div>
      ) : (
        <section className="unified-empty-change">
          <span><GitPullRequestArrow size={24} /></span>
          <div><h2>No change awaiting approval</h2><p>Ask Maverick to change a requirement, replace a component, resolve a verification failure, or substitute an unavailable part. The trusted baseline remains unchanged until you approve the impact review.</p></div>
          <button type="button" className="unified-primary-action" onClick={() => onStartChange?.("Describe the project change you want Maverick to analyze: ", "change")}>Propose a change <ArrowRight size={15} /></button>
        </section>
      )}
      <ChangeQueue
        summary={summary}
        preview={preview}
        latestChange={latestChange}
        revisionHistory={revisionHistory}
        synchronization={synchronization}
        onOpenDestination={onOpenDestination}
        onSynchronizeArtifact={onSynchronizeArtifact}
        synchronizingArtifact={synchronizingArtifact}
        onResolvePropagation={onResolvePropagation}
        resolvingPropagationNode={resolvingPropagationNode}
      />
      <section className="unified-panel">
        <header><div><strong>Revision history</strong><span>Accepted, candidate, and superseded system states</span></div><button type="button" onClick={() => onOpenDestination("project_history")}>Open project library</button></header>
        <div className="unified-revision-list">
          {revisionHistory.length ? revisionHistory.slice(0, 10).map((revision) => <div key={revision.id}><GitBranch size={15} /><span><strong>{revision.title}</strong><small>{revision.createdAt || "Timestamp not recorded"}</small></span><Status status={revision.status}>{revision.revision ? `Revision ${revision.revision}` : revision.status}</Status></div>) : <div className="unified-inline-empty"><History size={19} /><span><strong>No recorded revision history</strong><small>The first approved system change will appear here.</small></span></div>}
        </div>
      </section>
    </>
  );
}

function ProjectSettings({ summary, projectContext, onOpenDestination, onProjectAction }) {
  if (!summary.linked) return <EmptyBaseline onOpenAssistant={() => onOpenDestination("chat")} onUploadProject={() => onOpenDestination("chat")} />;
  const rows = [
    ["Workspace ID", projectContext?.workspaceId || "Not available"],
    ["Trusted revision", `System Revision ${summary.revision}`],
    ["Schematic synchronization", projectContext?.schematicSyncStatus || "not generated"],
    ["Accepted requirements", String(summary.acceptedRequirementCount || summary.requirements.length)],
    ["Tracked artifacts", String(summary.artifacts.length)],
  ];
  return (
    <>
      <PageHeader eyebrow="Project administration" title="Project settings" description="Manage the active workspace and review the policies that keep conversational changes tied to one canonical engineering baseline." action={<button type="button" className="unified-secondary-action" onClick={() => onOpenDestination("overview")}>Back to Overview</button>} />
      <div className="unified-settings-layout">
        <section className="unified-panel">
          <header><div><strong>Project identity</strong><span>The active canonical workspace</span></div></header>
          <div className="unified-settings-list">{rows.map(([label, value]) => <div key={label}><span>{label}</span><strong>{String(value).replaceAll("_", " ")}</strong></div>)}</div>
          <div className="unified-settings-actions">
            <button type="button" onClick={() => onProjectAction?.("rename")}><Pencil size={15} /> Rename project</button>
            <button type="button" onClick={() => onOpenDestination("project_history")}><History size={15} /> Project library</button>
            <button type="button" onClick={() => onProjectAction?.("delink")}><Unlink size={15} /> Delink chat</button>
          </div>
        </section>
        <section className="unified-panel">
          <header><div><strong>Trust policy</strong><span>How Maverick prevents conversational edits from silently becoming engineering truth</span></div></header>
          <div className="unified-policy-list">
            <div><Network size={18} /><span><strong>One canonical system model</strong><small>Requirements, interfaces, components, revisions, and verification remain connected.</small></span></div>
            <div><GitPullRequestArrow size={18} /><span><strong>Proposal before mutation</strong><small>Changes produce impact review and bounded patches before they are authoritative.</small></span></div>
            <div><ClipboardCheck size={18} /><span><strong>Revision-aware evidence</strong><small>Evidence freshness is evaluated against the exact system and physical prototype tested.</small></span></div>
          </div>
        </section>
      </div>
      <section className="unified-danger-zone">
        <div><Trash2 size={18} /><span><strong>Delete project</strong><small>Remove the saved architecture, schematic, firmware, and prototype workspace. The linked conversation is preserved as a normal chat.</small></span></div>
        <button type="button" onClick={() => onProjectAction?.("delete")}>Delete project</button>
      </section>
    </>
  );
}

export default function UnifiedProjectWorkspace({
  view = "overview",
  projectContext,
  latestChange,
  workflowState,
  onOpenDestination,
  onOpenAssistant,
  onCreateProject,
  onStartChange,
  onChangeRequirement,
  onWorkflowAction,
  onProjectAction,
  onSynchronizeArtifact,
  synchronizingArtifact = "",
  onResolvePropagation,
  resolvingPropagationNode = "",
}) {
  const summary = useMemo(() => summarizeProjectWorkspace(projectContext || {}), [projectContext]);
  const architecture = projectContext?.architecture || {};
  const interfaces = useMemo(() => collectProjectInterfaces(architecture), [architecture]);
  const components = useMemo(() => collectProjectComponents(architecture), [architecture]);
  const assumptions = useMemo(() => collectProjectAssumptions(architecture), [architecture]);
  const risks = useMemo(() => collectProjectRisks(architecture), [architecture]);
  const issues = useMemo(() => collectValidationIssues(projectContext || {}), [projectContext]);
  const buildSteps = useMemo(() => collectBuildSteps(architecture), [architecture]);
  const pendingChange = Boolean(workflowState?.systemPatchPreview);
  const synchronization = useMemo(
    () => summarizeChangeSynchronization(summary, latestChange, workflowState?.systemPatchPreview || null),
    [summary, latestChange, workflowState?.systemPatchPreview],
  );
  const effectiveLatestChange = useMemo(() => latestChange
    ? {
        ...latestChange,
        status: synchronization.allCurrent
          ? "complete"
          : synchronization.complete
            ? "resolved_with_unresolved"
            : (latestChange.status || "propagating"),
      }
    : null, [latestChange, synchronization.allCurrent, synchronization.complete]);
  const revisionHistory = useMemo(() => collectRevisionHistory(architecture, effectiveLatestChange), [architecture, effectiveLatestChange]);

  useEffect(() => {
    if (!summary.linked && view !== "overview" && view !== "project_settings") onOpenDestination?.("overview");
  }, [summary.linked, view, onOpenDestination]);

  if (view === "overview") return <Overview summary={summary} projectContext={projectContext} architecture={architecture} components={components} buildSteps={buildSteps} issues={issues} revisionHistory={revisionHistory} onOpenDestination={onOpenDestination} onOpenAssistant={onOpenAssistant} onCreateProject={onCreateProject} onStartChange={onStartChange} onProjectAction={onProjectAction} latestChange={effectiveLatestChange} pendingChange={pendingChange} />;
  if (!summary.linked) return <EmptyBaseline onOpenAssistant={onOpenAssistant} onUploadProject={() => onStartChange?.("Attach or upload the existing project files you want Maverick to import, then describe which artifacts are authoritative.", "ask")} />;
  if (view === "requirements") return <Requirements summary={summary} assumptions={assumptions} risks={risks} interfaces={interfaces} onChangeRequirement={onChangeRequirement} onStartChange={onStartChange} onOpenAssistant={onOpenAssistant} pendingChange={pendingChange} />;
  if (view === "system_design") return <SystemDesign summary={summary} interfaces={interfaces} components={components} onOpenDestination={onOpenDestination} onStartChange={onStartChange} pendingChange={pendingChange} />;
  if (view === "implementation") return <Implementation summary={summary} buildSteps={buildSteps} onOpenDestination={onOpenDestination} pendingChange={pendingChange} />;
  if (view === "verification") return <Verification summary={summary} issues={issues} onOpenDestination={onOpenDestination} onStartChange={onStartChange} pendingChange={pendingChange} />;
  if (view === "changes") return <Changes summary={summary} preview={workflowState?.systemPatchPreview || null} busy={Boolean(workflowState?.systemPatchBusy)} error={workflowState?.systemPatchError || ""} latestChange={effectiveLatestChange} revisionHistory={revisionHistory} synchronization={synchronization} onStartChange={onStartChange} onWorkflowAction={onWorkflowAction} onOpenDestination={onOpenDestination} onSynchronizeArtifact={onSynchronizeArtifact} synchronizingArtifact={synchronizingArtifact} onResolvePropagation={onResolvePropagation} resolvingPropagationNode={resolvingPropagationNode} pendingChange={pendingChange} />;
  if (view === "project_settings") return <ProjectSettings summary={summary} projectContext={projectContext} onOpenDestination={onOpenDestination} onProjectAction={onProjectAction} />;
  return <Overview summary={summary} projectContext={projectContext} architecture={architecture} components={components} buildSteps={buildSteps} issues={issues} revisionHistory={revisionHistory} onOpenDestination={onOpenDestination} onOpenAssistant={onOpenAssistant} onCreateProject={onCreateProject} onStartChange={onStartChange} latestChange={effectiveLatestChange} pendingChange={pendingChange} />;
}
