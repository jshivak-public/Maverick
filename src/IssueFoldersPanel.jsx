import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FileSearch,
  Folder,
  LoaderCircle,
  MapPin,
  RefreshCw,
  Search,
  ShieldAlert,
  Wrench,
} from "lucide-react";

const FOLDERS = [
  { id: "power", label: "Power and ground", icon: ShieldAlert, test: /POWER|GROUND|GND|RETURN|VOLT|SUPPLY|RAIL|POLAR|BATTERY|VBAT/i },
  { id: "routing", label: "Connectivity and routing", icon: MapPin, test: /TRACE|ROUTE|WIRE|NET|CONNECT|DANGL|ORPHAN|ENDPOINT/i },
  { id: "protocol", label: "Interfaces and protocols", icon: Folder, test: /I2C|SPI|UART|CAN|USB|RF|VIDEO|ANALOG|PWM|INTERFACE|PROTOCOL/i },
  { id: "support", label: "Components and support circuitry", icon: Wrench, test: /SUPPORT|DECOUP|PULLUP|PULL-UP|TERMINATION|COMPONENT|PIN|PACKAGE|PART/i },
  { id: "evidence", label: "Evidence and verification", icon: FileSearch, test: /EVIDENCE|DATASHEET|VERIFY|UNCERTAIN|REVIEW|RATING|CURRENT|THERMAL/i },
  { id: "mechanical", label: "Mechanical and build checks", icon: AlertTriangle, test: /MECHANICAL|MOUNT|ENCLOSURE|BUILD|PHYSICAL|TEST/i },
];

function text(value) {
  return String(value ?? "").trim();
}

function formatElapsed(totalSeconds) {
  const safe = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  return `${Math.floor(safe / 60)}:${String(safe % 60).padStart(2, "0")}`;
}

function normalizeIssue(issue, source = "validator", index = 0) {
  const severity = text(issue?.severity || issue?.level || "verification");
  const code = text(issue?.code || issue?.rule_id || issue?.id || `ISSUE.${index + 1}`);
  const subjectId = text(issue?.subjectId || issue?.subject_id || issue?.subject_ids?.[0] || "");
  const subjectLabel = text(issue?.subjectLabel || issue?.subject_label || issue?.subject || subjectId || "General");
  return {
    ...issue,
    id: text(issue?.issue_id || issue?.id || `${source}:${code}:${index}`),
    code,
    severity,
    subjectId,
    subjectLabel,
    message: text(issue?.message || issue?.detail || "Review this design issue."),
    source,
    category: text(issue?.category || issue?.repairability || ""),
    evidenceState: text(issue?.evidence_state || ""),
    reasoning: text(issue?.reasoning_summary || issue?.reason || ""),
  };
}

function folderForIssue(issue) {
  const haystack = `${issue.code} ${issue.message} ${issue.subjectLabel} ${issue.category}`;
  return FOLDERS.find((folder) => folder.test.test(haystack))?.id || "other";
}

function issueKey(issue) {
  return `${issue.code}|${issue.subjectId}|${issue.message}`.toLowerCase();
}

function isBlockingIssue(issue) {
  const severity = text(issue?.severity || issue?.level).toLowerCase().replace(/[\s-]+/g, "_");
  return issue?.blocking === true
    || issue?.blocks_buildability === true
    || ["structural", "structural_blocker", "structural_blockers", "blocker", "blocking", "error", "critical"].includes(severity);
}

