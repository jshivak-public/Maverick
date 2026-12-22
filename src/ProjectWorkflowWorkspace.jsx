import { useMemo } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Box,
  CheckCircle2,
  ChevronRight,
  CircuitBoard,
  ClipboardCheck,
  Code2,
  Cpu,
  FileCheck2,
  FileText,
  GitCommitHorizontal,
  GitPullRequestArrow,
  Network,
  Plus,
  RefreshCw,
  Settings,
  ShieldCheck,
  Sparkles,
  Target,
  XCircle,
} from "lucide-react";
import SystemPatchPreview from "./SystemPatchPreview.jsx";
import {
  projectArtifactStatusLabel,
  summarizeProjectWorkspace,
} from "./projectWorkspace.js";
import { EVIDENCE_STATE_META, evidenceSourceLabel } from "./evidenceModel.js";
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

/*
 * The workspace deliberately follows Maverick's differentiating loop rather
 * than exposing every underlying data type as a separate destination:
 *
 *   Intent -> System -> Update -> Verify
 *
 * Chat remains the command surface. Architecture/artifacts are reviewed under
 * System, implementation work and revision control live under Update, and all
 * findings/evidence live under Verify. This avoids the previous repetition
 * between Overview, Implement, Artifacts, Issues, and Changes.
 */
const VIEW_META = Object.freeze({
  intent: {
    eyebrow: "Product contract",
    title: "Intent",
    description: "Define what the product must do, what is assumed, and what could invalidate the design.",
  },
  system: {
    eyebrow: "Accepted system",
    title: "System",
    description: "Trace requirements into architecture, interfaces, and the artifacts generated from the trusted baseline.",
  },
  update: {
    eyebrow: "Controlled change",
    title: "Update",
    description: "Analyze impact, approve a bounded system change, and synchronize only the affected implementation work.",
  },
  verify: {
    eyebrow: "Live trust state",
    title: "Verify",
    description: "See what passes, what is blocked, what became stale, and what still needs physical evidence.",
  },
  settings: {
    eyebrow: "Project identity",
    title: "Project settings",
    description: "Review the active workspace, trusted revision, physical build linkage, and synchronization context.",
  },
});

function statusTone(status) {
  const value = String(status || "").toLowerCase();
  if (["current", "accepted", "verified", "synced", "passed", "healthy", "implemented", "complete", "updated", "applied", "recalculated", "regenerated", "accepted_unchanged", "unaffected", "deterministically_checked", "simulation_verified", "test_verified"].includes(value)) return "good";
  if (["failed", "error", "critical", "blocker", "blocking", "high", "conflicting_evidence"].includes(value)) return "danger";
  if (["stale", "requires_review", "requires_regeneration", "out_of_date", "warning", "warn", "proposed", "draft", "candidate", "blocked", "invalidated", "substitution_required", "unchanged_requires_acceptance", "unaffected_requires_acceptance", "unresolved", "requires_confirmation"].includes(value)) return "warning";
  if (value === "document_supported") return "info";
  return "neutral";
}

function StatusPill({ status, children }) {
  return (
    <span className={`project-flow-status tone-${statusTone(status)}`}>
      {children || String(status || "Unknown").replaceAll("_", " ")}
    </span>
  );
}

function PageHeader({ view, action = null }) {
  const meta = VIEW_META[view] || VIEW_META.intent;
  return (
    <header className="project-flow-page-header">
      <div>
        <span>{meta.eyebrow}</span>
        <h1>{meta.title}</h1>
        <p>{meta.description}</p>
      </div>
      {action}
    </header>
  );
}

function Section({ title, subtitle, action = null, children, className = "" }) {
  return (
    <section className={`project-flow-section ${className}`.trim()}>
      <header>
        <div>
          <strong>{title}</strong>
          {subtitle ? <span>{subtitle}</span> : null}
        </div>
        {action}
      </header>
      {children}
    </section>
  );
}

