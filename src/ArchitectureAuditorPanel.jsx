import { useEffect, useRef, useState } from "react";
import { AlertTriangle, LoaderCircle, RefreshCw, ShieldCheck, Wrench } from "lucide-react";
import {
  isAuditorApprovalIntent,
  isAuditorDismissIntent,
  normalizeAuditorState,
} from "./auditor.js";
import AgentComposer from "./AgentComposer";
import MaverickMark from "./MaverickMark";

function formatElapsed(totalSeconds) {
  const safe = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  return `${Math.floor(safe / 60)}:${String(safe % 60).padStart(2, "0")}`;
}

function humanize(value) {
  return String(value || "").replace(/[._-]+/g, " ").replace(/\s+/g, " ").trim().replace(/^./, (character) => character.toUpperCase());
}

export default function ArchitectureAuditorPanel({
  state,
  validationSummary,
  revision = 1,
  busy = false,
  onRunAudit,
  onResolveSafe,
  onRecoverArchitecture,
  onProposeOperation,
  onFocusIssue,
  onSendChat,
  onAttachmentsChange,
  onApplyChatProposal,
  onDismissChatProposal,
  onSelectDecision,
  chatElapsedSeconds = 0,
  activityLabel = "",
}) {
  const [chatInput, setChatInput] = useState("");
  const chatThreadRef = useRef(null);
  const auditor = normalizeAuditorState(state);
  const reviewRun = auditor.reviewRun && typeof auditor.reviewRun === "object" ? auditor.reviewRun : null;
  const fallbackIssues = Array.isArray(validationSummary?.issues) ? validationSummary.issues : [];
  const visibleIssues = [...fallbackIssues, ...auditor.issues]
    .map((issue, index) => typeof issue === "string"
      ? { id: `validator-${index}`, message: issue, severity: "verification" }
      : issue)
    .filter((issue) => issue && issue.resolution_state !== "dismissed")
    .filter((issue, index, items) => {
      const key = `${issue.issue_id || issue.id || issue.rule_id || "issue"}|${issue.subject_id || ""}|${issue.message || issue.detail || ""}`;
      return items.findIndex((candidate) => `${candidate.issue_id || candidate.id || candidate.rule_id || "issue"}|${candidate.subject_id || ""}|${candidate.message || candidate.detail || ""}` === key) === index;
    });
  const rawStructuralCount = Number(validationSummary?.counts?.structural_blockers ?? visibleIssues.filter((issue) => issue.blocking === true || String(issue.severity || "").includes("structural")).length);
  const issueRootIds = new Set(visibleIssues
    .filter((issue) => issue.blocking === true || String(issue.severity || "").includes("structural"))
    .map((issue) => issue.root_cause_id || issue.repair_group_id || `${issue.rule_id || issue.code || issue.id || "issue"}|${issue.subject_id || "architecture"}`));
  const structuralCount = Number(
    validationSummary?.root_cause_counts?.structural_blockers
    ?? validationSummary?.root_cause_counts?.root_causes
    ?? validationSummary?.root_cause_groups?.length
    ?? issueRootIds.size
    ?? rawStructuralCount
  ) || rawStructuralCount;
  const verificationCount = Number(validationSummary?.counts?.verification_items ?? validationSummary?.counts?.verification ?? visibleIssues.filter((issue) => !(issue.blocking === true || String(issue.severity || "").includes("structural"))).length);
  const safeRepairCount = visibleIssues.filter((issue) => issue.category === "automatically_repairable" || (Array.isArray(issue.proposed_operations) && issue.proposed_operations.length)).length;

  useEffect(() => {
    const thread = chatThreadRef.current;
    if (!thread) return;
    window.requestAnimationFrame(() => { thread.scrollTop = thread.scrollHeight; });
  }, [auditor.chatMessages.length, auditor.status, busy]);

  const submitChat = () => {
    const value = chatInput.trim();
    if (!value || busy) return;
    setChatInput("");
    if (auditor.pendingProposal && isAuditorApprovalIntent(value)) {
      onApplyChatProposal?.(auditor.pendingProposal, { approvalMessage: value });
      return;
    }
    if (auditor.pendingProposal && isAuditorDismissIntent(value)) {
      onDismissChatProposal?.({ dismissalMessage: value });
      return;
    }
    onSendChat?.(value);
  };

  return (
    <div className="architecture-auditor-panel auditor-agent-only">
      <section className={`auditor-inline-controls ${structuralCount ? "has-blockers" : "is-clear"}`}>
        <div className="auditor-inline-summary">
          <span className="auditor-inline-icon">{structuralCount ? <AlertTriangle size={16} /> : <ShieldCheck size={16} />}</span>
          <div><strong>{structuralCount ? `${structuralCount} root-cause issue${structuralCount === 1 ? "" : "s"}` : "No structural blockers"}</strong><small>{rawStructuralCount > structuralCount ? `${rawStructuralCount} validator findings · ` : ""}{verificationCount} verification item{verificationCount === 1 ? "" : "s"} · revision {revision}</small></div>
        </div>
        <div className="auditor-inline-actions">
          <button type="button" className="secondary" disabled={busy} onClick={onRunAudit}><RefreshCw size={14} />{reviewRun ? "Rerun review" : "Run review"}</button>
          <button type="button" className="primary" disabled={busy || (!visibleIssues.length && !safeRepairCount)} onClick={onResolveSafe}><Wrench size={14} />Resolve safe issues</button>
          {structuralCount ? <button type="button" className="secondary" disabled={busy} onClick={onRecoverArchitecture}><RefreshCw size={14} />Manual recovery</button> : null}
        </div>
        {visibleIssues.length ? (
          <div className="auditor-inline-issues">
            {visibleIssues.slice(0, 6).map((issue, index) => (
              <article key={issue.issue_id || issue.id || `auditor-inline-${index}`} className={issue.blocking === true || String(issue.severity || "").includes("structural") ? "is-blocking" : "is-verification"}>
                <button type="button" className="auditor-inline-issue-copy" onClick={() => onFocusIssue?.(issue)}>
                  <strong>{issue.title || issue.rule_id || issue.code || "Architecture issue"}</strong>
                  <span>{issue.message || issue.detail || issue.explanation || "Review the affected architecture element."}</span>
                </button>
                <button type="button" className="auditor-inline-fix" disabled={busy} onClick={() => onProposeOperation?.(issue)}><Wrench size={13} />Prepare fix</button>
              </article>
            ))}
            {visibleIssues.length > 6 ? <small className="auditor-inline-more">Showing 6 of {visibleIssues.length} findings. Run the review to refresh the full set.</small> : null}
          </div>
        ) : null}
      </section>
      <section className="auditor-chat-card is-bottom is-agent-only">
        <div className="auditor-chat-heading">
          <div>
            <MaverickMark className="auditor-chat-mark" />
            <div>
              <strong>Ask the Auditor</strong>
              <span>{reviewRun
                ? `Independent zero-memory review · ${humanize(reviewRun.status || reviewRun.verdict)} · ${(reviewRun.cycles || []).length} fresh cycle${(reviewRun.cycles || []).length === 1 ? "" : "s"}`
                : `Grounded in architecture revision ${revision}, the current validator state, and uploaded datasheets`}</span>
            </div>
          </div>
          {busy ? <em>{formatElapsed(chatElapsedSeconds)}</em> : null}
        </div>

        <div ref={chatThreadRef} className={`schematic-review-thread auditor-chat-thread ${auditor.chatMessages.length || auditor.status === "chatting" ? "has-messages" : "is-empty"}`}>
          {auditor.chatMessages.length ? auditor.chatMessages.map((message, index) => (
            message.role === "user" ? (
              <div className="idea-message-row idea-message-user" key={message.id || `auditor-user-${index}`}>
                <div className="idea-user-bubble">
                  {message.content}
                  {Array.isArray(message.attachments) && message.attachments.length ? <div className="auditor-message-attachments">{message.attachments.map((item) => <span key={item.attachment_id}>{item.filename || "PDF"}</span>)}</div> : null}
                </div>
              </div>
            ) : (
              <div className="idea-message-row idea-message-assistant" key={message.id || `auditor-assistant-${index}`}>
                <div className="idea-assistant-avatar"><MaverickMark className="idea-avatar-mark" /></div>
                <div className="idea-assistant-body">
                  {Number.isFinite(message.elapsedSeconds) ? <div className="idea-response-time">Thought for {formatElapsed(message.elapsedSeconds)}</div> : null}
                  <div className="idea-assistant-copy">{message.content}</div>
                </div>
              </div>
            )
          )) : <div className="auditor-chat-placeholder"><MaverickMark /><strong>Review and repair the architecture</strong><p>Run a fresh audit above, select Prepare fix on a finding, or ask the agent to explain and draft a bounded repair.</p></div>}

          {busy ? (
            <div className="idea-message-row idea-message-assistant schematic-review-thinking-row" aria-live="polite">
              <div className="idea-assistant-avatar is-loading"><LoaderCircle size={16} /></div>
              <div className="idea-thinking"><div className="idea-thinking-heading"><span className="idea-thinking-shimmer">Working</span><span>{formatElapsed(chatElapsedSeconds)}</span></div><p>{activityLabel || "Checking the current architecture, validator issues, and attached evidence"}</p></div>
            </div>
          ) : null}
        </div>

        {auditor.recoveryReplanRequired && !auditor.pendingDecision && !auditor.pendingProposal ? (
          <div className="auditor-chat-decision">
            <div className="auditor-chat-decision-heading"><strong>Recovery snapshot expired</strong><span>Revision {revision}</span></div>
            <p>The full recovery candidate is intentionally not stored in browser project memory. Select Prepare fix on the blocker again to generate and validate a fresh snapshot against the current revision.</p>
          </div>
        ) : null}

        {auditor.pendingDecision ? (
          <div className="auditor-chat-decision">
            <div className="auditor-chat-decision-heading">
              <strong>{auditor.pendingDecision.title || "Architecture redesign required"}</strong>
              <span>Revision {auditor.pendingDecision.base_revision || revision}</span>
            </div>
            <p>{auditor.pendingDecision.summary || "Choose a bounded redesign to resolve the blocker."}</p>
            {Array.isArray(auditor.pendingDecision.blockers) && auditor.pendingDecision.blockers.length ? (
              <div className="auditor-chat-decision-blockers">
                {auditor.pendingDecision.blockers.slice(0, 3).map((blocker, index) => (
                  <span key={blocker.rule_id || `decision-blocker-${index}`}><b>{blocker.rule_id || "Blocker"}</b>{blocker.explanation ? ` — ${blocker.explanation}` : ""}</span>
                ))}
              </div>
            ) : null}
            <div className="auditor-chat-decision-options">
              {(auditor.pendingDecision.options || []).map((option, index) => {
                const recommended = option.recommended || option.id === auditor.pendingDecision.recommended_option_id;
                const isRecovery = option?.operation?.operation === "replace_architecture_snapshot";
                const recoverySummary = option?.candidate_summary || {};
                return (
                  <button
                    key={option.id || `redesign-option-${index}`}
                    type="button"
                    className={recommended ? "is-recommended" : ""}
                    disabled={busy}
                    onClick={() => onSelectDecision?.(option, auditor.pendingDecision)}
                  >
                    <span><strong>{option.label || `Option ${index + 1}`}</strong>{recommended ? <em>Recommended</em> : null}</span>
                    <p>{option.summary || option.rationale || "Review this architecture redesign."}</p>
                    {isRecovery ? <small>{Number(recoverySummary.before_structural_blockers || 0)} → {Number(recoverySummary.after_structural_blockers || 0)} structural blockers · explicit approval required</small> : null}
                    {Array.isArray(option.tradeoffs) && option.tradeoffs.length ? <small>{option.tradeoffs.slice(0, 2).join(" · ")}</small> : null}
                    <b>{isRecovery ? "Review recovery snapshot" : "Review this redesign"}</b>
                  </button>
                );
              })}
            </div>
            {Array.isArray(auditor.pendingDecision.unresolved_questions) && auditor.pendingDecision.unresolved_questions.length ? (
              <details><summary>Open engineering questions</summary><ul>{auditor.pendingDecision.unresolved_questions.map((item, index) => <li key={`decision-question-${index}`}>{item}</li>)}</ul></details>
            ) : null}
          </div>
        ) : null}

        {auditor.pendingProposal ? (
          <div className="auditor-chat-proposal">
            <strong>{auditor.pendingProposal.operation?.operation === "replace_architecture_snapshot" ? "Validator-proven architecture recovery" : "Dry-run proven change"}</strong>
            <p>{auditor.pendingProposal.operation?.decision_summary || auditor.pendingProposal.operation?.reason || "A bounded operation is ready for approval."}</p>
            <code>{humanize(auditor.pendingProposal.operation?.operation)}{auditor.pendingProposal.operation?.operation === "architecture_patch" ? ` · ${(auditor.pendingProposal.operation?.operations || []).length} edits` : ""}</code>
            {auditor.pendingProposal.preview ? (
              <small>
                Validator preview: {auditor.pendingProposal.preview.before_counts?.structural_blockers ?? "?"} → {auditor.pendingProposal.preview.after_counts?.structural_blockers ?? "?"} blockers. The project remains unchanged until approval.
              </small>
            ) : null}
            <div><button type="button" disabled={busy} onClick={() => onApplyChatProposal?.(auditor.pendingProposal)}>{auditor.pendingProposal.operation?.operation === "replace_architecture_snapshot" ? "Apply architecture recovery" : "Apply proven fix"}</button><button type="button" className="secondary" disabled={busy} onClick={onDismissChatProposal}>Not now</button></div>
          </div>
        ) : null}

        <AgentComposer
          value={chatInput}
          onChange={setChatInput}
          onSubmit={submitChat}
          placeholder="Ask about an issue or request a repair"
          attachments={auditor.attachments}
          onAttachmentsChange={onAttachmentsChange}
          attachmentScope="architecture_auditor"
          attachmentOwnerId={`architecture_revision_${revision}`}
          disabled={busy}
          busy={busy}
          ariaLabel="Ask the architecture auditor"
          className="architecture-auditor-composer"
        />
      </section>
    </div>
  );
}
