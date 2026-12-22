import { Check, ChevronRight, ListChecks } from "lucide-react";

export default function BuildOrderPanel({ steps = [], activeStep = 0, onStepChange }) {
  const safeSteps = Array.isArray(steps) ? steps : [];
  if (!safeSteps.length) {
    return <div className="build-order-empty"><ListChecks size={22} /><strong>No build order yet</strong><p>Generate an architecture to create the ordered assembly and verification workflow.</p></div>;
  }
  return (
    <div className="workspace-build-order-panel">
      <header><ListChecks size={17} /><div><strong>Build order</strong><span>{safeSteps.length} step{safeSteps.length === 1 ? "" : "s"}</span></div></header>
      <ol>
        {safeSteps.map((step, index) => {
          const active = index === Number(activeStep || 0);
          const complete = index < Number(activeStep || 0);
          return (
            <li key={step.order ?? index} className={`${active ? "active" : ""} ${complete ? "complete" : ""}`}>
              <button type="button" onClick={() => onStepChange?.(index)}>
                <span className="build-order-index">{complete ? <Check size={14} /> : index + 1}</span>
                <span className="build-order-copy"><strong>{step.title || `Step ${index + 1}`}</strong><p>{step.goal || step.description || ""}</p>{active && step.test ? <em>{step.test}</em> : null}</span>
                <ChevronRight size={15} />
              </button>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