function EmptyState({ title, description, actionLabel, onAction }) {
  return (
    <div className="project-flow-empty">
      <Sparkles size={18} />
      <div>
        <strong>{title}</strong>
        <p>{description}</p>
      </div>
      {actionLabel ? <button type="button" onClick={onAction}>{actionLabel}</button> : null}
    </div>
  );
}

function EvidenceRows({ claims }) {
  const visible = Array.isArray(claims) ? claims.slice(0, 10) : [];
  if (!visible.length) {
    return <EmptyState title="No claim-level evidence yet" description="Evidence will distinguish proposals, document support, deterministic analysis, simulation, and physical tests." />;
  }
  return (
    <div className="project-flow-evidence-list">
      {visible.map((claim) => {
        const meta = EVIDENCE_STATE_META[claim.authorityState] || EVIDENCE_STATE_META.proposed;
        return (
          <div key={claim.id} className={`tone-${statusTone(claim.authorityState)}`}>
            <ClipboardCheck size={16} />
            <span><strong>{claim.claim}</strong><small>{evidenceSourceLabel(claim)} · {claim.confidenceLevel} confidence</small></span>
            <StatusPill status={claim.authorityState}>{meta.label}</StatusPill>
          </div>
        );
      })}
    </div>
  );
}

function WorkflowCard({ icon: Icon, title, description, status, badge, onClick }) {
  const content = (
    <>
      <span className="project-flow-card-icon"><Icon size={18} /></span>
      <span className="project-flow-card-copy">
        <strong>{title}</strong>
        <small>{description}</small>
      </span>
      {status || badge ? (
        <StatusPill status={status || "neutral"}>{badge || projectArtifactStatusLabel(status)}</StatusPill>
      ) : null}
      {onClick ? <ChevronRight size={15} /> : null}
    </>
  );

  return onClick ? (
    <button type="button" className="project-flow-card" onClick={onClick}>{content}</button>
  ) : (
    <div className="project-flow-card">{content}</div>
  );
}

function RequirementList({ summary, onChangeRequirement, onStartChange }) {
  if (!summary.requirements.length) {
    return (
      <EmptyState
        title="No typed requirements yet"
        description="Ask Maverick to extract a product contract from the current chat and uploaded project evidence. Nothing is accepted until you review it."
        actionLabel="Extract requirements"
        onAction={() => onStartChange?.("Review the current project and propose the missing requirements without changing the accepted baseline.", "ask")}
      />
    );
  }

  return (
    <div className="project-flow-list">
      {summary.requirements.map((requirement) => (
        <div className="project-flow-list-row" key={requirement.id}>
          <StatusPill status={requirement.status}>{requirement.status}</StatusPill>
          <div>
            <strong>{requirement.text}</strong>
            <small>
              {requirement.priority ? `${requirement.priority} priority` : "Priority not set"}
              {requirement.verificationMethod ? ` · ${requirement.verificationMethod}` : " · Verification method not set"}
            </small>
          </div>
          <button type="button" onClick={() => onChangeRequirement?.(requirement)}>Change</button>
        </div>
      ))}
    </div>
  );
}

function ArtifactCards({ summary, onOpenSection, includeArchitecture = true }) {
  const artifacts = includeArchitecture
    ? summary.artifacts
    : summary.artifacts.filter((artifact) => artifact.id !== "architecture");

  return (
    <div className="project-flow-card-grid">
      {artifacts.map((artifact) => {
        const Icon = artifact.id === "architecture"
          ? Network
          : artifact.id === "schematic"
            ? CircuitBoard
            : artifact.id === "software_workspace"
              ? Code2
              : Box;
        return (
          <WorkflowCard
            key={artifact.id}
            icon={Icon}
            title={artifact.label}
            description={artifact.reason}
            status={artifact.status}
            onClick={() => onOpenSection?.(artifact.section)}
          />
        );
      })}
    </div>
  );
}

