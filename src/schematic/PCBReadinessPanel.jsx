import { useMemo, useState } from "react";
import { AlertTriangle, Check, ChevronDown, ChevronRight, CircuitBoard, ExternalLink, ShieldCheck } from "lucide-react";
import { PCB_COMPONENT_REQUIREMENTS } from "./pcbReadiness.js";

function ReadinessBar({ percent }) {
  return (
    <div className="pcb-readiness-meter" aria-label={`PCB readiness ${percent}%`}>
      <span style={{ width: `${Math.max(0, Math.min(100, percent))}%` }} />
    </div>
  );
}

function CheckMark({ passed }) {
  return passed
    ? <span className="pcb-readiness-check is-passed"><Check size={12} /></span>
    : <span className="pcb-readiness-check is-missing">—</span>;
}

export default function PCBReadinessPanel({ report, onResolveIssue, onApproveBoardOutline, locked = false }) {
  const [expandedPartId, setExpandedPartId] = useState("");
  const componentReports = report?.componentReports || [];
  const sortedComponents = useMemo(() => [...componentReports].sort((a, b) => a.percent - b.percent || a.label.localeCompare(b.label)), [componentReports]);

  if (locked) {
    return (
      <div className="pcb-readiness-empty">
        <CircuitBoard size={22} />
        <strong>PCB readiness locked to canonical schematic</strong>
        <p>The working schematic candidate may remain visible, but PCB/layout handoff uses only the last complete-reviewable canonical schematic revision.</p>
      </div>
    );
  }

  if (!report?.pcbBoundComponentCount) {
    return (
      <div className="pcb-readiness-empty">
        <CircuitBoard size={22} />
        <strong>No PCB-bound components detected</strong>
        <p>Create or convert a schematic before evaluating layout handoff readiness.</p>
      </div>
    );
  }

  return (
    <div className="pcb-readiness-panel">
      <section className={`pcb-readiness-hero ${report.ready ? "is-ready" : "is-blocked"}`}>
        <div className="pcb-readiness-hero-heading">
          <div className="pcb-readiness-icon"><CircuitBoard size={19} /></div>
          <div>
            <span>PCB readiness</span>
            <strong>{report.percent}%</strong>
          </div>
          <div className="pcb-readiness-release-state">
            {report.ready ? <ShieldCheck size={14} /> : <AlertTriangle size={14} />}
            {report.ready ? "Ready for layout" : "Layout blocked"}
          </div>
        </div>
        <ReadinessBar percent={report.percent} />
        <p>
          {report.ready
            ? "Every required component and board-level handoff constraint is verified."
            : `${report.pcbBoundComponentCount} PCB-bound component${report.pcbBoundComponentCount === 1 ? "" : "s"} evaluated. Maverick will not treat the design as safe to lay out until every blocker is closed.`}
        </p>
      </section>

      <section className="pcb-readiness-section">
        <div className="pcb-readiness-section-heading">
          <div><span>Release blockers</span><strong>{report.issues.length}</strong></div>
        </div>
        <div className="pcb-readiness-issue-list">
          {report.issues.length ? report.issues.map((issue) => (
            <article key={issue.id} className="pcb-readiness-issue">
              <AlertTriangle size={15} />
              <div>
                <strong>{issue.message}</strong>
                {issue.details?.length ? <small>{issue.details.join(" · ")}</small> : null}
              </div>
              <button type="button" onClick={() => onResolveIssue?.(issue)} title="Ask the Schematic Agent to resolve this blocker">
                Resolve <ExternalLink size={12} />
              </button>
            </article>
          )) : (
            <div className="pcb-readiness-complete"><ShieldCheck size={16} /> No PCB-readiness blockers remain.</div>
          )}
        </div>
      </section>

      <section className="pcb-readiness-section">
        <div className="pcb-readiness-section-heading">
          <div><span>Board-level handoff</span><strong>{report.design.checks.filter((item) => item.passed).length}/{report.design.checks.length}</strong></div>
        </div>
        <div className="pcb-readiness-design-checks">
          {report.design.checks.map((check) => (
            <div key={check.id} className={check.passed ? "is-passed" : "is-missing"}>
              <CheckMark passed={check.passed} />
              <span>{check.label}</span>
              {check.id === "board_outline_approved" && report.design.outline.detected && !check.passed ? (
                <button type="button" onClick={() => onApproveBoardOutline?.()}>Approve outline</button>
              ) : null}
            </div>
          ))}
        </div>
      </section>

      <section className="pcb-readiness-section">
        <div className="pcb-readiness-section-heading">
          <div><span>Component qualification</span><strong>{componentReports.length}</strong></div>
        </div>
        <div className="pcb-readiness-component-list">
          {sortedComponents.map((component) => {
            const expanded = expandedPartId === component.partId;
            return (
              <article key={component.partId} className={`pcb-readiness-component ${expanded ? "is-expanded" : ""}`}>
                <button type="button" className="pcb-readiness-component-toggle" onClick={() => setExpandedPartId(expanded ? "" : component.partId)}>
                  {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                  <span><strong>{component.label}</strong><small>{component.missing.length ? `${component.missing.length} fields missing` : "Fully qualified"}</small></span>
                  <em>{component.percent}%</em>
                </button>
                {expanded ? (
                  <div className="pcb-readiness-requirement-grid">
                    {PCB_COMPONENT_REQUIREMENTS.map((requirement) => (
                      <div key={requirement.id} className={component.checks[requirement.id] ? "is-passed" : "is-missing"}>
                        <CheckMark passed={component.checks[requirement.id]} />
                        <span>{requirement.label}</span>
                      </div>
                    ))}
                  </div>
                ) : null}
              </article>
            );
          })}
        </div>
      </section>
    </div>
  );
}
