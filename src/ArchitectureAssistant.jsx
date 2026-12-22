import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Bot, Check, CheckCircle2, ChevronDown, ChevronRight, ChevronUp, FileSearch, ListChecks, LoaderCircle, RefreshCw, RotateCcw, ShieldCheck, Sparkles, Wrench } from "lucide-react";
import { API_BASE_URL, apiFetch, apiUrl } from "./apiConfig";
import AgentComposer from "./AgentComposer";
import SchematicPatchPreview from "./schematic/SchematicPatchPreview";
import SystemPatchPreview from "./SystemPatchPreview.jsx";
import { normalizeSystemPatchPreview } from "./systemPatch";
import { normalizeSchematicPatchPreview } from "./schematic/schematicPatch";
import { formatSchematicAgentClarification, shouldGenerateSchematicFromArchitecture } from "./schematic/schematicAgentMessages.js";
import { runArtifactGenerationExclusive } from "./artifactGenerationCoordinator.js";
import { buildSchematicGenerationPayload } from "./schematic/schematicPayload.js";
import {
  clearSchematicGenerationRecovery,
  readSchematicGenerationRecovery,
  recoveryMatchesArchitecture,
  writeSchematicGenerationRecovery,
} from "./schematic/schematicGenerationRecovery.js";
import { normalizeSchematicReleaseBlockers, normalizeSchematicRootBlockers, normalizeSchematicVerificationBlockers, schematicReviewPresentation } from "./schematic/generationState.js";
import {
  ARCHITECTURE_RECOVERY_STATES,
  architectureAllowsDownstreamGeneration,
  architectureHasUsableGraph,
  architectureStreamFingerprint,
  architectureIsBlockedCandidate,
  architectureStructuralBlockers,
  markArchitectureWorking,
  shouldApplyArchitectureResponse,
  shouldRunIndependentArchitectureReview,
} from "./architectureResponsePolicy.js";
import {
  attachDesignIntentReference,
  hasCompleteDesignIntentReference,
  normalizeDesignIntentRevision,
  postDesignIntentExtractionWithLegacyReview,
} from "./designIntent.js";

const STREAM_API_URL = apiUrl("api/architecture/chat/stream");
const ADVISORY_STREAM_API_URL = apiUrl("api/idea/chat/stream");
const REQUIREMENT_EXTRACTION_URL = apiUrl("api/idea/requirements/extract");
const SCHEMATIC_AGENT_PLAN_URL = apiUrl("api/schematic/agent/plan/stream");
const SCHEMATIC_GENERATION_URL = apiUrl("api/schematic/generate/stream");
const SCHEMATIC_AGENT_PREVIEW_URL = apiUrl("api/schematic/agent/preview");
const SYSTEM_CHANGE_PREVIEW_URL = apiUrl("api/system/change/preview");
const SYSTEM_PATCH_APPLY_URL = apiUrl("api/system/patch/apply");
const SYSTEM_PATCH_UNDO_URL = apiUrl("api/system/patch/undo");
const REVIEW_ORCHESTRATE_URL = apiUrl("api/review/orchestrate");
const AUTO_ARCHITECTURE_REVIEW = import.meta.env.VITE_AUTO_ARCHITECTURE_REVIEW === "true";
const MAX_PROGRESS_EVENTS = 240;
const MAX_RENDERED_PROGRESS_EVENTS = 160;
const SCHEMATIC_CANDIDATE_APPLY_THROTTLE_MS = 5000;

function authoritativeRequirements(messages = []) {
  const users = (Array.isArray(messages) ? messages : []).filter((message) => message?.role === "user");
  const latest = String(users.at(-1)?.content || "").trim();
  const explicit = latest.match(/BEGIN_MAVERICK_USER_REQUIREMENTS([\s\S]*?)END_MAVERICK_USER_REQUIREMENTS/i);
  return String(explicit?.[1] || latest).trim();
}

function formatIndependentReviewOutcome(review = {}) {
  const cycles = Array.isArray(review.cycles) ? review.cycles.length : 0;
  if (review.status === "review_deferred") {
    return review.reviewer_summary || "The architecture is available now. Independent review can be rerun from the Architecture Auditor.";
  }
  if (review.status === "approved") {
    return `Independent review passed${cycles ? ` after ${cycles} fresh review cycle${cycles === 1 ? "" : "s"}` : ""}. The architecture has no unresolved design blockers.`;
  }
  if (review.status === "awaiting_user_approval") {
    return `${review.reviewer_summary || "The independent reviewer found a fundamental design change."} Open the Architecture Auditor to review the proposed redesign before Maverick continues.`;
  }
  return review.reviewer_summary || "The architecture was generated, but the independent review loop stopped with unresolved blockers.";
}

function formatAssistantError(err) {
  const message = err?.message || "";

  if (message === "Failed to fetch" || err instanceof TypeError) {
    return `Cannot reach the backend at ${API_BASE_URL}. Make sure the API and configured LLM provider are available.`;
  }

  return message || "Could not reach the assistant";
}

function formatSchematicGenerationOutcome(generated = {}) {
  const blockers = normalizeSchematicRootBlockers(
    Array.isArray(generated.root_blockers) && generated.root_blockers.length
      ? generated.root_blockers
      : generated.blockers,
  );
  const releaseBlockers = normalizeSchematicReleaseBlockers(
    Array.isArray(generated.release_blockers) && generated.release_blockers.length
      ? generated.release_blockers
      : blockers,
  );
  const verificationBlockers = normalizeSchematicVerificationBlockers(
    Array.isArray(generated.verification_blockers) && generated.verification_blockers.length
      ? generated.verification_blockers
      : releaseBlockers,
  );
  const architectureBlockers = normalizeSchematicRootBlockers(generated.architecture_blockers);
  const proposals = Array.isArray(generated.architecture_change_proposals) ? generated.architecture_change_proposals : [];
  const progress = generated?.progress && typeof generated.progress === "object" ? generated.progress : {};
  const pendingDependencyCount = Math.max(0, Number(progress.pending_dependencies) || 0);
  const verificationItemCount = Math.max(0, Number(progress.verification_items ?? progress.verification) || 0);
  const lines = [generated.message || "The Schematic Agent completed its review."];
  const compilerReview = generated.compiler_review || generated.schematic_plan?.compiler_review || null;
  if (compilerReview?.zero_memory_reviewer) {
    const reviewCycles = Array.isArray(compilerReview.cycles) ? compilerReview.cycles.length : 0;
    if (compilerReview.approved) {
      lines.push(`Independent semantic review passed${reviewCycles ? ` after ${reviewCycles} fresh zero-memory cycle${reviewCycles === 1 ? "" : "s"}` : ""}.`);
    } else if (compilerReview.reviewer_summary) {
      lines.push(`Independent semantic review: ${compilerReview.reviewer_summary}`);
    }
  }
  const combinedReleaseBlockers = [...releaseBlockers, ...architectureBlockers];
  if (combinedReleaseBlockers.length) {
    lines.push("", "Canonical release blockers:");
    combinedReleaseBlockers.forEach((item, index) => {
      const classification = String(item.classification || item.severity || "").toLowerCase();
      const blockedOnVerification = item.verification_required === true
        || classification.includes("verification")
        || classification.includes("waiting");
      const status = blockedOnVerification ? "VERIFICATION_BLOCKED" : "ACTION_REQUIRED";
      lines.push(`${index + 1}. [${status}] ${item.rule_id || item.code || "Schematic blocker"}: ${item.message || item.explanation || "The architecture needs clarification."}`);
    });
  }
  if (verificationBlockers.length) {
    lines.push(
      "",
      `${verificationBlockers.length} required implementation${verificationBlockers.length === 1 ? " is" : "s are"} verification-blocked. These remain canonical release blockers even when Maverick has exhausted its current automatic evidence actions.`,
    );
  }
  if (pendingDependencyCount || verificationItemCount) {
    lines.push(
      "",
      `${pendingDependencyCount} pending dependenc${pendingDependencyCount === 1 ? "y" : "ies"} · ${verificationItemCount} verification item${verificationItemCount === 1 ? "" : "s"}.`,
      "These are tracked separately from blocker roots and do not represent individual manual engineering failures.",
    );
  }
  if (proposals.length) {
    lines.push("", "Proposed architecture changes:");
    proposals.slice(0, 5).forEach((proposal, index) => {
      lines.push(`${index + 1}. ${proposal.title || "Architecture change"} — ${proposal.summary || proposal.rationale || "Review this redesign."}`);
      const firstChange = Array.isArray(proposal.suggested_changes) ? proposal.suggested_changes[0] : null;
      if (firstChange?.action) lines.push(`   Change: ${firstChange.action}`);
    });
    lines.push("", "Open the Architecture Auditor to review and apply a bounded redesign before regenerating the final schematic.");
  }
  return lines.join("\n");
}

function makeWelcomeMessage(workspaceSection = "architecture") {
  if (workspaceSection === "schematic") {
    return {
      role: "assistant",
      content:
        "Describe the circuit or hardware system you want to wire. I'll create an editable schematic with components, pins, power paths, and traces.",
    };
  }
  return {
    role: "assistant",
    content:
      "Describe the system you want to build. I'll turn it into a typed architecture, BoM, and build order.",
  };
}