function IntentView({ summary, assumptions, risks, onChangeRequirement, onStartChange }) {
  return (
    <>
      <PageHeader
        view="intent"
        action={(
          <button type="button" className="project-flow-primary" onClick={() => onStartChange?.("Add a new project requirement: ", "change")}>
            <Plus size={15} /> Add requirement
          </button>
        )}
      />

      <div className="project-flow-metric-grid">
        <div><span>Accepted requirements</span><strong>{summary.acceptedRequirementCount}</strong></div>
        <div><span>Proposed requirements</span><strong>{summary.proposedRequirementCount}</strong></div>
        <div><span>Explicit assumptions</span><strong>{assumptions.length}</strong></div>
        <div><span>Known risks</span><strong>{risks.length}</strong></div>
      </div>

      <Section title="Product contract" subtitle="Requirements can be discovered or revised at any point; every accepted change is impact-checked">
        <RequirementList summary={summary} onChangeRequirement={onChangeRequirement} onStartChange={onStartChange} />
      </Section>

      <div className="project-flow-two-column">
        <Section title="Assumptions" subtitle="Inputs Maverick used because the project did not state them explicitly">
          {assumptions.length ? (
            <div className="project-flow-compact-list">
              {assumptions.map((item) => (
                <div key={item.id}>
                  <Target size={16} />
                  <span><strong>{item.text}</strong><small>{item.rationale || item.source || "Dependency and owner not recorded"}</small></span>
                  <StatusPill status={item.status}>{item.status}</StatusPill>
                </div>
              ))}
            </div>
          ) : (
            <EmptyState
              title="No explicit assumptions recorded"
              description="Ask Maverick to surface inferred values before they become hidden design dependencies."
              actionLabel="Find assumptions"
              onAction={() => onStartChange?.("Identify every material assumption in the current project, show what depends on it, and do not change the accepted baseline.", "ask")}
            />
          )}
        </Section>

        <Section title="Risks" subtitle="Conditions that could invalidate the current architecture or build plan">
          {risks.length ? (
            <div className="project-flow-compact-list">
              {risks.map((item) => (
                <div key={item.id}>
                  <AlertTriangle size={16} />
                  <span><strong>{item.text}</strong><small>{item.rationale || item.owner || "Mitigation and detection method not recorded"}</small></span>
                  <StatusPill status={item.status}>{item.status}</StatusPill>
                </div>
              ))}
            </div>
          ) : (
            <EmptyState
              title="No structured risks recorded"
              description="Maverick can review the accepted requirements and interfaces for the highest-value integration risks."
              actionLabel="Review risks"
              onAction={() => onStartChange?.("Identify the highest-risk project assumptions and integration failures. Do not mutate the baseline.", "ask")}
            />
          )}
        </Section>
      </div>
    </>
  );
}