function IssueCard({ issue, onFocus, onResolve }) {
  const [open, setOpen] = useState(false);
  const blocking = isBlockingIssue(issue);
  return (
    <article className={`issue-folder-card ${blocking ? "is-blocking" : "is-verification"}`}>
      <button type="button" className="issue-folder-card-trigger" onClick={() => setOpen((value) => !value)} aria-expanded={open}>
        <span className="issue-folder-card-copy">
          <span className="issue-folder-card-topline">
            <strong>{issue.subjectLabel || "General"}</strong>
            <em>{blocking ? "Blocker" : "Verification"}</em>
          </span>
          <span className="issue-folder-card-code">{issue.code}</span>
          <p>{issue.message}</p>
        </span>
        {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
      </button>
      {blocking && !open ? (
        <button
          type="button"
          className="issue-folder-quick-resolve"
          onClick={() => onResolve?.(issue)}
        >
          <Wrench size={14} /> Prepare solution
        </button>
      ) : null}
      {open ? (
        <div className="issue-folder-card-detail">
          <dl>
            <div><dt>Source</dt><dd>{issue.source === "auditor" ? "Auditor" : issue.source === "evidence" ? "Evidence review" : "Validator"}</dd></div>
            <div><dt>Classification</dt><dd>{issue.category || (blocking ? "Structural blocker" : "Verification")}</dd></div>
            <div><dt>Evidence</dt><dd>{issue.evidenceState || (Array.isArray(issue.evidence_ids) && issue.evidence_ids.length ? `${issue.evidence_ids.length} attached` : "Not attached")}</dd></div>
          </dl>
          {issue.reasoning ? <p className="issue-folder-reason"><strong>Why it was flagged:</strong> {issue.reasoning}</p> : null}
          {issue.solution?.recommended ? (
            <div className="issue-folder-solution">
              <strong>Recommended solution</strong>
              <p>{issue.solution.recommended}</p>
              {Array.isArray(issue.solution.options) && issue.solution.options.length ? (
                <ul>
                  {issue.solution.options.slice(0, 3).map((option, optionIndex) => (
                    <li key={option.id || `solution-${optionIndex}`}><b>{option.label || `Option ${optionIndex + 1}`}:</b> {option.summary}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
          <div className="issue-folder-actions">
            <button type="button" className="secondary" onClick={() => onFocus?.(issue)}><MapPin size={14} /> Take me to the issue</button>
            <button type="button" className="primary" onClick={() => onResolve?.(issue)}><Wrench size={14} /> Prepare solution</button>
          </div>
        </div>
      ) : null}
    </article>
  );
}

export default function IssueFoldersPanel({
  validationSummary,
  auditorState,
  extraIssues = [],
  auditBusy = false,
  auditProgress = [],
  auditElapsed = 0,
  auditStartedAt = 0,
  auditActivityLabel = "",
  onRunAudit,
  onResolveSafe,
  onFocusIssue,
  onResolveIssue,
  scope = "architecture",
  onVerify,
  verifyBusy = false,
  verifyElapsed = 0,
  verifyStartedAt = 0,
  managedByAssistant = false,
  onOpenAssistant,
}) {
  const [openFolders, setOpenFolders] = useState(() => new Set(["power", "routing"]));
  const [liveVerifyElapsed, setLiveVerifyElapsed] = useState(0);
  const [liveAuditElapsed, setLiveAuditElapsed] = useState(0);

  useEffect(() => {
    if (!auditBusy || !Number(auditStartedAt)) {
      setLiveAuditElapsed(0);
      return undefined;
    }
    const update = () => setLiveAuditElapsed(Math.max(0, Math.floor((Date.now() - Number(auditStartedAt)) / 1000)));
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [auditBusy, auditStartedAt]);

  useEffect(() => {
    if (!verifyBusy || !Number(verifyStartedAt)) {
      setLiveVerifyElapsed(0);
      return undefined;
    }
    const update = () => setLiveVerifyElapsed(Math.max(0, Math.floor((Date.now() - Number(verifyStartedAt)) / 1000)));
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [verifyBusy, verifyStartedAt]);

  const displayedVerifyElapsed = Math.max(Number(verifyElapsed || 0), liveVerifyElapsed);
  const displayedAuditElapsed = Math.max(Number(auditElapsed || 0), liveAuditElapsed);
  const issues = useMemo(() => {
    const validator = (Array.isArray(validationSummary?.issues) ? validationSummary.issues : []).map((issue, index) => normalizeIssue(issue, "validator", index));
    const auditor = (Array.isArray(auditorState?.issues) ? auditorState.issues : [])
      .filter((issue) => issue?.resolution_state !== "dismissed")
      .map((issue, index) => normalizeIssue(issue, "auditor", index));
    const evidence = (Array.isArray(extraIssues) ? extraIssues : []).map((issue, index) => normalizeIssue(issue, "evidence", index));
    const seen = new Set();
    return [...validator, ...auditor, ...evidence].filter((issue) => {
      const key = issueKey(issue);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }, [validationSummary, auditorState, extraIssues]);

  const grouped = useMemo(() => {
    const map = new Map([...FOLDERS, { id: "other", label: "Other issues", icon: Folder }].map((folder) => [folder.id, { ...folder, items: [] }]));
    issues.forEach((issue) => map.get(folderForIssue(issue))?.items.push(issue));
    return [...map.values()].filter((group) => group.items.length);
  }, [issues]);

  const blockerCount = issues.filter(isBlockingIssue).length;
  const verificationCount = issues.length - blockerCount;
  const safeRepairCount = (Array.isArray(auditorState?.issues) ? auditorState.issues : []).filter((issue) => issue?.category === "automatically_repairable" && Array.isArray(issue?.proposed_operations) && issue.proposed_operations.length).length;

  const toggleFolder = (folderId) => {
    setOpenFolders((current) => {
      const next = new Set(current);
      if (next.has(folderId)) next.delete(folderId);
      else next.add(folderId);
      return next;
    });
  };

  return (
    <div className="issue-folders-panel">
      <section className={`issue-audit-summary ${blockerCount ? "has-blockers" : "is-clear"}`}>
        <div className="issue-audit-summary-heading">
          <div><ShieldAlert size={18} /><strong>{scope === "schematic" ? "Schematic review" : "Architecture review"}</strong></div>
          <span>{blockerCount ? `${blockerCount} blocker${blockerCount === 1 ? "" : "s"}` : "Structurally clear"}</span>
        </div>
        <div className="issue-audit-counts">
          <div><strong>{blockerCount}</strong><span>Structural blockers</span></div>
          <div><strong>{verificationCount}</strong><span>Verification items</span></div>
          <div><strong>{safeRepairCount}</strong><span>Safe repairs</span></div>
        </div>
        {managedByAssistant ? (
          <div className="issue-audit-managed">
            <p>Review, verification, and repair progress run in the Schematic Agent. This panel only lists the resulting issues.</p>
            <button type="button" className="primary" onClick={onOpenAssistant}>
              <ShieldAlert size={15} /> Open Schematic Agent
            </button>
          </div>
        ) : (
          <>
            <div className="issue-audit-actions">
              <button type="button" className="primary" disabled={auditBusy || !safeRepairCount} onClick={onResolveSafe}>
                {auditBusy ? <LoaderCircle size={15} className="spin" /> : <Wrench size={15} />} Resolve all safe issues
              </button>
              <button type="button" className="secondary" disabled={auditBusy} onClick={onRunAudit}><RefreshCw size={15} /> {auditorState?.runs?.length ? "Run audit again" : "Run audit"}</button>
              {scope === "schematic" && onVerify ? (
                <button type="button" className="secondary issue-verify-action" disabled={verifyBusy} onClick={onVerify}>
                  {verifyBusy ? <LoaderCircle size={15} className="spin" /> : <Search size={15} />} {verifyBusy ? `Verifying ${Math.floor(displayedVerifyElapsed / 60)}:${String(displayedVerifyElapsed % 60).padStart(2, "0")}` : "Verify with evidence"}
                </button>
              ) : null}
            </div>
            {auditBusy ? (
              <div className="issue-audit-live" role="status" aria-live="polite">
                <LoaderCircle size={16} className="spin" />
                <span><strong>{auditActivityLabel || (scope === "schematic" ? "Working on the schematic audit" : "Working on the architecture audit")}</strong><small>Activity continues while you move between Maverick sections.</small></span>
                <time>{formatElapsed(displayedAuditElapsed)}</time>
              </div>
            ) : null}
            {auditProgress.length ? (
              <div className="issue-audit-progress">
                {auditProgress.slice(-5).map((item, index) => <span key={`${typeof item === "string" ? item : item?.label}-${index}`}><CheckCircle2 size={12} />{typeof item === "string" ? item : item?.label || "Audit step"}</span>)}
              </div>
            ) : null}
          </>
        )}
      </section>

      {grouped.length ? grouped.map((group) => {
        const Icon = group.icon || Folder;
        const open = openFolders.has(group.id);
        const blockers = group.items.filter(isBlockingIssue).length;
        return (
          <section className="issue-folder" key={group.id}>
            <button type="button" className="issue-folder-heading" onClick={() => toggleFolder(group.id)} aria-expanded={open}>
              <span><Icon size={16} /><strong>{group.label}</strong></span>
              <span className="issue-folder-heading-counts">{blockers ? <b>{blockers}</b> : null}<em>{group.items.length}</em>{open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</span>
            </button>
            {open ? <div className="issue-folder-list">{group.items.map((issue) => <IssueCard key={issue.id || issueKey(issue)} issue={issue} onFocus={onFocusIssue} onResolve={onResolveIssue} />)}</div> : null}
          </section>
        );
      }) : (
        <div className="issue-folders-empty"><CheckCircle2 size={22} /><strong>No open issues</strong><p>Run the audit again after design changes or upload evidence for any unresolved component choices.</p></div>
      )}
    </div>
  );
}
