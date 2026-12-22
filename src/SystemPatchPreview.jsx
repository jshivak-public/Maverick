import { AlertTriangle, Check, ChevronDown, ChevronUp, GitPullRequestArrow, Pencil, RotateCcw, ShieldCheck, X } from "lucide-react";
import { useState } from "react";
import {
  SYSTEM_PATCH_SECTIONS,
  formatSystemPatchValue,
  groupSystemPatchChanges,
  humanizeSystemPatchToken,
  impactTypeLabel,
  systemPatchApplyBlockReason,
  systemPatchCanApply,
  systemPatchPreviewSummary,
} from "./systemPatch";

function normalizeQuestionItem(item) {
  if (item && typeof item === "object" && !Array.isArray(item)) {
    return {
      title: item.summary || item.question || item.message || "Clarification required",
      detail: item.impact || item.rationale || item.reason || "",
    };
  }

  const raw = String(item || "").trim();
  if (!raw) return { title: "Clarification required", detail: "" };

  // Older backend snapshots occasionally persisted Python-dict-like strings.
  // Extract the human-readable fields rather than exposing raw serialized data.
  const summary = raw.match(/["']summary["']\s*:\s*["']([^"']+)["']/i)?.[1];
  const impact = raw.match(/["']impact["']\s*:\s*["']([^"']+)["']/i)?.[1];
  if (summary || impact) return { title: summary || "Clarification required", detail: impact || "" };

  return { title: raw, detail: "" };
}

function QuestionRow({ item }) {
  const question = normalizeQuestionItem(item);
  return (
    <li>
      <AlertTriangle size={14} />
      <span>
        <strong>{question.title}</strong>
        {question.detail ? <small>{question.detail}</small> : null}
      </span>
    </li>
  );
}

function ChangeCard({ change }) {
  const hasDiff = change.before !== undefined || change.after !== undefined;
  return (
    <article className={`system-patch-change impact-${change.impact_type || "unknown"}`}>
      <div className="system-patch-change-heading">
        <strong>{change.summary || "Affected system element"}</strong>
        <span>{impactTypeLabel(change.impact_type)}</span>
      </div>
      {hasDiff ? (
        <div className="system-patch-diff">
          <span>{formatSystemPatchValue(change.before)}</span>
          <b>→</b>
          <span>{formatSystemPatchValue(change.after)}</span>
        </div>
      ) : null}
      {change.rationale ? <p>{change.rationale}</p> : null}
      <div className="system-patch-change-meta">
        {change.verification_required ? <em>Verification required</em> : null}
        {change.requires_user_decision ? <em>User decision required</em> : null}
        {Number.isFinite(Number(change.confidence)) ? <small>{Math.round(Number(change.confidence) * 100)}% confidence</small> : null}
        {(change.artifact_impacts || []).map((artifact) => (
          <small key={artifact}>Affects {String(artifact).replaceAll("_", " ")}</small>
        ))}
      </div>
    </article>
  );
}


function SynchronizationPlan({ plan }) {
  if (!plan?.revision_label) return null;
  const proposed = plan.proposed_values || {};
  const values = [
    ["Payload", proposed.payload_lb != null ? `${proposed.payload_lb} lb` : null],
    ["Motor", proposed.motor?.exact_part],
    ["Motor current", proposed.maximum_motor_current_a_per_channel != null ? `${proposed.maximum_motor_current_a_per_channel} A/channel` : null],
    ["Driver", proposed.motor_driver?.exact_part],
    ["Battery", proposed.battery?.exact_part],
    ["Battery capacity", proposed.battery?.capacity_ah != null ? `${proposed.battery.capacity_ah} Ah` : null],
    ["Fuse / main wire", proposed.protection ? `${proposed.protection.fuse_rating_a} A / ${proposed.protection.main_wire_awg} AWG` : null],
    ["Projected total", proposed.projected_total_usd != null ? `$${proposed.projected_total_usd}` : null],
  ].filter(([, value]) => value);
  return (
    <section className="system-patch-sync-plan">
      <div className="system-patch-sync-heading">
        <div>
          <span>Atomic synchronized revision</span>
          <strong>{plan.revision_label}</strong>
        </div>
        <ShieldCheck size={18} />
      </div>
      <div className="system-patch-sync-values">
        {values.map(([label, value]) => <div key={label}><span>{label}</span><strong>{value}</strong></div>)}
      </div>
      <div className="system-patch-sync-artifacts">
        {(plan.artifacts || []).map((artifact) => (
          <div key={artifact.artifact}>
            <Check size={14} />
            <div><strong>{humanizeSystemPatchToken(artifact.artifact)}</strong><p>{artifact.summary}</p></div>
            <span>{humanizeSystemPatchToken(artifact.status)}</span>
          </div>
        ))}
      </div>
    </section>
  );
}

function ArtifactRow({ artifact }) {
  return (
    <div className="system-patch-artifact-row">
      <div>
        <strong>{humanizeSystemPatchToken(artifact.artifact || "artifact")}</strong>
        <p>{artifact.reason || "Affected by the proposed change."}</p>
      </div>
      <span>{humanizeSystemPatchToken(artifact.status || "requires_review")}</span>
    </div>
  );
}

export default function SystemPatchPreview({
  preview,
  currentRevision,
  busy = false,
  onApprove,
  onReject,
  onEdit,
  onUndo,
  error = "",
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [requestOpen, setRequestOpen] = useState(false);
  const summary = systemPatchPreviewSummary(preview);
  if (!summary) return null;

  if (preview.action === "undo") {
    return (
      <section className="system-patch-preview is-undo">
        <header>
          <div>
            <span className="system-patch-kicker">Undo multidisciplinary patch</span>
            <h3>{summary.title}</h3>
            <p>Restore only the affected system fragments from revision {summary.baseRevision}.</p>
          </div>
          <RotateCcw size={20} />
        </header>
        <div className="system-patch-preview-actions">
          <button type="button" className="secondary" onClick={onReject} disabled={busy}><X size={15} /> Cancel</button>
          <button type="button" className="primary" onClick={onUndo} disabled={busy || !preview.undo_available}>
            <RotateCcw size={15} /> {busy ? "Restoring…" : "Undo patch"}
          </button>
        </div>
      </section>
    );
  }

  const groups = groupSystemPatchChanges(preview);
  const canApply = systemPatchCanApply(preview, currentRevision);
  const applyBlockReason = systemPatchApplyBlockReason(preview, currentRevision);
  const conflict = Number(summary.baseRevision) !== Number(currentRevision);

  return (
    <section className={`system-patch-preview ${conflict ? "has-conflict" : ""}`}>
      <header className="system-patch-hero">
        <span className="system-patch-hero-icon" aria-hidden="true"><GitPullRequestArrow size={20} /></span>
        <div className="system-patch-hero-copy">
          <div className="system-patch-kicker-row">
            <span className="system-patch-kicker">Proposed system change</span>
            <span className="system-patch-baseline-badge">Baseline unchanged</span>
          </div>
          <h3>{summary.title}</h3>
          <p>Review the bounded impact before Maverick updates the architecture and synchronized artifacts.</p>
          <div className="system-patch-header-meta" aria-label="Change preview scope">
            <span>Revision {summary.baseRevision}</span>
            <span>{summary.domainCount} domain{summary.domainCount === 1 ? "" : "s"}</span>
            <span>{summary.artifactCount} artifact{summary.artifactCount === 1 ? "" : "s"}</span>
            <span>{summary.verificationCount} verification item{summary.verificationCount === 1 ? "" : "s"}</span>
          </div>
          {preview.impact_analysis?.request?.preserved_requirement_ids?.length ? (
            <p className="system-patch-preserved-constraints">
              Preserve: {preview.impact_analysis.request.preserved_requirement_ids.map(humanizeSystemPatchToken).join(", ")}
            </p>
          ) : null}
        </div>
        <span className={`system-patch-hero-status ${conflict ? "is-conflict" : ""}`} title={conflict ? "Revision conflict" : "Ready for review"}>
          {conflict ? <AlertTriangle size={18} /> : <ShieldCheck size={18} />}
        </span>
      </header>

      {summary.requestText && summary.requestText !== summary.title ? (
        <section className={`system-patch-request-card ${requestOpen ? "is-open" : ""}`}>
          <div className="system-patch-request-heading">
            <div>
              <span>Original request</span>
              <strong>{requestOpen ? "Full change specification" : "Full specification preserved"}</strong>
            </div>
            <button type="button" onClick={() => setRequestOpen((open) => !open)} aria-expanded={requestOpen}>
              {requestOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
              {requestOpen ? "Collapse" : "View full request"}
            </button>
          </div>
          <p>{summary.requestText}</p>
        </section>
      ) : null}

      <div className="system-patch-summary-grid" aria-label="Impact summary">
        <div className={`risk-${String(summary.riskLevel || "medium").toLowerCase()}`}><span>Risk level</span><strong>{summary.riskLevel}</strong></div>
        <div><span>Patch operations</span><strong>{summary.operationCount}</strong></div>
        <div className={summary.unresolvedCount ? "needs-attention" : "is-clear"}><span>Unresolved</span><strong>{summary.unresolvedCount}</strong></div>
        <div className="is-protected"><span>Trusted baseline</span><strong>Unchanged</strong></div>
      </div>

      <SynchronizationPlan plan={preview.synchronization_plan} />

      {conflict ? (
        <div className="system-patch-warning">
          <AlertTriangle size={15} />
          <span>This preview was generated for revision {summary.baseRevision}, but the project is now revision {currentRevision}. Re-submit the request to re-evaluate it.</span>
        </div>
      ) : null}

      {!canApply && !conflict && applyBlockReason ? (
        <div className="system-patch-warning" role="alert" id="system-patch-apply-block-reason">
          <AlertTriangle size={15} />
          <span>Cannot apply yet: {applyBlockReason}</span>
        </div>
      ) : null}

      <div className="system-patch-sections">
        {SYSTEM_PATCH_SECTIONS.map((section) => {
          const items = groups[section.id] || [];
          if (!items.length) return null;
          return (
            <section key={section.id} className="system-patch-domain-section">
              <div className="system-patch-section-title">
                <strong>{section.label}</strong>
                <span>{items.length}</span>
              </div>
              {items.map((change) => <ChangeCard key={change.id} change={change} />)}
            </section>
          );
        })}

        {preview.impact_analysis?.affected_artifacts?.length ? (
          <section className="system-patch-domain-section">
            <div className="system-patch-section-title"><strong>Generated artifacts</strong><span>{preview.impact_analysis.affected_artifacts.length}</span></div>
            {preview.impact_analysis.affected_artifacts.map((artifact) => <ArtifactRow key={artifact.artifact} artifact={artifact} />)}
          </section>
        ) : null}

        {preview.impact_analysis?.unaffected_artifacts?.length ? (
          <section className="system-patch-domain-section system-patch-preserved-section">
            <div className="system-patch-section-title"><strong>Preserved / no change</strong><span>{preview.impact_analysis.unaffected_artifacts.length}</span></div>
            {preview.impact_analysis.unaffected_artifacts.map((artifact) => <ArtifactRow key={artifact.artifact} artifact={artifact} />)}
          </section>
        ) : null}

        {preview.impact_analysis?.unresolved_questions?.length ? (
          <section className="system-patch-domain-section">
            <div className="system-patch-section-title"><strong>Verification and unresolved questions</strong><span>{preview.impact_analysis.unresolved_questions.length}</span></div>
            <ul className="system-patch-question-list">
              {preview.impact_analysis.unresolved_questions.map((item, index) => (
                <QuestionRow key={item?.id || `${index}-${String(item?.summary || item).slice(0, 40)}`} item={item} />
              ))}
            </ul>
          </section>
        ) : null}
      </div>

      {error ? (
        <div className="system-patch-warning system-patch-apply-error" role="alert">
          <AlertTriangle size={15} />
          <span><strong>System update failed.</strong> {error}</span>
        </div>
      ) : null}

      <button type="button" className="system-patch-details-toggle" onClick={() => setDetailsOpen((open) => !open)}>
        {detailsOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
        Technical patch details
      </button>
      {detailsOpen ? (
        <pre className="system-patch-operation-json">{JSON.stringify(preview.system_patch, null, 2)}</pre>
      ) : null}

      <div className="system-patch-preview-actions">
        <button type="button" className="secondary" onClick={onReject} disabled={busy}><X size={15} /> Reject</button>
        <button type="button" className="secondary" onClick={onEdit} disabled={busy}><Pencil size={15} /> Edit request</button>
        <button
          type="button"
          className="primary"
          onClick={onApprove}
          disabled={busy || !canApply}
          title={!canApply ? applyBlockReason : "Apply the complete validated patch"}
          aria-describedby={!canApply && applyBlockReason ? "system-patch-apply-block-reason" : undefined}
        >
          <Check size={15} /> {busy ? "Updating system…" : "Update system"}
        </button>
      </div>
    </section>
  );
}