function SystemView({ summary, interfaces, components, onOpenSection, onStartChange }) {
  return (
    <>
      <PageHeader
        view="system"
        action={(
          <button type="button" className="project-flow-secondary" onClick={() => onOpenSection?.("architecture")}>
            <Network size={15} /> Open architecture
          </button>
        )}
      />

      <div className="project-flow-baseline-strip">
        <div><span>Trusted baseline</span><strong>System Revision {summary.revision}</strong></div>
        <ArrowRight size={18} />
        <div><span>Traceability</span><strong>{summary.acceptedRequirementCount} requirements · {interfaces.length} interfaces</strong></div>
        <StatusPill status={summary.health}>{summary.health === "healthy" ? "Coherent" : summary.health}</StatusPill>
      </div>

      <Section title="System trace" subtitle="Maverick's value is the maintained connection between intent and implementation">
        <div className="project-flow-trace" aria-label="Intent to verification trace">
          <span><Target size={16} /><strong>Intent</strong><small>{summary.requirements.length} requirements</small></span>
          <ArrowRight size={15} />
          <span><Network size={16} /><strong>Architecture</strong><small>{components.length} components</small></span>
          <ArrowRight size={15} />
          <span><CircuitBoard size={16} /><strong>Artifacts</strong><small>{summary.currentArtifactCount}/{summary.artifacts.length} current</small></span>
          <ArrowRight size={15} />
          <span><ShieldCheck size={16} /><strong>Evidence</strong><small>{summary.blockers ? `${summary.blockers} blockers` : "Ready for review"}</small></span>
        </div>
      </Section>

      <Section title="Architecture and projections" subtitle="Every view below is derived from the same accepted system model">
        <ArtifactCards summary={summary} onOpenSection={onOpenSection} />
      </Section>

      <Section
        title="Interface contracts"
        subtitle="Cross-domain boundaries where electrical, firmware, and physical assumptions must agree"
        action={<button type="button" onClick={() => onStartChange?.("Review the current interface contracts and identify missing voltage, protocol, direction, pin, timing, or verification fields.", "ask")}>Audit interfaces</button>}
      >
        {interfaces.length ? (
          <div className="project-flow-table">
            <div className="project-flow-table-head"><span>Interface</span><span>Endpoints</span><span>Type</span><span>Status</span></div>
            {interfaces.slice(0, 20).map((item) => (
              <div className="project-flow-table-row" key={item.id}>
                <strong>{item.label}</strong>
                <span>{[item.source, item.destination].filter(Boolean).join(" → ") || "Endpoints not mapped"}</span>
                <span>{item.type}{item.voltage ? ` · ${item.voltage}` : ""}</span>
                <StatusPill status={item.status}>{item.status}</StatusPill>
              </div>
            ))}
          </div>
        ) : (
          <EmptyState
            title="No interface contracts found"
            description="Open Architecture to define component relationships, protocols, voltage domains, and pins."
            actionLabel="Open architecture"
            onAction={() => onOpenSection?.("architecture")}
          />
        )}
      </Section>
    </>
  );
}

function ChangePipeline({ preview, latestChange, synchronization }) {
  const stage = preview ? 2 : latestChange ? (synchronization?.complete ? 5 : 3) : 1;
  const stages = [
    ["Request", "Capture engineering intent"],
    ["Impact", "Trace cross-domain effects"],
    ["Propagate", "Resolve each affected dependency"],
    ["Trust", "Revalidate and promote"],
  ];
  return (
    <div className="project-flow-change-pipeline" aria-label="Controlled change workflow">
      {stages.map(([title, description], index) => {
        const number = index + 1;
        return (
          <div key={title} className={number === stage ? "is-current" : number < stage ? "is-complete" : ""}>
            <span>{number < stage ? <CheckCircle2 size={14} /> : number}</span>
            <strong>{title}</strong>
            <small>{description}</small>
          </div>
        );
      })}
    </div>
  );
}

function PropagationGraphList({ synchronization, onOpenSection }) {
  const roots = synchronization?.rootNodes || [];
  const nodes = synchronization?.displayArtifacts || synchronization?.affectedArtifacts || [];
  if (!nodes.length) return null;
  return (
    <div className="project-flow-propagation-graph">
      {roots.map((root, index) => (
        <div className="project-flow-propagation-root" key={root.id || index}>
          <GitPullRequestArrow size={15} />
          <span><strong>{root.label || "Approved system change"}</strong><small>Committed to canonical Revision {synchronization.revision}</small></span>
          <StatusPill status="applied">Changed</StatusPill>
        </div>
      ))}
      <div className="project-flow-propagation-children">
        {nodes.map((node, index) => (
          <button type="button" key={node.propagationNodeId || `${node.id}-${index}`} onClick={() => onOpenSection?.(node.section || "changes")}>
            <span><strong>{node.label}</strong><small>{node.reason || "No propagation reason recorded."}</small></span>
            <StatusPill status={node.status}>{projectArtifactStatusLabel(node.status)}</StatusPill>
            <ArrowRight size={13} />
          </button>
        ))}
      </div>
    </div>
  );
}