function formatElapsed(totalSeconds) {
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function architectureProgressLabel(item) {
  if (typeof item === "string") return item;
  return item?.message || item?.label || item?.detail || "Architecture review step";
}

function architectureProgressDetail(item) {
  if (!item || typeof item === "string") return "";
  const metrics = [];
  if (Number.isFinite(Number(item?.resolved_count)) && Number(item.resolved_count) > 0) {
    metrics.push(`${Number(item.resolved_count)} resolved`);
  }
  if (Number.isFinite(Number(item?.blocker_count))) {
    metrics.push(`${Number(item.blocker_count)} remaining`);
  }
  if (Number.isFinite(Number(item?.completed)) && Number.isFinite(Number(item?.total)) && Number(item.total) > 0) {
    metrics.push(`${Number(item.completed)}/${Number(item.total)}`);
  }
  return metrics.join(" · ") || item?.detail || "";
}

function useElapsedTimer(isPrompting, promptStartTime) {
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  useEffect(() => {
    if (!isPrompting || !promptStartTime) return undefined;

    const update = () => {
      setElapsedSeconds(Math.max(0, Math.floor((Date.now() - promptStartTime) / 1000)));
    };

    update();
    const interval = window.setInterval(update, 1000);
    return () => window.clearInterval(interval);
  }, [isPrompting, promptStartTime]);

  return elapsedSeconds;
}

function ThinkingWave() {
  return <span className="thinking-wave">thinking</span>;
}

function GenerationLogBubble({ active, elapsedSeconds, events }) {
  if (!active) return null;

  const safeEvents = Array.isArray(events) ? events : [];
  const latestEvent = safeEvents[safeEvents.length - 1];
  const visibleEvents = safeEvents.slice(-MAX_RENDERED_PROGRESS_EVENTS);
  const hiddenEventCount = Math.max(0, safeEvents.length - visibleEvents.length);

  return (
    <div className="assistant-bubble assistant-bubble-assistant assistant-generation-log">
      <div className="assistant-generation-log-header">
        <span>{formatElapsed(elapsedSeconds)}</span>
        <strong>Generation</strong>
      </div>

      <div className="assistant-generation-log-lines">
        {hiddenEventCount > 0 ? (
          <div className="assistant-generation-log-line stage">
            <span>…</span>
            <p>{hiddenEventCount} earlier progress events retained in the bounded history</p>
          </div>
        ) : null}
        {visibleEvents.map((event) => (
          <div key={event.id} className={`assistant-generation-log-line ${event.type || "stage"}`}>
            <span>{formatElapsed(event.elapsed || 0)}</span>
            <p>{event.message}</p>
          </div>
        ))}

        <div className="assistant-generation-log-line active-thinking">
          <span>now</span>
          <p>
            {latestEvent?.status === "active"
              ? latestEvent.message
              : latestEvent
              ? `After: ${latestEvent.message}`
              : "Waiting for backend event"}
          </p>
        </div>
      </div>
    </div>
  );
}

function PromptProgressTerminal({ active, elapsedSeconds, events }) {
  const safeEvents = Array.isArray(events) ? events : [];
  if (!active && safeEvents.length === 0) return null;

  const latestEvent = safeEvents[safeEvents.length - 1];
  const visibleEvents = safeEvents.slice(-MAX_RENDERED_PROGRESS_EVENTS);
  const hiddenEventCount = Math.max(0, safeEvents.length - visibleEvents.length);

  return (
    <div className={`assistant-progress-terminal ${active ? "is-active" : ""}`}>
      <div className="assistant-progress-header">
        <span>Generation</span>
        <strong>Elapsed: {formatElapsed(elapsedSeconds)}</strong>
      </div>

      <div className="assistant-progress-lines">
        {hiddenEventCount > 0 ? (
          <div className="assistant-progress-line stage">
            <span>…</span>
            <p>{hiddenEventCount} earlier progress events retained in the bounded history</p>
            <em>history</em>
          </div>
        ) : null}
        {visibleEvents.map((event) => (
          <div key={event.id} className={`assistant-progress-line ${event.type || "stage"}`}>
            <span>{formatElapsed(event.elapsed || 0)}</span>
            <p>{event.message}</p>
            {event.type !== "error" ? <em>{event.source === "backend" ? "backend" : "done"}</em> : null}
          </div>
        ))}

        {active ? (
          <div className="assistant-progress-line active">
            <span>now</span>
            <p>
              {latestEvent?.message
                ? `After ${latestEvent.message.replace(/\.+$/, "").toLowerCase()}`
                : "Working"}
            </p>
            <ThinkingWave />
          </div>
        ) : null}
      </div>
    </div>
  );
}

function normalizeBackendProgressEvent(event) {
  if (!event) return null;

  return {
    id: event.id || `${event.message || event.stage}-${event.elapsed || Date.now()}`,
    stageKey: event.id || event.stage || event.message,
    type: event.type || "stage",
    status: event.status || "done",
    message: event.message || event.stage || "Backend update",
    elapsed: Number.isFinite(event.elapsed)
      ? event.elapsed
      : Math.max(0, Math.floor((event.elapsed_ms || 0) / 1000)),
    source: "backend",
    estimated: event.estimated === true,
  };
}

function mergeProgressEvent(current, event) {
  const normalized = normalizeBackendProgressEvent(event);
  if (!normalized) return current;

  const safeCurrent = Array.isArray(current) ? current : [];
  const withoutSameEvent = safeCurrent.filter((existing) => existing.id !== normalized.id);
  return [...withoutSameEvent, normalized]
    .sort((a, b) => (a.elapsed || 0) - (b.elapsed || 0))
    .slice(-MAX_PROGRESS_EVENTS);
}

function schematicCandidateRenderKey(candidate = {}) {
  const plan = candidate?.schematic_plan;
  if (!plan || typeof plan !== "object") return "no-plan";
  const parts = Array.isArray(plan.parts) ? plan.parts : [];
  const nets = Array.isArray(plan.nets) ? plan.nets : [];
  // Only rendering-relevant structure participates. Evidence/recovery diagnostics
  // can change dozens of times without requiring a full canvas conversion.
  return JSON.stringify({
    parts: parts.map((part) => [
      part?.id || part?.ref || "",
      part?.exact_part || part?.value || part?.label || "",
      part?.physical_terminal_status || part?.terminal_status || "",
      Array.isArray(part?.terminals) ? part.terminals.map((item) => item?.id || item?.name || item) : [],
    ]),
    nets: nets.map((net) => [
      net?.id || net?.name || "",
      Array.isArray(net?.endpoints) ? net.endpoints.map((item) => item?.terminal_id || item?.id || item) : [],
    ]),
  });
}

function AssistantBuildOrder({ workflowSteps, workflowStep, onWorkflowStepChange }) {
  const [open, setOpen] = useState(false);
  const safeSteps = Array.isArray(workflowSteps) ? workflowSteps : [];
  const activeIndex = Math.min(Math.max(Number(workflowStep) || 0, 0), Math.max(safeSteps.length - 1, 0));

  useEffect(() => {
    setOpen(false);
  }, [workflowSteps]);

  if (safeSteps.length === 0) return null;

  return (
    <section className={`assistant-build-order ${open ? "is-open" : ""}`}>
      <button
        type="button"
        className="assistant-build-order-toggle"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        <span className="assistant-build-order-title">
          <ListChecks size={15} />
          Build Order
        </span>
        <span className="assistant-build-order-progress">
          {activeIndex + 1}/{safeSteps.length}
          {open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
        </span>
      </button>

      {open ? (
        <ol className="assistant-build-order-list">
          {safeSteps.map((step, index) => {
            const active = index === activeIndex;
            return (
              <li key={step.order ?? index} className={active ? "active" : ""}>
                <button type="button" onClick={() => onWorkflowStepChange?.(index)}>
                  <span>{index + 1}</span>
                  <div>
                    <strong>{step.title || `Step ${index + 1}`}</strong>
                    <p>{step.goal || step.description || ""}</p>
                    {active && step.test ? <em>{step.test}</em> : null}
                  </div>
                </button>
              </li>
            );
          })}
        </ol>
      ) : null}
    </section>
  );
}


function schematicTraceSummary(trace) {
  const points = Array.isArray(trace)
    ? trace
    : Array.isArray(trace?.points)
      ? trace.points
      : [];
  const pinPoints = points.filter((point) => point?.pinId);
  return {
    from: pinPoints[0]?.pinId || "",
    to: pinPoints[pinPoints.length - 1]?.pinId || "",
    label: trace?.label || "",
    netId: trace?.netId || "",
    sourceArchitectureEdgeId: trace?.sourceArchitectureEdgeId || "",
  };
}

function buildAdvisoryMessages(messages, nodes, edges, workspaceSection, schematicState) {
  const nodeSummary = (Array.isArray(nodes) ? nodes : []).slice(0, 40).map((node) => ({
    id: node.id,
    label: node.label,
    type: node.type,
    pins: Array.isArray(node.pins) ? node.pins.slice(0, 16) : [],
  }));
  const edgeSummary = (Array.isArray(edges) ? edges : []).slice(0, 60).map((edge) => ({
    from: edge.from,
    to: edge.to,
    label: edge.label,
    kind: edge.kind || edge.wire_kind,
  }));
  const schematicSummary = {
    parts: (Array.isArray(schematicState?.schematicParts) ? schematicState.schematicParts : [])
      .slice(0, 40)
      .map((part) => ({ id: part.id, name: part.name || part.label, pins: part.pins || [] })),
    traceCount: Array.isArray(schematicState?.traces) ? schematicState.traces.length : 0,
  };
  const context = [
    "You are the advisory assistant inside Maverick.",
    "Answer the question and explain tradeoffs, but do not generate, replace, or mutate the architecture or schematic.",
    `Current section: ${workspaceSection || "architecture"}.`,
    `Current design context: ${JSON.stringify({ nodes: nodeSummary, edges: edgeSummary, schematic: schematicSummary })}`,
  ].join("\n");

  const clean = messages
    .filter((message) => message.role === "user" || message.role === "assistant")
    .map((message) => ({ role: message.role, content: String(message.content || "") }));
  const lastUserIndex = [...clean].map((message) => message.role).lastIndexOf("user");
  if (lastUserIndex >= 0) {
    clean[lastUserIndex] = {
      ...clean[lastUserIndex],
      content: `${context}\n\nUser question:\n${clean[lastUserIndex].content}`,
    };
  }
  return clean;
}


function isSchematicBlockingIssue(issue) {
  const classification = String(issue?.classification || "").trim().toLowerCase().replaceAll("-", "_").replaceAll(" ", "_");
  if (["pending_dependency", "verification_required", "verification", "advisory"].includes(classification)) return false;
  if (classification === "blocker") return issue?.is_root_cause_representative !== false;
  return issue?.blocking === true
    || issue?.severity === "structural_blocker"
    || issue?.severity === "structural_blockers";
}

function isSchematicVerificationIssue(issue) {
  const classification = String(issue?.classification || "").trim().toLowerCase().replaceAll("-", "_").replaceAll(" ", "_");
  if (["pending_dependency", "advisory", "blocker"].includes(classification)) return false;
  if (["verification_required", "verification"].includes(classification)) return true;
  const severity = String(issue?.severity || "").trim().toLowerCase().replaceAll("-", "_").replaceAll(" ", "_");
  return ["verification", "verification_item", "verification_items", "warning"].includes(severity)
    && !isSchematicBlockingIssue(issue);
}

function schematicReviewIssueKey(issue, index = 0) {
  return [
    issue?.rule_id || issue?.code || issue?.id || `issue-${index}`,
    issue?.subject_id || issue?.subjectId || issue?.part_id || issue?.net_id || "",
    issue?.message || issue?.detail || "",
  ].join("|").toLowerCase();
}

function collectSchematicReviewIssues(validationSummary, auditorState, evidenceState) {
  const combined = [
    ...(Array.isArray(validationSummary?.issues) ? validationSummary.issues : []),
    ...(Array.isArray(auditorState?.issues) ? auditorState.issues.filter((issue) => issue?.resolution_state !== "dismissed") : []),
    ...(Array.isArray(evidenceState?.reviewIssues) ? evidenceState.reviewIssues : []),
  ];
  const seen = new Set();
  return combined.filter((issue, index) => {
    const key = schematicReviewIssueKey(issue, index);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function SchematicReviewAgentCard({
  hasSchematic,
  generationState = null,
  validationSummary,
  auditorState,
  evidenceState,
  auditBusy,
  auditProgress,
  auditElapsed,
  auditActivityLabel,
  onRunAudit,
  onResolveSafe,
  onVerify,
  verifyBusy,
  verifyElapsed,
  generationBusy = false,
  onRetryRealization,
  onApplyEvidenceProposal,
  onDismissEvidenceProposal,
  onUndoEvidenceProposal,
  onOpenIssues,
}) {
  if (!hasSchematic && generationState?.working !== true) return null;

  const issues = collectSchematicReviewIssues(validationSummary, auditorState, evidenceState);
  const blockerCount = issues.filter(isSchematicBlockingIssue).length;
  const verificationCount = issues.filter(isSchematicVerificationIssue).length;
  const safeRepairCount = (Array.isArray(auditorState?.issues) ? auditorState.issues : []).filter((issue) => (
    issue?.category === "automatically_repairable"
    && Array.isArray(issue?.proposed_operations)
    && issue.proposed_operations.length
  )).length;
  const status = String(auditorState?.status || "").toLowerCase();
  const failed = status === "failed";
  const approved = !auditBusy && !failed && blockerCount === 0 && ["complete", "approved"].includes(status);
  const recentProgress = (Array.isArray(auditProgress) ? auditProgress : []).slice(-4);
  const evidenceStatus = String(evidenceState?.status || "idle").toLowerCase();
  const evidenceActive = verifyBusy || ["queued", "running", "reviewing", "chatting"].includes(evidenceStatus);
  const evidenceProposal = evidenceState?.pendingProposal || null;
  const pendingElectricalDecision = auditorState?.pendingDecision?.artifact_scope === "electrical_realization"
    ? auditorState.pendingDecision
    : null;
  const evidenceChangeCount = Number(evidenceProposal?.changeCount || evidenceProposal?.changes?.length || 0);
  const liveGeneration = generationState && typeof generationState === "object" ? generationState : {};
  const reviewPresentation = schematicReviewPresentation({
    generationState: liveGeneration,
    schematicBlockerCount: blockerCount,
    schematicVerificationCount: verificationCount,
    safeAutomaticRepairCount: safeRepairCount,
  });
  const realization = reviewPresentation.realization;
  const candidateReview = reviewPresentation.candidate;
  const workingCandidate = realization.working;

  return (
    <section className={`assistant-schematic-review ${auditBusy ? "is-running" : ""} ${failed ? "is-failed" : ""} ${approved ? "is-approved" : ""}`} role="region" aria-label="Schematic review and verification">
      <div className="assistant-schematic-review-heading">
        <span className="assistant-schematic-review-icon">
          {auditBusy ? <LoaderCircle size={17} className="spin" /> : approved ? <CheckCircle2 size={17} /> : failed ? <AlertTriangle size={17} /> : <ShieldCheck size={17} />}
        </span>
        <span>
          <strong>{workingCandidate
            ? realization.stageLabel
            : auditBusy
              ? auditActivityLabel || "Fresh zero-memory schematic review"
              : "Review and verification"}</strong>
          <small>{workingCandidate
            ? realization.stalled
              ? "Automatic electrical realization did not converge. The working candidate remains visible; every canonical-release blocker remains explicit until verified."
              : liveGeneration.message || "The working candidate is visible. Maverick is continuing automatically; the previous canonical schematic remains unchanged."
            : auditBusy
              ? "The reviewer is resolving bounded blockers and checking every rendered connection."
              : approved
                ? "The latest zero-memory review found no structural blockers."
                : failed
                  ? auditorState?.error || "The latest review did not complete."
                  : "Run the zero-memory reviewer, safe repairs, and evidence checks here."}</small>
        </span>
        {auditBusy ? <time>{formatElapsed(auditElapsed)}</time> : null}
      </div>

      <div className={`assistant-schematic-authority ${realization.logicalDraft ? "is-logical-draft" : workingCandidate ? "is-working-physical" : "is-canonical"}`}>
        <strong>{realization.artifactLabel}</strong>
        <span>{realization.artifactDetail}</span>
      </div>

      {workingCandidate ? (
        <div className="assistant-schematic-realization" aria-label="Electrical realization progress">
          <div className="assistant-schematic-section-heading"><strong>Electrical realization</strong></div>
          <div className="assistant-schematic-generation-counts">
            <div><strong>{realization.primaryPartsText}</strong><span>Schematic-ready parts</span></div>
            <div><strong>{realization.physicalTerminalsText}</strong><span>Physical terminals</span></div>
            <div><strong>{realization.supportCircuitsText}</strong><span>Support circuits</span></div>
            <div><strong>{realization.electricalGatesText}</strong><span>Electrical gates</span></div>
            <div><strong>{realization.verificationCoverageText}</strong><span>Verified implementations</span></div>
            <button type="button" onClick={onOpenIssues}><strong>{realization.releaseBlockerCount}</strong><span>Release blockers</span></button>
            <button type="button" onClick={onOpenIssues}><strong>{realization.automaticActionableRootCount}</strong><span>Blocking roots (auto-actionable)</span></button>
            <button type="button" onClick={onOpenIssues}><strong>{realization.verificationBlockerCount}</strong><span>Verification blockers</span></button>
            <button type="button" onClick={onOpenIssues}><strong>{realization.pendingDependencies}</strong><span>Pending dependencies</span></button>
            <button type="button" onClick={onOpenIssues}><strong>{realization.verificationItems}</strong><span>Verification items</span></button>
            <div><strong>{realization.advisories}</strong><span>Advisories</span></div>
            <p>{realization.continuationText}</p>
          </div>
          {realization.stalled && realization.releaseBlockers.length ? (
            <div className="assistant-schematic-root-causes" role="status">
              <strong>Canonical release blockers</strong>
              {realization.releaseBlockers.slice(0, 8).map((item, index) => {
                const verificationBlocked = realization.verificationBlockers.some((candidate) => (
                  String(candidate.root_cause_id || candidate.id || candidate.code || "") === String(item.root_cause_id || item.id || item.code || "")
                  && String(candidate.subject_id || "") === String(item.subject_id || "")
                ));
                return (
                  <button type="button" onClick={onOpenIssues} key={`${item.root_cause_id || item.code || item.rule_id || "root"}-${item.subject_id || index}`}>
                    {verificationBlocked ? "Verification blocked — " : "Action required — "}
                    {item.message || item.explanation || item.code || item.rule_id || "Electrical realization release blocker"}
                  </button>
                );
              })}
            </div>
          ) : null}
        </div>
      ) : null}

      <div className="assistant-schematic-review-section">
        <div className="assistant-schematic-section-heading"><strong>Schematic/ERC candidate</strong></div>
        <div className="assistant-schematic-review-counts">
          <button type="button" onClick={onOpenIssues} aria-label="Open structural and ERC blockers">
            <strong>{candidateReview.structuralErcBlockers}</strong><span>Structural/ERC blockers</span>
          </button>
          <button type="button" onClick={onOpenIssues} aria-label="Open schematic verification items">
            <strong>{candidateReview.verificationItems}</strong><span>Verification items</span>
          </button>
          <div><strong>{candidateReview.safeAutomaticRepairs}</strong><span>Safe automatic repairs</span></div>
        </div>
      </div>

      {auditBusy && recentProgress.length ? (
        <div className="assistant-schematic-review-progress" aria-live="polite">
          {recentProgress.map((item, index) => (
            <span key={`${typeof item === "string" ? item : item?.label || "review-step"}-${index}`}>
              <CheckCircle2 size={12} />
              {typeof item === "string" ? item : item?.label || "Review step"}
            </span>
          ))}
        </div>
      ) : null}

      {evidenceActive ? (
        <div className="assistant-schematic-evidence-running" role="status">
          <LoaderCircle size={14} className="spin" />
          <span>Evidence verification is running</span>
          <time>{formatElapsed(verifyElapsed)}</time>
        </div>
      ) : null}

      {pendingElectricalDecision ? (
        <div className="assistant-schematic-evidence-proposal" role="status">
          <div>
            <strong>Electrical implementation decision required</strong>
            <p>{pendingElectricalDecision.summary || "A genuine implementation ambiguity remains after deterministic and bounded local recovery."}</p>
          </div>
          <div>
            <button type="button" onClick={onOpenIssues}>Review decision context</button>
          </div>
        </div>
      ) : null}

      {evidenceProposal ? (
        <div className="assistant-schematic-evidence-proposal">
          <div>
            <strong>Evidence-backed repair ready</strong>
            <p>{evidenceState?.reviewMessage || `The verifier proposed ${evidenceChangeCount || "a bounded set of"} schematic change${evidenceChangeCount === 1 ? "" : "s"}. Review and apply it here.`}</p>
          </div>
          <div>
            <button type="button" className="primary" onClick={() => onApplyEvidenceProposal?.({ allowUnsafe: false })}>Apply verified repair</button>
            <button type="button" onClick={onDismissEvidenceProposal}>Not now</button>
          </div>
        </div>
      ) : evidenceState?.reviewMessage ? (
        <p className="assistant-schematic-review-result">{evidenceState.reviewMessage}</p>
      ) : null}

      <div className="assistant-schematic-review-actions">
        {realization.stalled ? (
          <button type="button" className="primary" onClick={onRetryRealization} disabled={auditBusy || generationBusy}>
            {generationBusy ? <LoaderCircle size={14} className="spin" /> : <RefreshCw size={14} />}
            {generationBusy ? "Retrying realization" : "Retry automatic realization"}
          </button>
        ) : null}
        <button type="button" className={realization.stalled ? "" : "primary"} onClick={onRunAudit} disabled={auditBusy || generationBusy}>
          {auditBusy ? <LoaderCircle size={14} className="spin" /> : <RefreshCw size={14} />}
          {auditBusy ? "Reviewing" : auditorState?.runs?.length || status ? "Run review again" : "Run zero-memory review"}
        </button>
        <button type="button" onClick={onResolveSafe} disabled={auditBusy || generationBusy || !safeRepairCount}>
          <Wrench size={14} /> Resolve safe issues
        </button>
        <button type="button" onClick={onVerify} disabled={evidenceActive || generationBusy}>
          {evidenceActive ? <LoaderCircle size={14} className="spin" /> : <FileSearch size={14} />}
          Verify with evidence
        </button>
        {evidenceState?.status === "applied" && evidenceState?.lastAppliedSnapshot ? (
          <button type="button" onClick={onUndoEvidenceProposal} disabled={evidenceActive}>
            <RotateCcw size={14} /> Undo verified repair
          </button>
        ) : null}
      </div>
    </section>
  );
}


function architectureReviewIssueGroups(issues = []) {
  const blockers = issues.filter((issue) => issue?.blocking || String(issue?.severity || "").includes("structural"));
  const seen = new Set();
  const grouped = [];
  blockers.forEach((issue) => {
    const key = issue?.repair_group_id || issue?.issue_id || issue?.id || `${issue?.rule_id || issue?.code}-${issue?.subject_id || "architecture"}`;
    if (seen.has(key)) return;
    seen.add(key);
    grouped.push(issue);
  });
  return grouped;
}

function architectureReviewIssueTitle(issue) {
  if (issue?.repair_group_title) return issue.repair_group_title;
  if (issue?.subjectLabel || issue?.subject_label) return issue.subjectLabel || issue.subject_label;
  const subject = String(issue?.subject_id || issue?.subjectId || "").trim();
  if (subject && subject.toLowerCase() !== "architecture") {
    return subject.replace(/[_-]+/g, " ").replace(/\b\w/g, (value) => value.toUpperCase());
  }
  return issue?.rule_id || issue?.code || "Architecture issue";
}

function architectureReviewIssueMessage(issue) {
  return issue?.repair_group_summary || issue?.message || issue?.detail || "Review this architecture finding.";
}


function architectureCandidateLedgerIssues(candidate) {
  if (!candidate || typeof candidate !== "object") return [];

  // structural_blockers is the live authority. resolution_ledger is historical
  // provenance and may explain a live blocker, but it must never resurrect a
  // blocker that authoritative revalidation already cleared.
  const actualBlockers = architectureStructuralBlockers(candidate);
  if (!actualBlockers.length) return [];

  const blockerKeys = new Set(actualBlockers.flatMap((issue) => {
    const code = String(issue?.rule_id || issue?.code || issue?.id || "").trim();
    const subject = String(issue?.subject_id || issue?.subjectId || "architecture").trim();
    const root = String(issue?.root_cause_id || "").trim();
    return [
      code ? `${code}::${subject}` : "",
      root ? `root::${root}` : "",
    ].filter(Boolean);
  }));

  const ledger = Array.isArray(candidate.resolution_ledger)
    ? candidate.resolution_ledger.filter((item) => {
        const status = String(item?.resolution_status || item?.status || "").trim().toLowerCase();
        if (["resolved", "closed", "superseded"].includes(status)) return false;
        if (item?.blocking === false) return false;
        const code = String(item?.rule_id || item?.code || item?.id || "").trim();
        const subject = String(item?.subject_id || item?.subjectId || "architecture").trim();
        const root = String(item?.root_cause_id || item?.dependency_root_id || "").trim();
        return blockerKeys.has(`${code}::${subject}`) || (root && blockerKeys.has(`root::${root}`));
      })
    : [];

  if (ledger.length) {
    return ledger.map((item, index) => ({
      ...item,
      issue_id: item?.issue_id || item?.id || `candidate-ledger-${index}`,
      rule_id: item?.rule_id || item?.code || "ARCHITECTURE.BLOCKER",
      title: item?.title || item?.subject_label || item?.subject_id || item?.rule_id || "Build-breaking contract",
      message: item?.message || item?.explanation || "The generated topology violates a required build contract.",
      blocking: true,
      severity: item?.severity || "structural_blocker",
    }));
  }

  return actualBlockers.map((issue, index) => ({
    ...issue,
    issue_id: issue?.issue_id || issue?.id || `candidate-blocker-${index}`,
    rule_id: issue?.rule_id || issue?.code || "ARCHITECTURE.BLOCKER",
    title: issue?.title || issue?.subject_label || issue?.subject_id || issue?.rule_id || "Build-breaking contract",
    message: issue?.message || issue?.explanation || String(issue || "Unresolved architecture blocker"),
    blocking: true,
    severity: issue?.severity || "structural_blocker",
  }));
}


function ArchitectureReviewAgentCard({
  architectureReady,
  downstreamReady = false,
  workingCandidate = null,
  validationSummary,
  auditorState,
  auditBusy,
  generationBusy = false,
  auditProgress = [],
  auditElapsed = 0,
  auditActivityLabel = "",
  onRunAudit,
  onResolveSafe,
  onRecoverArchitecture,
  onProposeIssue,
  onApplyProposal,
  onDismissProposal,
  onOpenIssues,
  onDismissWorkingCandidate,
}) {
  if (!architectureReady) return null;
  const controlsBusy = Boolean(auditBusy || generationBusy);
  const candidateIssues = architectureCandidateLedgerIssues(workingCandidate);
  const issues = Array.isArray(auditorState?.issues) && auditorState.issues.length
    ? auditorState.issues
    : Array.isArray(validationSummary?.issues) && validationSummary.issues.length
      ? validationSummary.issues
      : candidateIssues;
  const structuralIssues = issues.filter((issue) => issue?.blocking || String(issue?.severity || "").includes("structural"));
  const summaryBlockers = Number(validationSummary?.counts?.structural_blockers ?? structuralIssues.length);
  const candidateBlockers = candidateIssues.length;
  const reviewedBlockers = auditorState?.updatedAt ? structuralIssues.length : summaryBlockers;
  // Canonical downstream authority wins over stale candidate/auditor history.
  // A released zero-blocker architecture must never render as blocked merely
  // because an older working candidate or review message still exists locally.
  const blockers = downstreamReady
    ? 0
    : workingCandidate
      ? Math.max(candidateBlockers, reviewedBlockers)
      : reviewedBlockers;
  const verification = Number(validationSummary?.counts?.verification_items ?? validationSummary?.counts?.verification ?? Math.max(0, issues.length - blockers));
  const proposal = auditorState?.pendingProposal || null;
  const latestMessage = [...(auditorState?.chatMessages || [])].reverse().find((message) => message?.role === "assistant");
  const displayIssues = architectureReviewIssueGroups(issues);
  const repairGroupCount = displayIssues.length;
  const groupedBlockers = blockers > repairGroupCount;
  const recentProgress = (auditProgress || []).slice(-5);
  const latestProgress = recentProgress.at(-1);
  const working = Boolean(workingCandidate && candidateBlockers > 0 && !downstreamReady);
  const repairPaused = Boolean(workingCandidate?.background_repair_interrupted);
  const recoveryState = String(workingCandidate?.recovery_state || "").trim();
  const automatedRepairInProgress = recoveryState
    ? recoveryState === ARCHITECTURE_RECOVERY_STATES.AUTOMATED_REPAIR_IN_PROGRESS
    : Boolean(workingCandidate?.automatic_repair_in_progress);
  const waitingForUserDecision = recoveryState === ARCHITECTURE_RECOVERY_STATES.WAITING_FOR_USER_DECISION;
  const waitingForExternalEvidence = recoveryState === ARCHITECTURE_RECOVERY_STATES.WAITING_FOR_EXTERNAL_EVIDENCE;
  const automatedRepairExhausted = recoveryState === ARCHITECTURE_RECOVERY_STATES.AUTOMATED_REPAIR_EXHAUSTED;
  const manualRetryAvailable = working && (automatedRepairExhausted || repairPaused);
  const downstreamLocked = working || blockers > 0 || !downstreamReady;
  const workingTitle = workingCandidate?.title || "Working architecture";
  const workingSummary = workingCandidate?.summary || "The generated architecture is visible and remains editable while Maverick closes build-breaking contracts.";

  return (
    <section className={`architecture-agent-review-card ${blockers ? "has-blockers" : "is-clear"} ${working ? "is-working" : ""}`}>
      <header>
        <span className="architecture-agent-review-icon">{blockers ? <AlertTriangle size={16} /> : <ShieldCheck size={16} />}</span>
        <div>
          <strong>{blockers
            ? working
              ? waitingForUserDecision
                ? "Working architecture — waiting for user decision"
                : waitingForExternalEvidence
                  ? "Working architecture — waiting for external evidence"
                  : automatedRepairExhausted
                    ? "Working architecture — automatic recovery exhausted"
                    : automatedRepairInProgress || controlsBusy
                      ? "Working architecture — automatic repair in progress"
                      : repairPaused
                        ? "Working architecture — repair interrupted"
                        : "Working architecture — needs repair"
              : groupedBlockers
                ? `${repairGroupCount} root-cause repair${repairGroupCount === 1 ? "" : "s"}`
                : `${blockers} architecture blocker${blockers === 1 ? "" : "s"}`
            : "Architecture structurally clear"}</strong>
          <small>{groupedBlockers ? `${blockers} validator findings · ` : `${blockers} build-breaking finding${blockers === 1 ? "" : "s"} · `}{verification} verification item{verification === 1 ? "" : "s"}{downstreamLocked ? " · downstream locked" : " · downstream enabled"}</small>
        </div>
        <button type="button" className="architecture-agent-review-link" onClick={onOpenIssues}>View all</button>
      </header>

      {working ? (
        <div className="architecture-agent-working-summary">
          <strong>{workingTitle}</strong>
          <p>{automatedRepairExhausted ? "Automatic architecture repair did not converge. The best working graph remains visible for inspection or retry." : workingSummary}</p>
          <div className="architecture-agent-working-state" aria-label="Architecture recovery state">
            <span>Working architecture</span>
            <span>{blockers} build-breaking issue{blockers === 1 ? "" : "s"}</span>
            <span>{automatedRepairInProgress ? "Automatic repair in progress" : waitingForUserDecision ? "Waiting for user decision" : waitingForExternalEvidence ? "Waiting for external evidence" : automatedRepairExhausted ? "Automatic recovery exhausted" : repairPaused ? "Automatic repair interrupted" : "Repair required"}</span>
            <span>Canonical revision unchanged</span>
            <span>Downstream locked</span>
          </div>
          <small>The graph remains visible on the left. Canonical downstream release stays locked until authoritative validation reaches zero structural blockers; the user may still explicitly continue with noncanonical draft Schematic, Firmware, or Physical Design artifacts after confirming the risk.</small>
        </div>
      ) : null}

      {auditBusy ? (
        <div className="architecture-agent-review-running" role="status" aria-live="polite">
          <div className="architecture-agent-review-running-head">
            <LoaderCircle size={14} className="spin" />
            <span><strong>{auditActivityLabel || "Reviewing architecture"}</strong><small>{architectureProgressLabel(latestProgress) || "Running deterministic validation and bounded repair"}</small></span>
            <time>{formatElapsed(auditElapsed)}</time>
          </div>
          <div className="architecture-agent-review-progress-list">
            {recentProgress.map((item, index) => {
              const status = typeof item === "string" ? "done" : String(item?.status || "active");
              const detail = architectureProgressDetail(item);
              return (
                <div key={`${typeof item === "string" ? item : item?.id || item?.message || "audit-step"}-${index}`} className={`is-${status}`}>
                  <span>{status === "active" ? <LoaderCircle size={12} className="spin" /> : status === "warning" ? <AlertTriangle size={12} /> : <CheckCircle2 size={12} />}</span>
                  <p><strong>{architectureProgressLabel(item)}</strong>{detail ? <small>{detail}</small> : null}</p>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}

      {proposal ? (
        <div className="architecture-agent-proposal">
          <div className="architecture-agent-proposal-kicker"><Sparkles size={13} /> Proven architecture change</div>
          <h4>{proposal.operation?.decision_summary || proposal.operation?.reason || "A bounded repair is ready"}</h4>
          <div className="architecture-agent-proposal-metrics">
            <span><b>{proposal.preview?.before_counts?.structural_blockers ?? blockers}</b>Before</span>
            <ChevronRight size={14} />
            <span className="is-after"><b>{proposal.preview?.after_counts?.structural_blockers ?? "—"}</b>After</span>
            <span><b>{proposal.operation?.operation === "architecture_patch" ? (proposal.operation?.operations || []).length : 1}</b>Edit{proposal.operation?.operation === "architecture_patch" && (proposal.operation?.operations || []).length !== 1 ? "s" : ""}</span>
          </div>
          <p>The complete root-cause transaction was dry-run against the current revision. Nothing is committed until you approve it.</p>
          <div className="architecture-agent-proposal-actions">
            <button type="button" className="primary" disabled={controlsBusy} onClick={() => onApplyProposal?.(proposal)}><Check size={14} /> Apply and verify</button>
            <button type="button" disabled={controlsBusy} onClick={onDismissProposal}>Not now</button>
          </div>
        </div>
      ) : null}

      {!proposal && blockers ? (
        <div className="architecture-agent-issue-list">
          {displayIssues.slice(0, 4).map((issue, index) => (
            <button type="button" key={issue?.repair_group_id || issue?.issue_id || issue?.id || index} disabled={controlsBusy} onClick={() => onProposeIssue?.(issue)}>
              <span>
                <strong>{architectureReviewIssueTitle(issue)}</strong>
                <code>{issue?.rule_id || issue?.code || "ARCHITECTURE.BLOCKER"}</code>
                <small>{architectureReviewIssueMessage(issue)}</small>
                {Number(issue?.related_issue_count || 0) > 1 ? <em>{issue.related_issue_count} coupled findings · one repair plan</em> : null}
              </span>
              <Wrench size={14} />
            </button>
          ))}
        </div>
      ) : null}

      {!proposal && !auditBusy && latestMessage?.content ? <p className={`architecture-agent-review-result ${blockers ? "is-warning" : ""}`}>{latestMessage.content}</p> : null}

      <div className="architecture-agent-review-actions">
        {manualRetryAvailable ? <button type="button" className="primary architecture-agent-recovery-action" onClick={() => onRecoverArchitecture?.(workingCandidate || undefined)} disabled={controlsBusy}><RotateCcw size={14} /> Retry automatic repair</button> : null}
        <button type="button" onClick={onRunAudit} disabled={controlsBusy}><RefreshCw size={14} />{controlsBusy ? "Working" : blockers ? "Re-check" : "Run review"}</button>
        {working ? <button type="button" onClick={onDismissWorkingCandidate} disabled={controlsBusy}>Dismiss draft</button> : null}
      </div>
    </section>
  );
}

export default function ArchitectureAssistant({
  open,
  onToggle,
  nodes,
  edges,
  onApplyArchitecture,
  onApplyGeneratedSchematic,
  onApplyWorkingSchematicCandidate,
  onApplySchematicPatch,
  onUndoSchematicPatch,
  onHighlightSchematicPatch,
  schematicPatchHistory = [],
  schematicRevision = 1,
  architectureSourceRevision = 0,
  architectureModel = null,
  architectureRevision = 1,
  systemArtifacts = null,
  onApplySystemPatch,
  onUndoSystemPatch,
  schematicValidationSummary = null,
  schematicGenerationState = null,
  schematicEvidence = null,
  schematicAuditorState = null,
  schematicAuditorBusy = false,
  schematicAuditorProgress = [],
  schematicAuditorElapsed = 0,
  schematicAuditorActivityLabel = "",
  onRunSchematicAudit,
  onResolveSafeSchematicIssues,
  onVerifySchematic,
  schematicVerifyBusy = false,
  schematicVerifyElapsed = 0,
  onApplySchematicEvidenceProposal,
  onDismissSchematicEvidenceProposal,
  onUndoSchematicEvidenceProposal,
  onOpenSchematicIssues,
  architectureValidationSummary = null,
  architectureAuditorState = null,
  architectureAuditorBusy = false,
  architectureAuditorProgress = [],
  architectureAuditorElapsed = 0,
  architectureAuditorActivityLabel = "",
  onRunArchitectureAudit,
  onResolveArchitectureIssues,
  onRecoverArchitecture,
  onProposeArchitectureIssue,
  onApplyArchitectureAuditProposal,
  onDismissArchitectureAuditProposal,
  onOpenArchitectureIssues,
  onSendArchitectureAuditChat,
  workspaceId = "",
  onCreateSchematic,
  hasSchematic = false,
  canCreateSchematic = false,
  schematicState = null,
  onPromptingChange,
  workflowSteps = [],
  workflowStep = 0,
  onWorkflowStepChange,
  visible = true,
  queuedPrompt = null,
  onQueuedPromptConsumed,
  sessionKey = "default-architecture-session",
  initialMessages = null,
  onMessagesChange,
  mode = "agent",
  onModeChange,
  workspaceSection = "architecture",
  width = 340,
  onWidthChange,
  showToggle = true,
}) {
  const [messages, setMessages] = useState(
    Array.isArray(initialMessages) && initialMessages.length
      ? initialMessages
      : [makeWelcomeMessage(workspaceSection)],
  );
  const [input, setInput] = useState("");
  const [pendingAttachments, setPendingAttachments] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [blockedArchitectureCandidate, setBlockedArchitectureCandidate] = useState(null);
  const [promptStartTime, setPromptStartTime] = useState(null);
  const [progressEvents, setProgressEvents] = useState([]);
  const [modeMenuOpen, setModeMenuOpen] = useState(false);
  const [schematicPatchPreview, setSchematicPatchPreview] = useState(null);
  const [schematicPatchBusy, setSchematicPatchBusy] = useState(false);
  const [interruptedSchematicRecovery, setInterruptedSchematicRecovery] = useState(null);
  const [systemPatchPreview, setSystemPatchPreview] = useState(null);
  const [systemPatchBusy, setSystemPatchBusy] = useState(false);
  const [lastSystemPatchResult, setLastSystemPatchResult] = useState(null);
  const elapsedSeconds = useElapsedTimer(loading, promptStartTime);
  const scrollRef = useRef(null);
  const shouldAutoScrollRef = useRef(true);
  const consumedQueuedPromptRef = useRef(null);
  const requestControllerRef = useRef(null);
  const systemPatchApplyingRef = useRef(false);
  const modeMenuRef = useRef(null);
  const schematicStateRef = useRef(schematicState || {});

  useEffect(() => {
    schematicStateRef.current = schematicState || {};
  }, [schematicState]);

  useEffect(() => {
    if (workspaceSection !== "schematic") {
      setInterruptedSchematicRecovery(null);
      return;
    }
    const recovery = readSchematicGenerationRecovery(workspaceId || sessionKey);
    const currentArchitecture = {
      architectureRevision: Number(architectureRevision || architectureModel?.architecture_revision || 0),
      systemRevisionId: String(architectureModel?.system_revision_id || architectureModel?.current_system_revision_id || ""),
    };
    setInterruptedSchematicRecovery(
      recovery && recoveryMatchesArchitecture(recovery, currentArchitecture) ? recovery : null,
    );
  }, [architectureModel?.architecture_revision, architectureModel?.system_revision_id, architectureRevision, sessionKey, workspaceId, workspaceSection]);

  useEffect(() => {
    if (!blockedArchitectureCandidate) return;
    if (
      architectureAllowsDownstreamGeneration(architectureModel)
      && architectureStructuralBlockers(architectureModel).length === 0
    ) {
      setBlockedArchitectureCandidate(null);
    }
  }, [architectureModel, blockedArchitectureCandidate]);

  useEffect(() => {
    requestControllerRef.current?.abort();
    requestControllerRef.current = null;
    setMessages(
      Array.isArray(initialMessages) && initialMessages.length
        ? initialMessages
        : [makeWelcomeMessage(workspaceSection)],
    );
    setInput("");
    setPendingAttachments([]);
    setError("");
    setBlockedArchitectureCandidate(null);
    setProgressEvents([]);
    setLoading(false);
    setPromptStartTime(null);
    setSchematicPatchPreview(null);
    setSchematicPatchBusy(false);
    setSystemPatchPreview(null);
    setSystemPatchBusy(false);
    setLastSystemPatchResult(null);
    systemPatchApplyingRef.current = false;
    shouldAutoScrollRef.current = true;
  }, [sessionKey]);

  useEffect(() => {
    onMessagesChange?.(messages);
  }, [messages, onMessagesChange]);

  useEffect(() => {
    if (!modeMenuOpen) return undefined;
    const close = (event) => {
      if (!modeMenuRef.current?.contains(event.target)) setModeMenuOpen(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [modeMenuOpen]);

  function isNearBottom(element, threshold = 80) {
    return element.scrollHeight - element.scrollTop - element.clientHeight < threshold;
  }

  const latestProgressEventId = progressEvents[progressEvents.length - 1]?.id;

  const handleArchitectureRecovery = async (candidate) => {
    const payload = await onRecoverArchitecture?.(candidate);
    const status = String(payload?.status || "").trim().toLowerCase();
    if (["recovered_zero_blockers", "already_clear", "no_structural_blockers"].includes(status)) {
      setBlockedArchitectureCandidate(null);
    }
    return payload;
  };

  const handleMessagesScroll = () => {
    const element = scrollRef.current;
    if (!element) return;

    shouldAutoScrollRef.current = isNearBottom(element);
  };

  useEffect(() => {
    const element = scrollRef.current;
    if (!element || !shouldAutoScrollRef.current) return;

    requestAnimationFrame(() => {
      element.scrollTop = element.scrollHeight;
    });
  }, [messages.length, latestProgressEventId, loading]);

  useEffect(() => {
    onPromptingChange?.(loading);
  }, [loading, onPromptingChange]);

  const generateSchematicFromArchitecture = async (
    userRequest,
    requestId,
    signal,
    architectureOverride = null,
    {
      allowWorkingArchitecture = false,
      userConfirmedBlockerOverride = false,
      resumeRequested = false,
      resumeCheckpointId = "",
    } = {},
  ) => {
    const architecture = architectureOverride && typeof architectureOverride === "object"
      ? architectureOverride
      : architectureModel;
    if (!architectureHasUsableGraph(architecture)) {
      throw new Error("Generate an architecture with components and connections before creating its schematic.");
    }
    const releasedArchitecture = architectureAllowsDownstreamGeneration(architecture);
    const draftAllowed = Boolean(
      !releasedArchitecture
      && allowWorkingArchitecture
      && userConfirmedBlockerOverride
      && architectureHasUsableGraph(architecture)
    );
    if (!releasedArchitecture && !draftAllowed) {
      throw new Error("Resolve the architecture blockers or explicitly continue with a draft.");
    }
    const requestedArchitectureRevision = Number(architectureRevision || architecture?.architecture_revision || 1);
    return runArtifactGenerationExclusive({
      kind: "schematic",
      signal,
      onQueued: (activeKind) => setProgressEvents((current) => mergeProgressEvent(current, {
        id: `artifact-queue-${requestId}`,
        type: "stage",
        status: "active",
        message: `Waiting for the active ${String(activeKind || "artifact").replaceAll("_", " ")} generation to finish`,
        elapsed: 0,
      })),
    }, async () => {
      const response = await apiFetch(SCHEMATIC_GENERATION_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal,
        body: JSON.stringify(buildSchematicGenerationPayload({
          requestId,
          workspaceId: workspaceId || sessionKey,
          userRequest,
          architecture,
          architectureRevision: requestedArchitectureRevision,
          resumeRequested,
          resumeCheckpointId,
          allowWorkingArchitecture: draftAllowed,
          userConfirmedBlockerOverride: draftAllowed,
        })),
      });
      if (!response.ok || !response.body) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload?.error || `Schematic generation failed: ${response.status}`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finalData = null;
      let pendingCandidate = null;
      let pendingCandidateKey = "";
      let lastAppliedCandidateKey = "";
      let candidateTimer = null;
      let candidateApplyChain = Promise.resolve();

      const applyQueuedCandidate = () => {
        candidateTimer = null;
        const candidate = pendingCandidate;
        const candidateKey = pendingCandidateKey;
        pendingCandidate = null;
        pendingCandidateKey = "";
        if (!candidate || !candidateKey || candidateKey === lastAppliedCandidateKey) return;
        lastAppliedCandidateKey = candidateKey;
        candidateApplyChain = candidateApplyChain
          .catch(() => undefined)
          .then(() => onApplyWorkingSchematicCandidate?.(
            candidate.schematic_plan || null,
            candidate.compiled_architecture || architecture,
            candidate,
          ));
      };

      const queueCandidate = (candidate) => {
        const candidateKey = schematicCandidateRenderKey(candidate);
        if (candidateKey === "no-plan" || candidateKey === lastAppliedCandidateKey || candidateKey === pendingCandidateKey) return;
        pendingCandidate = candidate;
        pendingCandidateKey = candidateKey;
        if (candidateTimer !== null) return;
        candidateTimer = window.setTimeout(applyQueuedCandidate, SCHEMATIC_CANDIDATE_APPLY_THROTTLE_MS);
      };

      const flushCandidate = async () => {
        if (candidateTimer !== null) {
          window.clearTimeout(candidateTimer);
          candidateTimer = null;
        }
        if (pendingCandidate) applyQueuedCandidate();
        await candidateApplyChain.catch(() => undefined);
      };

      const handlePacket = (packet) => {
        if (!packet || typeof packet !== "object") return false;
        if (packet.type === "progress") {
          setProgressEvents((current) => mergeProgressEvent(current, packet.event));
          return false;
        }
        if (packet.type === "candidate") {
          const candidate = packet.data || {};
          queueCandidate(candidate);
          if (candidate.realization_checkpoint_id) {
            writeSchematicGenerationRecovery({
              workspaceId: workspaceId || sessionKey,
              architectureRevision: requestedArchitectureRevision,
              systemRevisionId: String(architecture?.system_revision_id || architecture?.current_system_revision_id || ""),
              architectureFingerprint: String(candidate.architecture_fingerprint || ""),
              checkpointId: String(candidate.realization_checkpoint_id || ""),
              requestId,
              userRequest,
              status: "checkpointed",
            });
          }
          return false;
        }
        if (packet.type === "error") throw new Error(packet.error || "Schematic generation failed");
        if (packet.type === "final") {
          finalData = packet.data;
          if (finalData?.realization_checkpoint_id) {
            writeSchematicGenerationRecovery({
              workspaceId: workspaceId || sessionKey,
              architectureRevision: requestedArchitectureRevision,
              systemRevisionId: String(architecture?.system_revision_id || architecture?.current_system_revision_id || ""),
              architectureFingerprint: String(finalData.architecture_fingerprint || ""),
              checkpointId: String(finalData.realization_checkpoint_id || ""),
              requestId,
              userRequest,
              status: "completed_response",
            });
          }
          return true;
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
      if (finalData) {
        try { await reader.cancel(); } catch { /* stream already closed */ }
      }
      await flushCandidate();
      if (!finalData) throw new Error("The Schematic Agent returned no generation result.");
      return finalData;
    });
  };

  const requestSchematicPatchPreview = async (patchProgram, userRequest, signal) => {
    const response = await apiFetch(SCHEMATIC_AGENT_PREVIEW_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal,
      body: JSON.stringify({
        workspace_id: workspaceId || sessionKey,
        schematic_state: schematicStateRef.current || {},
        schematic_revision: Number(schematicRevision || schematicStateRef.current?.schematicRevision || 1),
        architecture_source_revision: Number(architectureSourceRevision || schematicStateRef.current?.architectureSourceRevision || 0),
        source_graph: schematicStateRef.current?.sourceGraph || {},
        patch_program: patchProgram,
        user_request: userRequest,
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const message = payload?.errors?.join("; ") || payload?.error || `Patch preview failed: ${response.status}`;
      const error = new Error(message);
      error.payload = payload;
      throw error;
    }
    return normalizeSchematicPatchPreview({ ...payload, userRequest });
  };

  const planSchematicPatch = async (userRequest, requestAttachments, requestId, signal) => {
    const response = await apiFetch(SCHEMATIC_AGENT_PLAN_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal,
      body: JSON.stringify({
        request_id: requestId,
        workspace_id: workspaceId || sessionKey,
        user_request: userRequest,
        schematic_state: schematicStateRef.current || {},
        schematic_revision: Number(schematicRevision || schematicStateRef.current?.schematicRevision || 1),
        architecture_source_revision: Number(architectureSourceRevision || schematicStateRef.current?.architectureSourceRevision || 0),
        source_graph: schematicStateRef.current?.sourceGraph || {},
        architecture: architectureModel || {},
        validation_summary: schematicValidationSummary || {},
        existing_evidence: schematicEvidence?.attachments?.map((item) => item?.evidence_record || item).filter(Boolean) || [],
        attachments: requestAttachments,
        recent_patch_history: schematicPatchHistory,
      }),
    });
    if (!response.ok || !response.body) throw new Error(`Schematic Agent request failed: ${response.status}`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalData = null;
    streamLoop: while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line) continue;
        const packet = JSON.parse(line);
        if (packet.type === "progress") setProgressEvents((current) => mergeProgressEvent(current, packet.event));
        if (packet.type === "error") throw new Error(packet.error || "Schematic Agent planning failed");
        if (packet.type === "final") {
          finalData = packet.data;
          break streamLoop;
        }
      }
    }
    if (!finalData && buffer.trim()) {
      const packet = JSON.parse(buffer.trim());
      if (packet.type === "final") finalData = packet.data;
      else if (packet.type === "error") throw new Error(packet.error || "Schematic Agent planning failed");
    }
    try { await reader.cancel(); } catch { /* already closed */ }
    if (!finalData?.patch_program) throw new Error("Schematic Agent returned no patch program");
    return finalData;
  };

  const applyPendingSchematicPatch = async ({ allowUnsafe = false } = {}) => {
    if (!schematicPatchPreview || schematicPatchBusy) return;
    setSchematicPatchBusy(true);
    setError("");
    try {
      const result = schematicPatchPreview.isUndo
        ? await onUndoSchematicPatch?.({
            previewOnly: false,
            preview: schematicPatchPreview,
            historyRecord: schematicPatchPreview.historyRecord,
          })
        : await onApplySchematicPatch?.({
            patchProgram: schematicPatchPreview.patch_program,
            previewFingerprint: schematicPatchPreview.preview_fingerprint,
            userRequest: schematicPatchPreview.userRequest || "",
            allowUnsafe,
          });
      if (!result?.ok) throw new Error(result?.error || "The patch was not committed.");
      setMessages((current) => [...current, {
        role: "assistant",
        content: result.explanation || `Applied the schematic patch as revision ${result.schematic_revision_after}.`,
        assistantMode: "agent",
        resultSection: "schematic",
      }]);
      setSchematicPatchPreview(null);
    } catch (applyError) {
      setError(applyError?.message || "The schematic patch could not be applied.");
    } finally {
      setSchematicPatchBusy(false);
    }
  };

  const requestSystemChangePreview = async (userRequest, signal) => {
    if (!architectureModel || typeof architectureModel !== "object") return null;
    const response = await apiFetch(SYSTEM_CHANGE_PREVIEW_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal,
      body: JSON.stringify({
        workspace_id: workspaceId || sessionKey,
        architecture: architectureModel,
        design_revision: Number(architectureRevision || architectureModel?.architecture_revision || 1),
        user_request: userRequest,
        reasoning_mode: "hybrid_llm",
        artifacts: systemArtifacts,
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
    setMessages((current) => [...current, {
      role: "assistant",
      content: "Rejected the proposed system patch. The active project remains unchanged.",
      assistantMode: "agent",
      resultSection: "architecture",
    }]);
    setSystemPatchPreview(null);
  };

  const editSystemPatchRequest = () => {
    const requestText = systemPatchPreview?.user_request
      || systemPatchPreview?.impact_analysis?.request?.summary
      || systemPatchPreview?.system_patch?.intent_summary
      || "";
    setSystemPatchPreview(null);
    setInput(requestText);
  };

  const applyPendingSystemPatch = async () => {
    if (!systemPatchPreview || systemPatchBusy || systemPatchApplyingRef.current || systemPatchPreview.action === "undo") return;
    systemPatchApplyingRef.current = true;
    setSystemPatchBusy(true);
    setError("");
    try {
      const response = await apiFetch(SYSTEM_PATCH_APPLY_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workspace_id: workspaceId || sessionKey,
          architecture: architectureModel,
          design_revision: Number(architectureRevision || architectureModel?.architecture_revision || 1),
          impact_analysis: systemPatchPreview.impact_analysis,
          system_patch: systemPatchPreview.system_patch,
          user_request: systemPatchPreview.user_request || systemPatchPreview.impact_analysis?.request?.summary || systemPatchPreview.system_patch?.intent_summary || "",
          artifacts: systemArtifacts,
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload?.ok) {
        const error = new Error(payload?.error || payload?.message || "The system patch was not committed.");
        error.payload = payload;
        throw error;
      }
      await onApplySystemPatch?.(payload, systemPatchPreview);
      setMessages((current) => [...current, {
        role: "assistant",
        content: payload.message || `Applied the approved multidisciplinary patch as revision ${payload.design_revision_after}. Unrelated project work was preserved.`,
        assistantMode: "agent",
        resultSection: "architecture",
        designRevision: payload.design_revision_after,
      }]);
      setLastSystemPatchResult({ ...payload, preview: systemPatchPreview });
      setSystemPatchPreview(null);
    } catch (applyError) {
      const payload = applyError?.payload || {};
      if (payload.status === "revision_conflict") {
        setSystemPatchPreview((current) => current ? { ...current, status: "revision_conflict" } : current);
      }
      setError(applyError?.message || "The system patch could not be applied.");
    } finally {
      systemPatchApplyingRef.current = false;
      setSystemPatchBusy(false);
    }
  };

  const undoSystemPatch = async () => {
    if (systemPatchBusy || systemPatchApplyingRef.current || !architectureModel) return;
    systemPatchApplyingRef.current = true;
    const patchId = systemPatchPreview?.history_record?.patch_id || lastSystemPatchResult?.patch_id || "";
    setSystemPatchBusy(true);
    setError("");
    try {
      const response = await apiFetch(SYSTEM_PATCH_UNDO_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workspace_id: workspaceId || sessionKey,
          architecture: architectureModel,
          design_revision: Number(architectureRevision || architectureModel?.architecture_revision || 1),
          patch_id: patchId,
          artifacts: systemArtifacts,
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload?.ok) {
        const error = new Error(payload?.error || payload?.message || "The system patch could not be undone.");
        error.payload = payload;
        throw error;
      }
      await onUndoSystemPatch?.(payload);
      setMessages((current) => [...current, {
        role: "assistant",
        content: payload.message || "Restored the affected system state from before the last patch.",
        assistantMode: "agent",
        resultSection: "architecture",
        designRevision: payload.design_revision_after,
      }]);
      setSystemPatchPreview(null);
      setLastSystemPatchResult(null);
    } catch (undoError) {
      setError(undoError?.message || "The system patch could not be undone.");
    } finally {
      systemPatchApplyingRef.current = false;
      setSystemPatchBusy(false);
    }
  };

  const generateAndCommitSchematic = async ({
    userRequest,
    requestId,
    signal,
    architectureOverride = null,
    startedAt,
    requestMode = "agent",
    allowWorkingArchitecture = false,
    userConfirmedBlockerOverride = false,
    resumeSchematicRecovery = null,
  }) => {
    const targetArchitecture = architectureOverride || architectureModel;
    const recoveryWorkspaceId = workspaceId || sessionKey;
    writeSchematicGenerationRecovery({
      workspaceId: recoveryWorkspaceId,
      architectureRevision: Number(architectureRevision || targetArchitecture?.architecture_revision || 0),
      systemRevisionId: String(targetArchitecture?.system_revision_id || targetArchitecture?.current_system_revision_id || ""),
      checkpointId: String(resumeSchematicRecovery?.checkpointId || ""),
      architectureFingerprint: String(resumeSchematicRecovery?.architectureFingerprint || ""),
      requestId,
      userRequest,
      startedAt,
      status: "running",
    });
    setInterruptedSchematicRecovery(null);
    const generated = await generateSchematicFromArchitecture(
      userRequest,
      requestId,
      signal,
      targetArchitecture,
      {
        allowWorkingArchitecture,
        userConfirmedBlockerOverride,
        resumeRequested: Boolean(resumeSchematicRecovery?.checkpointId),
        resumeCheckpointId: String(resumeSchematicRecovery?.checkpointId || ""),
      },
    );
    let appliedState = null;
    let commitReceipt = null;
    if (generated.schematic_plan && generated.can_commit === true && generated.status === "complete_reviewable") {
      commitReceipt = await onApplyGeneratedSchematic?.(
        generated.schematic_plan,
        generated.compiled_architecture || generated.schematic_plan?.compiled_architecture || targetArchitecture,
        generated,
      );
      if (!commitReceipt || commitReceipt.ok === false) {
        throw new Error(commitReceipt?.error || "The complete-reviewable schematic could not be promoted to the canonical workspace revision.");
      }
      appliedState = commitReceipt.state || commitReceipt;
      schematicStateRef.current = appliedState || schematicStateRef.current;
    } else {
      const candidateReceipt = await onApplyWorkingSchematicCandidate?.(
        generated.schematic_plan || null,
        generated.compiled_architecture || generated.schematic_plan?.compiled_architecture || targetArchitecture,
        generated,
      );
      appliedState = candidateReceipt?.state || schematicStateRef.current;
      schematicStateRef.current = appliedState || schematicStateRef.current;
    }
    const completedElapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
    const diagnostics = generated.schematic_plan?.diagnostics || {};
    const unresolvedCount = Array.isArray(generated.schematic_plan?.unresolved_questions)
      ? generated.schematic_plan.unresolved_questions.length
      : 0;
    const unconnectedCount = Array.isArray(diagnostics.unconnected_parts)
      ? diagnostics.unconnected_parts.length
      : 0;
    const outcome = formatSchematicGenerationOutcome(generated);
    const commitSummary = generated.can_commit === true && generated.status === "complete_reviewable"
      ? "\n\nThe complete-reviewable candidate passed every deterministic release gate and was promoted to the canonical schematic revision."
      : generated.schematic_plan
        ? "\n\nThe best working schematic candidate remains visible, but it was not promoted. The previous canonical schematic is unchanged."
        : "\n\nNo renderable candidate was produced, so the previous canonical schematic remains unchanged.";
    setSchematicPatchPreview(null);
    setMessages((current) => [...current, {
      role: "assistant",
      content: `${outcome}${commitSummary}${unresolvedCount ? `\n${unresolvedCount} engineering question${unresolvedCount === 1 ? " remains" : "s remain"} for review.` : ""}${unconnectedCount ? `\n${unconnectedCount} part${unconnectedCount === 1 ? " is" : "s are"} flagged as unconnected.` : ""}`,
      elapsedSeconds: completedElapsedSeconds,
      assistantMode: requestMode,
      resultSection: workspaceSection,
      schematicGenerationResult: true,
      schematicGenerationStatus: generated.status || "unknown",
    }]);
    clearSchematicGenerationRecovery(recoveryWorkspaceId);
    setInterruptedSchematicRecovery(null);
    return { generated, appliedState, commitReceipt };
  };

  const sendMessage = async (text, options = {}) => {
    const trimmed = text.trim();
    if (!trimmed || loading) return;
    const requestMode = options.mode || mode;

    const baseMessages = options.resetConversation ? [makeWelcomeMessage(workspaceSection)] : messages;
    const requestAttachments = Array.isArray(options.attachments) ? options.attachments : pendingAttachments;
    const displayedText = String(options.displayText || trimmed).trim() || trimmed;
    const userMessage = { role: "user", content: displayedText, attachments: requestAttachments };
    const nextMessages = [...baseMessages, userMessage];

    setMessages(nextMessages);
    setInput("");
    setPendingAttachments([]);
    const startedAt = Date.now();
    const requestId = `arch_${startedAt}_${Math.random().toString(36).slice(2, 8)}`;
    setPromptStartTime(startedAt);
    setProgressEvents([]);
    setLoading(true);
    setError("");
    const controller = new AbortController();
    requestControllerRef.current = controller;

    try {
      const architectureBlockerCount = Number(architectureValidationSummary?.counts?.structural_blockers || 0);
      const pendingArchitectureProposal = architectureAuditorState?.pendingProposal || null;
      const approvalIntent = /^(?:apply|approve|yes|do it|commit|use that)(?:\s|[.!])*$/i.test(trimmed);
      const explicitAuditIntent = /\b(?:audit|auditor|blocker|structural issue|validator|validation finding|review current design|resolve (?:this |the )?issue|repair (?:this |the )?issue|why is .* blocking)\b/i.test(trimmed);
      const contextualRepairIntent = architectureBlockerCount > 0 && /\b(?:fix|resolve|repair|clear)\b/i.test(trimmed);
      if (requestMode === "agent" && workspaceSection === "architecture" && architectureModel && pendingArchitectureProposal && approvalIntent) {
        await onApplyArchitectureAuditProposal?.(pendingArchitectureProposal, { approvalMessage: trimmed });
        setMessages((current) => [...current, {
          role: "assistant",
          content: "Applying the dry-run-proven auditor change and rerunning the authoritative validator. The live result is shown below.",
          assistantMode: "agent",
          resultSection: "architecture",
        }]);
        return;
      }
      if (
        requestMode === "agent" &&
        workspaceSection === "architecture" &&
        architectureModel &&
        typeof onSendArchitectureAuditChat === "function" &&
        (explicitAuditIntent || contextualRepairIntent)
      ) {
        setProgressEvents((current) => mergeProgressEvent(current, {
          id: `architecture-audit-${requestId}`,
          type: "stage",
          status: "active",
          message: "Running the embedded architecture auditor",
          elapsed: 0,
        }));
        await onSendArchitectureAuditChat(trimmed);
        const completedElapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
        setMessages((current) => [...current, {
          role: "assistant",
          content: "The embedded auditor finished its review. Findings, a proven repair, or the exact unresolved input are shown in the architecture review card below.",
          elapsedSeconds: completedElapsedSeconds,
          assistantMode: "agent",
          resultSection: "architecture",
        }]);
        return;
      }

      if (
        requestMode === "agent" &&
        workspaceSection === "architecture" &&
        !options.resetConversation &&
        architectureModel &&
        Array.isArray(architectureModel.components) &&
        architectureModel.components.length
      ) {
        setProgressEvents((current) => mergeProgressEvent(current, {
          id: `system-impact-${requestId}`,
          type: "stage",
          status: "active",
          message: "Tracing requirement impacts across the current system",
          elapsed: 0,
        }));
        const impactPreview = await requestSystemChangePreview(trimmed, controller.signal);
        if (impactPreview) {
          const completedElapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
          setSystemPatchPreview(impactPreview);
          setLastSystemPatchResult(null);
          setMessages((current) => [...current, {
            role: "assistant",
            content: impactPreview.message || (impactPreview.action === "undo"
              ? "I prepared an undo preview. Review it before restoring the affected system state."
              : "I traced this change across requirements, mechanics, electronics, software, verification, and generated artifacts. Nothing has changed yet."),
            elapsedSeconds: completedElapsedSeconds,
            assistantMode: requestMode,
            resultSection: workspaceSection,
            systemPatchResult: true,
          }]);
          return;
        }
      }

      if (
        requestMode === "agent" &&
        workspaceSection === "schematic" &&
        (
          shouldGenerateSchematicFromArchitecture({
            action: options.action,
            userRequest: trimmed,
            schematicState: schematicStateRef.current,
            architecture: options.architecture || architectureModel,
          })
        )
      ) {
        await generateAndCommitSchematic({
          userRequest: trimmed,
          requestId,
          signal: controller.signal,
          architectureOverride: options.architecture || architectureModel,
          startedAt,
          requestMode,
          allowWorkingArchitecture: Boolean(options.allowWorkingArchitecture),
          userConfirmedBlockerOverride: Boolean(options.userConfirmedBlockerOverride),
          resumeSchematicRecovery: options.resumeSchematicRecovery || null,
        });
        return;
      }

      if (requestMode === "agent" && workspaceSection === "schematic") {
        const planned = await planSchematicPatch(trimmed, requestAttachments, requestId, controller.signal);
        const patchProgram = planned.patch_program || {};
        const commandType = patchProgram.command_type;
        const completedElapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));

        if (commandType === "regenerate_from_architecture") {
          await generateAndCommitSchematic({
            userRequest: trimmed,
            requestId: `${requestId}_recovery`,
            signal: controller.signal,
            architectureOverride: architectureModel,
            startedAt,
            requestMode,
          });
          return;
        }

        if (commandType === "undo_last_change") {
          const undoPreview = await onUndoSchematicPatch?.({ previewOnly: true });
          if (!undoPreview?.ok) throw new Error(undoPreview?.error || "There is no reversible schematic patch.");
          setSchematicPatchPreview(normalizeSchematicPatchPreview({ ...undoPreview, isUndo: true, historyRecord: undoPreview.historyRecord, userRequest: trimmed }));
          setMessages((current) => [...current, {
            role: "assistant",
            content: undoPreview.message || "I prepared an undo preview. Review it before restoring the previous affected state.",
            elapsedSeconds: completedElapsedSeconds,
            assistantMode: requestMode,
            resultSection: workspaceSection,
          }]);
          return;
        }

        if (commandType === "explain_last_change" || commandType === "clarification_required" || commandType === "no_change_required") {
          setSchematicPatchPreview(null);
          const fallbackMessage = commandType === "no_change_required"
            ? "The requested schematic state already exists, so no patch is required."
            : "There is no committed Schematic Agent change to explain yet.";
          const plannedMessage = planned.message || patchProgram.message || patchProgram.question || "";
          const responseContent = commandType === "clarification_required"
            ? formatSchematicAgentClarification({ program: patchProgram, plannedMessage, userRequest: trimmed })
            : (plannedMessage && plannedMessage.trim() !== trimmed ? plannedMessage : fallbackMessage);
          setMessages((current) => [...current, {
            role: "assistant",
            content: responseContent,
            elapsedSeconds: completedElapsedSeconds,
            assistantMode: requestMode,
            resultSection: workspaceSection,
          }]);
          return;
        }

        const preview = await requestSchematicPatchPreview(patchProgram, trimmed, controller.signal);
        setSchematicPatchPreview(preview);
        setMessages((current) => [...current, {
          role: "assistant",
          content: preview.safe_to_apply
            ? "I prepared a transactional patch preview. Nothing has changed yet. Review the affected parts, nets, validation result, and preserved content below."
            : preview.reason || "The proposed patch is not currently safe to apply.",
          elapsedSeconds: completedElapsedSeconds,
          assistantMode: requestMode,
          resultSection: workspaceSection,
          schematicPatchResult: true,
        }]);
        return;
      }

      const agentMessages = nextMessages.filter((m) => m.role === "user" || m.role === "assistant");
      const requestMessages =
        requestMode === "advisor"
          ? buildAdvisoryMessages(agentMessages, nodes, edges, workspaceSection, schematicState)
          : agentMessages;
      let designIntentRevision = normalizeDesignIntentRevision(
        options.designIntentRevision
          || architectureModel?.design_intent_revision
          || architectureModel?.canonical_model?.design_intent_revision
          || {},
      );
      if (!hasCompleteDesignIntentReference(designIntentRevision) || !designIntentRevision.committed) {
        setProgressEvents((current) => mergeProgressEvent(current, {
          id: `design-intent-${requestId}`,
          type: "stage",
          status: "active",
          message: "Validating and committing the authoritative design intent",
          elapsed: 0,
        }));
        const extractionRequest = {
          latest_message: authoritativeRequirements(requestMessages),
          conversation: requestMessages.slice(-8),
          existing_requirements: architectureModel?.requirements
            || architectureModel?.system_model?.requirements
            || [],
          project_id: architectureModel?.project_id
            || architectureModel?.system_model?.project_id
            || `architecture_${requestId}`,
          source_message_ids: requestMessages.map((message, index) => message.id || `message_${index + 1}`),
          previous_design_intent_revision: designIntentRevision.revision_id ? designIntentRevision : null,
          attachments: requestAttachments,
        };
        const { response: extractionResponse, payload: extractionPayload } = await postDesignIntentExtractionWithLegacyReview({
          url: REQUIREMENT_EXTRACTION_URL,
          payload: extractionRequest,
          signal: controller.signal,
          fetcher: apiFetch,
        });
        if (!extractionResponse.ok || extractionPayload?.ok === false) {
          throw new Error(extractionPayload?.error || "Maverick could not commit the design intent before architecture generation.");
        }
        designIntentRevision = normalizeDesignIntentRevision(extractionPayload?.design_intent_revision || {});
        if (!hasCompleteDesignIntentReference(designIntentRevision) || !designIntentRevision.committed) {
          throw new Error("Architecture generation requires an immutable committed design-intent revision.");
        }
      }
      const authoritativeRequest = attachDesignIntentReference({
        request_id: requestId,
        messages: requestMessages,
        attachments: requestAttachments,
        design_intent_revision: designIntentRevision,
      }, designIntentRevision);
      const res = await apiFetch(
        requestMode === "advisor" ? ADVISORY_STREAM_API_URL : STREAM_API_URL,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(
            requestMode === "advisor"
              ? authoritativeRequest
              : {
                  ...authoritativeRequest,
                  canvas: options.resetConversation
                    ? { nodes: [], edges: [] }
                    : {
                        nodes: nodes.map((n) => ({
                          id: n.id,
                          label: n.label,
                          type: n.type,
                          pins: n.pins,
                          x: n.x,
                          y: n.y,
                        })),
                        edges,
                      },
                  current_architecture: architectureModel && typeof architectureModel === "object" ? architectureModel : null,
                  architecture_operation: options.resetConversation ? "new" : "revise",
                },
          ),
          signal: controller.signal,
        },
      );

      if (!res.ok) {
        throw new Error(`Request failed: ${res.status}`);
      }

      if (!res.body) {
        throw new Error("Streaming response body was unavailable");
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finalData = null;
      let lastAppliedArchitectureFingerprint = "";
      let lastAppliedArchitectureSnapshot = null;

      const applyStreamArchitecture = (candidateData, message, { force = false } = {}) => {
        const candidateArchitecture = candidateData?.architecture || candidateData;
        if (!architectureHasUsableGraph(candidateArchitecture)) return false;
        const fingerprint = architectureStreamFingerprint(candidateArchitecture);
        if (!force && fingerprint && fingerprint === lastAppliedArchitectureFingerprint) return false;
        const applied = onApplyArchitecture?.(candidateArchitecture, null);
        if (applied !== false) {
          lastAppliedArchitectureFingerprint = fingerprint;
          lastAppliedArchitectureSnapshot = candidateArchitecture;
          if (architectureIsBlockedCandidate(candidateArchitecture)) {
            setBlockedArchitectureCandidate(candidateArchitecture);
          } else {
            setBlockedArchitectureCandidate(null);
          }
          setProgressEvents((current) => mergeProgressEvent(current, {
            id: `architecture-visible-${requestId}`,
            type: "stage",
            status: architectureIsBlockedCandidate(candidateArchitecture) ? "active" : "done",
            message: message || (architectureIsBlockedCandidate(candidateArchitecture)
              ? "Working architecture is visible; Maverick is continuing validation and repair"
              : "Architecture available"),
            elapsed: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
          }));
          return true;
        }
        return false;
      };

      const handlePacket = (packet) => {
        if (!packet || typeof packet !== "object") return false;

        if (packet.type === "progress") {
          setProgressEvents((current) => mergeProgressEvent(current, packet.event));
          return false;
        }

        if (packet.type === "candidate") {
          applyStreamArchitecture(
            packet.data,
            packet.message || "Working architecture is visible; Maverick is continuing validation and repair",
          );
          return false;
        }

        if (packet.type === "candidate_update") {
          applyStreamArchitecture(
            packet.data,
            packet.message || "Maverick updated the working architecture and is continuing closure",
          );
          return false;
        }

        if (packet.type === "final") {
          finalData = packet.data;
          if (finalData?.realization_checkpoint_id) {
            writeSchematicGenerationRecovery({
              workspaceId: workspaceId || sessionKey,
              architectureRevision: requestedArchitectureRevision,
              systemRevisionId: String(architecture?.system_revision_id || architecture?.current_system_revision_id || ""),
              architectureFingerprint: String(finalData.architecture_fingerprint || ""),
              checkpointId: String(finalData.realization_checkpoint_id || ""),
              requestId,
              userRequest,
              status: "completed_response",
            });
          }
          return true;
        }

        if (packet.type === "error") {
          if (architectureHasUsableGraph(lastAppliedArchitectureSnapshot)) {
            const interruptedArchitecture = {
              ...markArchitectureWorking(lastAppliedArchitectureSnapshot),
              design_status: "needs_structural_fix",
              candidate_state: "working_architecture",
              lifecycle_state: "working_architecture",
              status_label: "Working architecture — repair interrupted",
              background_repair_interrupted: true,
              repair_in_progress: false,
              recovery_exhausted: false,
              active_revision_replacement_allowed: false,
              buildable: false,
              commit_allowed: false,
              downstream_generation_allowed: false,
              workspace_display_allowed: true,
            };
            finalData = {
              mode: "architecture",
              design_status: "working_architecture",
              candidate_state: "working_architecture",
              lifecycle_state: "working_architecture",
              status_label: "Working architecture — repair interrupted",
              failure_type: "repair_interrupted",
              generation_failure_reason: "stream_ended_before_zero_blocker_release",
              background_repair_interrupted: true,
              commit_allowed: false,
              downstream_generation_allowed: false,
              workspace_display_allowed: true,
              message: "Maverick streamed a working architecture before generation stopped. The graph remains visible and editable, but it is not committed and downstream artifacts stay locked.",
              working_candidate_summary: {
                title: interruptedArchitecture?.title || "Working architecture",
                component_count: interruptedArchitecture?.components?.length || 0,
                connection_count: interruptedArchitecture?.connections?.length || 0,
                structural_blocker_count: interruptedArchitecture?.structural_blockers?.length || 0,
              },
              architecture: interruptedArchitecture,
            };
            setProgressEvents((current) => mergeProgressEvent(current, {
              id: `architecture-repair-paused-${requestId}`,
              type: "stage",
              status: "warning",
              message: "Generation stopped before zero-blocker release; the working candidate remains visible but uncommitted",
              elapsed: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
            }));
            return true;
          }
          throw new Error(packet.error || "Backend stream failed");
        }

        return false;
      };

      // A final NDJSON packet is authoritative. Do not wait for the HTTP
      // connection itself to close: development servers and reverse proxies can
      // leave a completed streaming response open even after the final payload
      // has arrived, which previously left the UI stuck on "Response ready".
      streamLoop: while (true) {
        const { done, value } = await reader.read();

        if (done) break;

        buffer += decoder.decode(value, { stream: true });

        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line) continue;

          if (handlePacket(JSON.parse(line))) {
            break streamLoop;
          }
        }
      }

      if (!finalData && buffer.trim()) {
        handlePacket(JSON.parse(buffer.trim()));
      }

      if (finalData) {
        // We already have the complete architecture. Cancel the remaining body
        // so the UI can apply it immediately instead of waiting on EOF.
        try {
          await reader.cancel();
        } catch {
          // Some browsers throw if the server has already closed the stream.
        }
      }

      if (!finalData) {
        throw new Error("Backend stream ended without final assistant data");
      }

      let reviewedArchitecture = finalData.architecture || null;
      let independentReview = null;
      if (architectureIsBlockedCandidate(reviewedArchitecture)) {
        setBlockedArchitectureCandidate(reviewedArchitecture);
      } else if (shouldApplyArchitectureResponse({ requestMode, finalData, architecture: reviewedArchitecture })) {
        setBlockedArchitectureCandidate(null);
      }
      const immediateArchitectureApplied = !AUTO_ARCHITECTURE_REVIEW && shouldApplyArchitectureResponse({
        requestMode,
        finalData,
        architecture: reviewedArchitecture,
      }) && applyStreamArchitecture(
        reviewedArchitecture,
        architectureIsBlockedCandidate(reviewedArchitecture)
          ? "Working architecture updated; unresolved blockers remain visible while Maverick finishes"
          : "Architecture available; review can be run on demand",
        // The final NDJSON packet is authoritative even when its component and
        // connection graph matches the last working snapshot. It carries the
        // canonical completion gate and downstream-release contract that the
        // earlier snapshot intentionally does not have.
        { force: true },
      );
      if (shouldRunIndependentArchitectureReview({
        requestMode,
        finalData,
        autoReview: AUTO_ARCHITECTURE_REVIEW,
      })) {
        setProgressEvents((current) => mergeProgressEvent(current, {
          id: `independent-review-${requestId}`,
          type: "stage",
          status: "active",
          message: "Launching a fresh zero-memory engineering reviewer",
          elapsed: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
        }));
        const reviewController = new AbortController();
        const abortReview = () => reviewController.abort();
        controller.signal.addEventListener("abort", abortReview, { once: true });
        const reviewTimeout = window.setTimeout(() => reviewController.abort(), 90000);
        try {
          const reviewResponse = await apiFetch(REVIEW_ORCHESTRATE_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              artifact_type: "architecture",
              architecture: finalData.architecture,
              design_revision: finalData.architecture?.architecture_revision || 1,
              user_requirements: authoritativeRequirements(nextMessages),
              // Generation gets one independent release review. Additional
              // cycles belong in the visible Auditor, not on the critical path
              // before the user can inspect the generated architecture.
              max_cycles: 1,
            }),
            signal: reviewController.signal,
          });
          const reviewPayload = await reviewResponse.json().catch(() => ({}));
          if (!reviewResponse.ok || reviewPayload?.ok === false) {
            throw new Error(reviewPayload?.message || reviewPayload?.error || `Independent review failed: ${reviewResponse.status}`);
          }
          independentReview = reviewPayload;
          reviewedArchitecture = reviewPayload.architecture || finalData.architecture;
          setProgressEvents((current) => mergeProgressEvent(current, {
            id: `independent-review-complete-${requestId}`,
            type: "stage",
            status: "done",
            message: reviewPayload.status === "approved"
              ? "Independent reviewer approved the architecture"
              : reviewPayload.status === "awaiting_user_approval"
                ? "Independent reviewer requested a user-approved redesign"
                : "Independent reviewer stopped with unresolved blockers",
            elapsed: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
          }));
        } catch (reviewError) {
          if (controller.signal.aborted) throw reviewError;
          independentReview = {
            status: "review_deferred",
            verdict: "pending",
            reviewer_summary: reviewError?.name === "AbortError"
              ? "The architecture is available now. The independent review exceeded 90 seconds and was deferred; rerun it from the Architecture Auditor."
              : `The architecture is available now. Independent review could not complete: ${reviewError?.message || "Unknown review error"}`,
            architecture: finalData.architecture,
          };
          reviewedArchitecture = finalData.architecture;
        } finally {
          window.clearTimeout(reviewTimeout);
          controller.signal.removeEventListener("abort", abortReview);
        }
      }

      if (architectureIsBlockedCandidate(reviewedArchitecture)) {
        setBlockedArchitectureCandidate(reviewedArchitecture);
      } else if (shouldApplyArchitectureResponse({ requestMode, finalData, architecture: reviewedArchitecture })) {
        setBlockedArchitectureCandidate(null);
      }

      const assistantText = finalData.message || "Here's what I suggest.";
      const reviewText = independentReview ? `\n\n${formatIndependentReviewOutcome(independentReview)}` : "";
      const completedElapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      setMessages((current) => [
        ...current,
        {
          role: "assistant",
          content: `${assistantText}${reviewText}`,
          elapsedSeconds: completedElapsedSeconds,
          architectureResult:
            requestMode === "agent" &&
            finalData.mode === "architecture" &&
            architectureHasUsableGraph(reviewedArchitecture),
          resultSection: workspaceSection,
          assistantMode: requestMode,
          independentReviewStatus: independentReview?.status || "",
        },
      ]);

      if (
        shouldApplyArchitectureResponse({ requestMode, finalData, architecture: reviewedArchitecture })
        && (!immediateArchitectureApplied || independentReview?.status !== "review_deferred")
      ) {
        const fingerprint = architectureStreamFingerprint(reviewedArchitecture);
        if (independentReview || !fingerprint || fingerprint !== lastAppliedArchitectureFingerprint) {
          onApplyArchitecture?.(reviewedArchitecture, independentReview);
          lastAppliedArchitectureFingerprint = fingerprint;
          lastAppliedArchitectureSnapshot = reviewedArchitecture;
        }
      }
    } catch (err) {
      const finalElapsed = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
      if (err?.name === "AbortError") {
        if (workspaceSection === "schematic") {
          clearSchematicGenerationRecovery(workspaceId || sessionKey);
          setInterruptedSchematicRecovery(null);
        }
        setMessages((current) => [
          ...current,
          {
            role: "assistant",
            content: "Response stopped.",
            elapsedSeconds: finalElapsed,
            stopped: true,
            assistantMode: requestMode,
          },
        ]);
      } else {
        const message = formatAssistantError(err);
        if (workspaceSection === "schematic") {
          setInterruptedSchematicRecovery(readSchematicGenerationRecovery(workspaceId || sessionKey));
          void onApplyWorkingSchematicCandidate?.(null, architectureModel, {
            status: schematicGenerationState?.status || "wiring_partial",
            progress: {
              ...(schematicGenerationState?.progress || {}),
              maverick_continuing_automatically: false,
            },
            message: `Generation stopped before canonical release: ${message} The best working candidate remains visible and the previous canonical schematic is unchanged.`,
            can_commit: false,
            working_candidate: true,
          });
        }
        setError(message);
        setProgressEvents((current) => [
          ...current,
          {
            id: `error-${Date.now()}`,
            type: "error",
            message,
            elapsed: finalElapsed,
            source: "frontend",
          },
        ]);
      }
    } finally {
      if (requestControllerRef.current === controller) requestControllerRef.current = null;
      setLoading(false);
      setPromptStartTime(null);
    }
  };

  useEffect(() => {
    const queuedId = queuedPrompt?.id;
    const queuedText = String(queuedPrompt?.prompt || "").trim();
    if (!visible || !open || loading || !queuedId || !queuedText) return;
    if (consumedQueuedPromptRef.current === queuedId) return;

    consumedQueuedPromptRef.current = queuedId;
    const queuedMode = queuedPrompt.mode === "advisor" ? "advisor" : "agent";
    onModeChange?.(queuedMode);
    onQueuedPromptConsumed?.(queuedId);
    sendMessage(queuedText, {
      resetConversation: Boolean(queuedPrompt.resetConversation),
      mode: queuedMode,
      action: queuedPrompt.action,
      architecture: queuedPrompt.architecture,
      displayText: queuedPrompt.displayPrompt,
      designIntentRevision: queuedPrompt.designIntentRevision,
      allowWorkingArchitecture: Boolean(queuedPrompt.allowWorkingArchitecture),
      userConfirmedBlockerOverride: Boolean(queuedPrompt.userConfirmedBlockerOverride),
    });
  }, [visible, open, loading, queuedPrompt, onQueuedPromptConsumed]);

  const stopThinking = () => {
    requestControllerRef.current?.abort();
  };

  const startResize = (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const startX = event.clientX;
    const startWidth = width;
    const move = (moveEvent) => {
      const next = Math.min(680, Math.max(280, startWidth + startX - moveEvent.clientX));
      onWidthChange?.(next);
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

  if (!visible) return null;

  return (
    <>
      <div className={`assistant-scrim ${open ? "is-open" : ""}`} aria-hidden="true" />

      {showToggle && !open && (
        <div className="assistant-toggle">
          <button type="button" aria-label="Open AI assistant" onClick={onToggle}>
            <Sparkles size={16} />
            <span>AI Assistant</span>
          </button>
        </div>
      )}

      <aside
        className={`assistant-panel ${open ? "is-open" : ""}`}
        aria-hidden={!open}
        style={{ width, maxWidth: "88vw" }}
      >
        <div
          className="assistant-panel-resize-handle"
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize architecture assistant"
          onPointerDown={startResize}
        />
        <div className="assistant-header">
          <div className="assistant-title">
            <Bot size={18} />
            <div ref={modeMenuRef} className="assistant-version-selector">
              <button
                type="button"
                className="assistant-version-trigger"
                onClick={() => setModeMenuOpen((open) => !open)}
                aria-expanded={modeMenuOpen}
              >
                <span>
                  {mode === "advisor"
                    ? workspaceSection === "schematic" ? "Schematic Advisor" : "Maverick Advisor"
                    : workspaceSection === "schematic" ? "Schematic Agent" : "Maverick Agent"}
                </span>
                <small>v1</small>
                <ChevronDown size={14} />
              </button>
              <p>
                {mode === "advisor"
                  ? "Answers without changing the design"
                  : workspaceSection === "schematic"
                  ? "Creates, verifies, and updates the editable schematic"
                  : "Builds and updates the current architecture"}
              </p>
              {modeMenuOpen ? (
                <div className="assistant-version-menu">
                  <button
                    type="button"
                    className={mode === "agent" ? "active" : ""}
                    onClick={() => { onModeChange?.("agent"); setModeMenuOpen(false); }}
                  >
                    <span><strong>{workspaceSection === "schematic" ? "Schematic Agent" : "Maverick Agent"}</strong><small>v1 · {workspaceSection === "schematic" ? "Place parts and generate traces" : "Build typed architecture"}</small></span>
                    {mode === "agent" ? <Check size={15} /> : null}
                  </button>
                  <button
                    type="button"
                    className={mode === "advisor" ? "active" : ""}
                    onClick={() => { onModeChange?.("advisor"); setModeMenuOpen(false); }}
                  >
                    <span><strong>{workspaceSection === "schematic" ? "Schematic Advisor" : "Maverick Advisor"}</strong><small>v1 · Questions and design guidance</small></span>
                    {mode === "advisor" ? <Check size={15} /> : null}
                  </button>
                </div>
              ) : null}
            </div>
          </div>
          <button type="button" className="assistant-close" aria-label="Close assistant" onClick={onToggle}>
            <ChevronRight size={18} />
          </button>
        </div>

        {workspaceSection === "schematic" && interruptedSchematicRecovery && !loading ? (
          <div className="assistant-recovery-banner" role="status">
            <div>
              <strong>Interrupted schematic generation can resume</strong>
              <p>Maverick saved the last working electrical checkpoint. Resume continues from that checkpoint instead of restarting part research.</p>
            </div>
            <button
              type="button"
              onClick={() => {
                const recovery = interruptedSchematicRecovery;
                clearSchematicGenerationRecovery(workspaceId || sessionKey);
                setInterruptedSchematicRecovery(null);
                void sendMessage(recovery?.userRequest || "Create a schematic from the current architecture", {
                  action: "generate_from_architecture",
                  displayText: "Resume interrupted schematic generation",
                  resumeSchematicRecovery: recovery,
                });
              }}
            >
              <RotateCcw size={14} /> Resume
            </button>
          </div>
        ) : null}

        <div
          className="assistant-messages"
          ref={scrollRef}
          onScroll={handleMessagesScroll}
        >
          {messages.map((message, index) => (
            <div key={index} className={`assistant-message-entry assistant-message-entry-${message.role}`}>
              {message.role === "assistant" && Number.isFinite(message.elapsedSeconds) ? (
                <div className="assistant-response-time">
                  Generated in {formatElapsed(message.elapsedSeconds)}
                </div>
              ) : null}
              <div className={`assistant-bubble assistant-bubble-${message.role}`}>
                {message.content}
                {Array.isArray(message.attachments) && message.attachments.length ? (
                  <div className="idea-message-attachments">
                    {message.attachments.map((attachment) => <span key={attachment.attachment_id}>{attachment.filename || "PDF"}</span>)}
                  </div>
                ) : null}
              </div>
            </div>
          ))}

          <GenerationLogBubble
            active={loading}
            elapsedSeconds={elapsedSeconds}
            events={progressEvents}
          />

          {error && <p className="assistant-error">{error}</p>}

          {workspaceSection === "architecture" ? (
            <div className="assistant-architecture-review-scroll-item">
              <ArchitectureReviewAgentCard
                architectureReady={Boolean(architectureModel && Array.isArray(architectureModel.components) && architectureModel.components.length)}
                downstreamReady={architectureAllowsDownstreamGeneration(architectureModel)}
                workingCandidate={blockedArchitectureCandidate}
                validationSummary={architectureValidationSummary}
                auditorState={architectureAuditorState}
                auditBusy={architectureAuditorBusy}
                generationBusy={loading}
                auditProgress={architectureAuditorProgress}
                auditElapsed={architectureAuditorElapsed}
                auditActivityLabel={architectureAuditorActivityLabel}
                onRunAudit={onRunArchitectureAudit}
                onResolveSafe={onResolveArchitectureIssues}
                onRecoverArchitecture={handleArchitectureRecovery}
                onProposeIssue={onProposeArchitectureIssue}
                onApplyProposal={onApplyArchitectureAuditProposal}
                onDismissProposal={onDismissArchitectureAuditProposal}
                onOpenIssues={onOpenArchitectureIssues}
                onDismissWorkingCandidate={() => setBlockedArchitectureCandidate(null)}
              />
            </div>
          ) : null}

          {workspaceSection === "schematic" ? (
            <div className="assistant-schematic-review-scroll-item">
              <SchematicReviewAgentCard
                hasSchematic={hasSchematic}
                generationState={schematicGenerationState}
                validationSummary={schematicValidationSummary}
                auditorState={schematicAuditorState}
                evidenceState={schematicEvidence}
                auditBusy={schematicAuditorBusy}
                auditProgress={schematicAuditorProgress}
                auditElapsed={schematicAuditorElapsed}
                auditActivityLabel={schematicAuditorActivityLabel}
                onRunAudit={onRunSchematicAudit}
                onResolveSafe={onResolveSafeSchematicIssues}
                onVerify={onVerifySchematic}
                verifyBusy={schematicVerifyBusy}
                verifyElapsed={schematicVerifyElapsed}
                generationBusy={loading}
                onRetryRealization={() => sendMessage(
                  "Retry automatic electrical realization from the current canonical architecture. Continue bounded convergence and preserve all deterministic release gates.",
                  {
                    mode: "agent",
                    action: "generate_from_architecture",
                    displayText: "Retry automatic electrical realization",
                  },
                )}
                onApplyEvidenceProposal={onApplySchematicEvidenceProposal}
                onDismissEvidenceProposal={onDismissSchematicEvidenceProposal}
                onUndoEvidenceProposal={onUndoSchematicEvidenceProposal}
                onOpenIssues={onOpenSchematicIssues}
              />
            </div>
          ) : null}
        </div>

        {workspaceSection === "architecture" && systemPatchPreview ? (
          <div className="assistant-system-patch-shell" role="region" aria-label="Proposed multidisciplinary system changes">
            <SystemPatchPreview
              preview={systemPatchPreview}
              currentRevision={architectureRevision}
              busy={systemPatchBusy}
              onApprove={applyPendingSystemPatch}
              onReject={rejectSystemPatch}
              onEdit={editSystemPatchRequest}
              onUndo={undoSystemPatch}
            />
          </div>
        ) : null}

        {workspaceSection === "architecture" && lastSystemPatchResult ? (
          <section className="assistant-system-patch-applied" role="status">
            <div>
              <Check size={16} />
              <span><strong>System patch applied</strong><small>Revision {lastSystemPatchResult.design_revision_after} · undo is available</small></span>
            </div>
            <button type="button" onClick={undoSystemPatch} disabled={systemPatchBusy}><RotateCcw size={14} /> Undo</button>
          </section>
        ) : null}

        {workspaceSection === "schematic" && schematicPatchPreview ? (
          <div className="assistant-patch-approval-shell" role="region" aria-label="Proposed schematic changes">
            <SchematicPatchPreview
              preview={schematicPatchPreview}
              busy={schematicPatchBusy}
              isUndo={Boolean(schematicPatchPreview.isUndo)}
              onApply={applyPendingSchematicPatch}
              onCancel={() => setSchematicPatchPreview(null)}
              onHighlight={() => onHighlightSchematicPatch?.(schematicPatchPreview)}
              onRequestRevision={() => {
                const requestText = schematicPatchPreview.userRequest || input;
                setSchematicPatchPreview(null);
                if (requestText) sendMessage(`${requestText}
Revise the plan to avoid the issues shown in the previous preview.`);
              }}
            />
          </div>
        ) : null}

        <div className="assistant-suggestions">
          {(mode === "advisor"
            ? workspaceSection === "schematic"
              ? ["Explain this schematic", "Check power paths", "What should I verify?"]
              : ["Explain current design", "Compare tradeoffs", "What should I verify?"]
            : workspaceSection === "schematic"
            ? ["Create a schematic", "Add a component", "Review schematic wiring"]
            : ["New architecture", "Review current design", "Add build constraints"]
          ).map((suggestion) => (
            <button
              key={suggestion}
              type="button"
              className="assistant-chip"
              disabled={loading}
              onClick={() => {
                if (workspaceSection === "architecture" && suggestion === "Review current design" && onRunArchitectureAudit) {
                  onRunArchitectureAudit();
                  return;
                }
                sendMessage(suggestion);
              }}
            >
              {suggestion}
            </button>
          ))}
        </div>

        <div className="assistant-input-row assistant-gpt-composer-shell">
          <AgentComposer
            value={input}
            onChange={setInput}
            onSubmit={() => sendMessage(input)}
            placeholder={
              mode === "advisor"
                ? workspaceSection === "schematic" ? "Ask about the current schematic" : "Ask about the current design"
                : workspaceSection === "schematic" ? "Describe the schematic change" : "Describe a change or new project"
            }
            attachments={pendingAttachments}
            onAttachmentsChange={setPendingAttachments}
            attachmentScope={`${workspaceSection}_${mode}_assistant`}
            attachmentOwnerId={sessionKey}
            disabled={loading}
            busy={loading}
            onStop={stopThinking}
            ariaLabel={workspaceSection === "schematic" ? "Message the schematic assistant" : "Message the architecture assistant"}
            className="assistant-gpt-composer"
          />
        </div>
      </aside>
    </>
  );
}