function UpdateView({ summary, preview, latestChange, revisionHistory, buildSteps, synchronization, busy, error, onApprove, onReject, onEdit, onStartChange, onOpenSection }) {
  return (
    <>
      <PageHeader
        view="update"
        action={(
          <button type="button" className="project-flow-primary" onClick={() => onStartChange?.()}>
            <Plus size={15} /> Propose change
          </button>
        )}
      />

      <ChangePipeline preview={preview} latestChange={latestChange} synchronization={synchronization} />

      <div className="project-flow-baseline-strip">
        <div><span>Trusted baseline</span><strong>System Revision {summary.revision}</strong></div>
        <ArrowRight size={18} />
        <div><span>Candidate state</span><strong>{preview ? "Impact review pending" : latestChange ? `Revision ${latestChange.design_revision_after || summary.revision}` : "No candidate"}</strong></div>
        <StatusPill status={preview ? "warning" : synchronization?.allCurrent ? "complete" : synchronization?.complete ? "unresolved" : latestChange ? "candidate" : "current"}>
          {preview ? "Approval required" : synchronization?.allCurrent ? "Resolved" : synchronization?.complete ? "Unresolved" : latestChange ? "Propagation" : "Current"}
        </StatusPill>
      </div>

      {preview ? (
        <Section title="Cross-domain impact review" subtitle="The trusted project has not been mutated">
          <div className="project-flow-change-navigation">
            <button type="button" onClick={() => onOpenSection?.("architecture")}><Network size={15} /> Open current architecture</button>
            <span>Approve only when the candidate system matches the engineering intent.</span>
          </div>
          <SystemPatchPreview
            preview={preview}
            currentRevision={summary.revision}
            busy={busy}
            error={error}
            onApprove={onApprove}
            onReject={onReject}
            onEdit={onEdit}
          />
        </Section>
      ) : (
        <Section title="No pending impact review" subtitle="Start from a requirement, component, interface, failed test, or uploaded project artifact">
          <EmptyState
            title="The trusted baseline is unchanged"
            description="Describe a change in Chat. Maverick will interpret it, trace the impact, and prepare a bounded system patch before changing anything."
            actionLabel="Describe a change"
            onAction={onStartChange}
          />
        </Section>
      )}

      {latestChange ? (
        <Section
          title={synchronization?.allCurrent ? "Propagation resolved" : synchronization?.complete ? "Propagation closed with unresolved items" : "Canonical revision committed"}
          subtitle={synchronization?.allCurrent
            ? `Every affected node for Revision ${synchronization.revision || summary.revision} has an explicit current or accepted-unchanged outcome.`
            : synchronization?.complete
              ? `Revision ${synchronization.revision || summary.revision} is accounted for, but unresolved nodes are not current.`
              : "Architecture is authoritative; downstream outputs remain explicit until each dependency is resolved."}
        >
          <div className="project-flow-latest-change">
            {synchronization?.allCurrent ? <CheckCircle2 size={18} /> : <GitPullRequestArrow size={18} />}
            <div>
              <strong>{latestChange.message || "Approved canonical system change applied"}</strong>
              <small>{synchronization?.allCurrent
                ? "Every affected output was regenerated, recalculated, or explicitly accepted unchanged."
                : synchronization?.complete
                  ? `${synchronization.unresolvedCount || 0} affected node${synchronization.unresolvedCount === 1 ? " remains" : "s remain"} unresolved in the revision record.`
                  : "Review each graph node; no bundle-level status implies that all generated artifacts are current."}</small>
            </div>
            <button type="button" onClick={() => onOpenSection?.("changes")}>Review propagation <ArrowRight size={13} /></button>
          </div>
        </Section>
      ) : null}

      <Section
        title={synchronization?.allCurrent ? "Propagation complete" : synchronization?.complete ? "Propagation accounted for" : "Propagation dependency graph"}
        subtitle={synchronization?.allCurrent
          ? "Every affected node has an explicit terminal resolution and no unresolved work remains."
          : synchronization?.complete
            ? "Unresolved nodes remain visible and are not represented as current."
            : "Each affected artifact and engineering metric keeps its own status; unrelated work remains untouched."}
      >
        {(synchronization?.displayArtifacts || synchronization?.affectedArtifacts)?.length
          ? <PropagationGraphList synchronization={synchronization} onOpenSection={onOpenSection} />
          : <ArtifactCards summary={summary} onOpenSection={onOpenSection} includeArchitecture={false} />}
      </Section>

      <div className="project-flow-two-column is-implementation">
        <Section title="Build sequence" subtitle="Risk-ordered work derived from the accepted system">
          {buildSteps.length ? (
            <ol className="project-flow-step-list">
              {buildSteps.slice(0, 10).map((item, index) => (
                <li key={item.id}>
                  <span>{index + 1}</span>
                  <div><strong>{item.title}</strong><small>{item.owner ? `Owner: ${item.owner}` : item.dependency ? `Depends on ${item.dependency}` : "Owner and definition of done not set"}</small></div>
                  <StatusPill status={item.status}>{item.status}</StatusPill>
                </li>
              ))}
            </ol>
          ) : (
            <EmptyState
              title="No structured build plan found"
              description="Maverick can derive a vertical-slice bring-up sequence without changing the architecture."
              actionLabel="Draft build plan"
              onAction={() => onStartChange?.("Create a risk-ordered build and bring-up plan for the accepted system without changing the architecture.", "ask")}
            />
          )}
        </Section>

        <Section title="Revision history" subtitle="Accepted and candidate changes remain traceable">
          {revisionHistory.length ? (
            <div className="project-flow-revision-list">
              {revisionHistory.slice(0, 10).map((revision) => (
                <div key={revision.id}>
                  <GitCommitHorizontal size={16} />
                  <span><strong>{revision.title}</strong><small>{revision.revision ? `System Revision ${revision.revision}` : "Revision number unavailable"}{revision.createdAt ? ` · ${revision.createdAt}` : ""}</small></span>
                  <StatusPill status={revision.status}>{revision.status}</StatusPill>
                </div>
              ))}
            </div>
          ) : (
            <EmptyState title="No revision history exposed yet" description="Approved changes will appear here without erasing the previous trusted baseline." />
          )}
        </Section>
      </div>
    </>
  );
}

function VerifyView({ summary, issues, preview, onViewChange, onOpenSection, onStartChange }) {
  const verificationRequirements = summary.requirements.filter((item) => item.verificationMethod);
  const staleArtifacts = summary.artifacts.filter((item) => ["stale", "out_of_date", "requires_review", "requires_regeneration", "blocked", "failed"].includes(item.status));

  return (
    <>
      <PageHeader
        view="verify"
        action={(
          <button type="button" className="project-flow-secondary" onClick={() => onStartChange?.("Review the current validation results and propose the safest diagnostic and re-verification sequence. Do not mutate the baseline.", "ask")}>
            <RefreshCw size={15} /> Review with Maverick
          </button>
        )}
      />

      <div className="project-flow-metric-grid">
        <div><span>Blocking findings</span><strong>{summary.blockers}</strong></div>
        <div><span>Recorded findings</span><strong>{issues.length}</strong></div>
        <div><span>Verification coverage</span><strong>{verificationRequirements.length}/{summary.requirements.length}</strong></div>
        <div><span>Evidence claims</span><strong>{summary.evidenceSummary?.total || 0}</strong></div>
      </div>

      {preview ? (
        <button type="button" className="project-flow-attention-banner" onClick={() => onViewChange?.("update")}>
          <GitPullRequestArrow size={17} />
          <span><strong>System change awaiting approval</strong><small>Validation remains attached to the trusted baseline until the candidate is accepted.</small></span>
          Review update <ArrowRight size={14} />
        </button>
      ) : null}

      <Section title="Live analysis" subtitle="Deterministic validation and cross-artifact consistency findings for the accepted revision">
        {issues.length ? (
          <div className="project-flow-issue-list">
            {issues.map((issue) => (
              <div key={issue.id} className={`severity-${statusTone(issue.severity)}`}>
                {statusTone(issue.severity) === "danger" ? <XCircle size={17} /> : <AlertTriangle size={17} />}
                <span><strong>{issue.title}</strong><small>{issue.domain}{issue.resolution ? ` · ${issue.resolution}` : ""}</small></span>
                <StatusPill status={issue.severity}>{issue.severity}</StatusPill>
              </div>
            ))}
          </div>
        ) : (
          <EmptyState
            title="No structured validation findings"
            description="Open Architecture to run the full validator and auditor against the accepted system."
            actionLabel="Open validation"
            onAction={() => onOpenSection?.("architecture")}
          />
        )}
      </Section>

      <Section title="Claim-level evidence" subtitle="A model proposal, a document conclusion, deterministic analysis, simulation, and physical testing never share the same authority">
        <EvidenceRows claims={summary.evidenceClaims} />
      </Section>

      <div className="project-flow-two-column">
        <Section title="Proof obligations" subtitle="Every accepted requirement needs an explicit way to prove it">
          {verificationRequirements.length ? (
            <div className="project-flow-compact-list">
              {verificationRequirements.map((item) => (
                <div key={item.id}>
                  <FileCheck2 size={16} />
                  <span><strong>{item.text}</strong><small>{item.verificationMethod}</small></span>
                  <StatusPill status={item.status}>{item.status}</StatusPill>
                </div>
              ))}
            </div>
          ) : (
            <EmptyState
              title="Verification methods are missing"
              description="Define how each accepted requirement will be proven before the build is treated as trusted."
              actionLabel="Draft proof methods"
              onAction={() => onStartChange?.("Draft a verification method and acceptance criteria for every accepted requirement. Do not mark anything verified.", "ask")}
            />
          )}
        </Section>

        <Section title="Re-verification queue" subtitle="Design changes do not erase old evidence; they mark when it stopped applying">
          {staleArtifacts.length ? (
            <div className="project-flow-compact-list">
              {staleArtifacts.map((artifact) => (
                <button type="button" key={artifact.id} onClick={() => onOpenSection?.(artifact.section)}>
                  <AlertTriangle size={16} />
                  <span><strong>{artifact.label}</strong><small>{artifact.reason}</small></span>
                  <StatusPill status={artifact.status}>{projectArtifactStatusLabel(artifact.status)}</StatusPill>
                </button>
              ))}
            </div>
          ) : (
            <EmptyState title="No stale project projections" description="Every tracked artifact is aligned with the accepted baseline." />
          )}
        </Section>
      </div>
    </>
  );
}

function SettingsView({ summary, projectContext, onOpenSection }) {
  const rows = [
    ["Workspace ID", projectContext?.workspaceId || "Not available"],
    ["Project title", summary.title],
    ["Trusted revision", `System Revision ${summary.revision}`],
    ["Schematic sync", projectContext?.schematicSyncStatus || "not generated"],
    ["Physical build", projectContext?.prototypeName || projectContext?.virtualPrototype?.prototype_name || "No prototype record selected"],
    ["Accepted requirements", String(summary.acceptedRequirementCount || summary.requirements.length)],
  ];

  return (
    <>
      <PageHeader view="settings" />
      <Section title="Project context" subtitle="The Chat workflow reads the active canonical workspace; it does not create a second source of truth">
        <div className="project-flow-settings-list">
          {rows.map(([label, value]) => (
            <div key={label}><span>{label}</span><strong>{String(value).replaceAll("_", " ")}</strong></div>
          ))}
        </div>
      </Section>
      <Section title="Trust policy" subtitle="The rules that keep conversational changes safe">
        <div className="project-flow-policy-grid">
          <div><Network size={18} /><strong>One system model</strong><p>Requirements, interfaces, components, revisions, and verification remain owned by the canonical backend model.</p></div>
          <div><GitPullRequestArrow size={18} /><strong>Proposal before mutation</strong><p>Changes produce an impact review and bounded patch before they become authoritative.</p></div>
          <div><ClipboardCheck size={18} /><strong>Revision-aware evidence</strong><p>Artifact and evidence freshness is evaluated against the system revision that produced it.</p></div>
        </div>
        <button type="button" className="project-flow-secondary project-flow-open-architecture" onClick={() => onOpenSection?.("architecture")}>
          <Network size={15} /> Open canonical architecture
        </button>
      </Section>
    </>
  );
}

function UnlinkedWorkflowView({ view, onViewChange }) {
  const meta = VIEW_META[view] || VIEW_META.intent;
  return (
    <div className="project-flow-workspace is-unlinked" data-project-workflow-view={view}>
      <PageHeader view={view} />
      <section className="project-flow-section project-flow-unlinked-state">
        <div className="project-flow-unlinked-icon"><Sparkles size={22} /></div>
        <div>
          <strong>No project baseline yet</strong>
          <p>Describe an idea or upload an existing project in Chat. Once you approve the imported baseline, {meta.title.toLowerCase()} will populate from the canonical project state.</p>
        </div>
        <button type="button" className="project-flow-primary" onClick={() => onViewChange?.("conversation")}>Open Maverick Chat</button>
      </section>
      <div className="project-flow-change-pipeline is-onboarding">
        <div className="is-current"><span>1</span><strong>Chat</strong><small>Describe or import</small></div>
        <div><span>2</span><strong>Intent</strong><small>Review requirements</small></div>
        <div><span>3</span><strong>System</strong><small>Approve architecture</small></div>
        <div><span>4</span><strong>Update</strong><small>Synchronize artifacts</small></div>
      </div>
    </div>
  );
}

export default function ProjectWorkflowWorkspace({
  view = "intent",
  projectContext,
  latestChange = null,
  systemPatchPreview = null,
  systemPatchBusy = false,
  systemPatchError = "",
  onViewChange,
  onOpenSection,
  onChangeRequirement,
  onStartChange,
  onApproveSystemPatch,
  onRejectSystemPatch,
  onEditSystemPatch,
}) {
  const summary = useMemo(() => summarizeProjectWorkspace(projectContext || {}), [projectContext]);
  const architecture = projectContext?.architecture || {};
  const assumptions = useMemo(() => collectProjectAssumptions(architecture), [architecture]);
  const risks = useMemo(() => collectProjectRisks(architecture), [architecture]);
  const interfaces = useMemo(() => collectProjectInterfaces(architecture), [architecture]);
  const components = useMemo(() => collectProjectComponents(architecture), [architecture]);
  const buildSteps = useMemo(() => collectBuildSteps(architecture), [architecture]);
  const issues = useMemo(() => collectValidationIssues(projectContext || {}), [projectContext]);
  const synchronization = useMemo(
    () => summarizeChangeSynchronization(summary, latestChange, systemPatchPreview),
    [summary, latestChange, systemPatchPreview],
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

  if (!summary.linked) {
    return <UnlinkedWorkflowView view={view} onViewChange={onViewChange} />;
  }

  return (
    <div className="project-flow-workspace" data-project-workflow-view={view}>
      {view === "intent" ? (
        <IntentView summary={summary} assumptions={assumptions} risks={risks} onChangeRequirement={onChangeRequirement} onStartChange={onStartChange} />
      ) : null}
      {view === "system" ? (
        <SystemView summary={summary} interfaces={interfaces} components={components} onOpenSection={onOpenSection} onStartChange={onStartChange} />
      ) : null}
      {view === "update" ? (
        <UpdateView
          summary={summary}
          preview={systemPatchPreview}
          latestChange={effectiveLatestChange}
          revisionHistory={revisionHistory}
          buildSteps={buildSteps}
          synchronization={synchronization}
          busy={systemPatchBusy}
          error={systemPatchError}
          onApprove={onApproveSystemPatch}
          onReject={onRejectSystemPatch}
          onEdit={onEditSystemPatch}
          onStartChange={onStartChange}
          onOpenSection={onOpenSection}
        />
      ) : null}
      {view === "verify" ? (
        <VerifyView summary={summary} issues={issues} preview={systemPatchPreview} onViewChange={onViewChange} onOpenSection={onOpenSection} onStartChange={onStartChange} />
      ) : null}
      {view === "settings" ? (
        <SettingsView summary={summary} projectContext={projectContext} onOpenSection={onOpenSection} />
      ) : null}
    </div>
  );
}

export { VIEW_META };
