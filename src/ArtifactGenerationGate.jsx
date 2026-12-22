import { useState } from "react";
import { AlertTriangle, ArrowRight, CircuitBoard, Code2, Cuboid, Network, Sparkles, X } from "lucide-react";

const ICONS = {
  schematic: CircuitBoard,
  physical: Cuboid,
  software: Code2,
};

const ARTIFACT_COPY = {
  schematic: {
    label: "Schematic",
    readyTitle: "Generate the electrical schematic",
    generatingTitle: "Building the electrical schematic",
    readyDescription: (projectTitle) =>
      `Maverick will use the accepted architecture for ${projectTitle} to create an editable, revision-linked schematic with components, nets, power paths, and validation.`,
    blockedDescription:
      "The Schematic needs a usable system architecture with electrical components and interfaces before it can be generated.",
  },
  physical: {
    label: "Physical Design",
    readyTitle: "Generate the physical design",
    generatingTitle: "Generating the physical design",
    readyDescription: (projectTitle) =>
      `Maverick will ask the Virtual Prototype Agent to generate a revision-linked physical assembly for ${projectTitle}, including product geometry, placement, mounting, clearances, and traceability.`,
    blockedDescription:
      "Physical Design needs a usable system architecture with physical components and constraints before it can be generated.",
  },
  software: {
    label: "Project Software",
    readyTitle: "Generate the project software",
    generatingTitle: "Building the project software",
    readyDescription: (projectTitle) =>
      `Maverick will use the accepted architecture for ${projectTitle} to generate the firmware, services, configuration, diagnostics, tests, and documentation justified by the canonical system model.`,
    blockedDescription:
      "Project Software needs a usable system architecture with represented controllers, compute modules, interfaces, and software obligations before it can be generated.",
  },
};

const GENERATION_STEPS = {
  schematic: [
    "Planning symbols, interfaces, and power domains",
    "Generating the canonical semantic netlist",
    "Routing editable electrical connections",
    "Auditing connectivity and committing the schematic",
  ],
  physical: [
    "Planning product geometry and assembly hierarchy",
    "Generating dimensions, placement, mounting, and orientation",
    "Reviewing support, clearance, access, and overlap defects",
    "Repairing the candidate and committing the validated prototype",
  ],
  software: [
    "Inspecting controllers, interfaces, and software obligations",
    "Planning modules, files, and traceability",
    "Generating architecture-linked source and configuration",
    "Running manifest, traceability, and local syntax preflight",
  ],
};

export default function ArtifactGenerationGate({
  kind = "schematic",
  prerequisiteReady = false,
  draftMode = false,
  blockerCount = 0,
  projectTitle = "this project",
  onGenerate,
  onGenerateDraft,
  onOpenPrerequisite,
  onCreateManual,
  generating = false,
  error = "",
}) {
  const [confirmDraftOpen, setConfirmDraftOpen] = useState(false);
  const normalizedKind = ARTIFACT_COPY[kind] ? kind : "schematic";
  const copy = ARTIFACT_COPY[normalizedKind];
  const Icon = ICONS[normalizedKind] || Sparkles;
  const steps = GENERATION_STEPS[normalizedKind];
  const workingDraft = Boolean(prerequisiteReady && draftMode);
  const releaseReady = Boolean(prerequisiteReady && !workingDraft);
  const generateHandler = releaseReady ? onGenerate : workingDraft ? () => setConfirmDraftOpen(true) : onOpenPrerequisite;
  const actionDisabled = typeof generateHandler !== "function";

  if (generating) {
    return (
      <section
        className={`artifact-generation-gate kind-${normalizedKind} is-generating`}
        aria-label={`${copy.label} generation in progress`}
        aria-live="polite"
        aria-busy="true"
      >
        <div className="artifact-generation-loading-card">
          <div className="artifact-generation-orbit" aria-hidden="true">
            <span className="artifact-generation-orbit-ring ring-one" />
            <span className="artifact-generation-orbit-ring ring-two" />
            <span className="artifact-generation-orbit-core"><Icon size={30} /></span>
          </div>
          <span className="artifact-generation-gate-eyebrow">Generation in progress</span>
          <h1>{copy.generatingTitle}</h1>
          <p>Maverick is generating the requested artifact from the selected architecture source. You can leave this page while the job continues.</p>
          <div className="artifact-generation-loading-track" aria-hidden="true"><span /></div>
          <div className="artifact-generation-loading-steps">
            {steps.map((step, index) => (
              <div key={step} className="artifact-generation-loading-step" style={{ "--generation-step-index": index }}>
                <span className="artifact-generation-loading-dot" />
                <p>{step}</p>
              </div>
            ))}
          </div>
        </div>
      </section>
    );
  }

  return (
    <section className={`artifact-generation-gate kind-${normalizedKind}`} aria-label={`${copy.label} generation status`}>
      <div className="artifact-generation-gate-card">
        <span className="artifact-generation-gate-icon"><Icon size={28} /></span>
        <span className="artifact-generation-gate-eyebrow">{workingDraft ? "Architecture has unresolved blockers" : releaseReady ? "Ready to generate" : "Prerequisite required"}</span>
        <h1>{workingDraft ? `Generate a draft ${copy.label.toLowerCase()}?` : releaseReady ? copy.readyTitle : "Complete System Architecture first"}</h1>
        <p>{workingDraft
          ? `${blockerCount || "One or more"} build-breaking architecture issue${blockerCount === 1 ? " remains" : "s remain"}. Maverick recommends repairing them first, but you may explicitly continue with a draft that cannot become canonical.`
          : releaseReady ? copy.readyDescription(projectTitle) : copy.blockedDescription}</p>
        {error ? <div className="artifact-generation-gate-error" role="alert">{error}</div> : null}
        <div className="artifact-generation-gate-state">
          <span className={prerequisiteReady ? "is-ready" : "is-blocked"}>
            {workingDraft ? <AlertTriangle size={15} /> : prerequisiteReady ? <Sparkles size={15} /> : <Network size={15} />}
            {workingDraft ? "Draft generation available with confirmation" : releaseReady ? "Architecture available" : "Architecture not ready"}
          </span>
          <small>{workingDraft
            ? "The artifact will be marked Draft/Preview only, preserve the source blocker ledger, and will not replace a canonical artifact."
            : releaseReady ? "The generated artifact will record its source revision." : "Define the system, components, and interfaces, then return here."}</small>
        </div>
        <div className="artifact-generation-gate-actions">
          {workingDraft && typeof onOpenPrerequisite === "function" ? (
            <button type="button" className="artifact-generation-gate-action secondary" onClick={onOpenPrerequisite}>
              Return to System Design
            </button>
          ) : null}
          <button type="button" className={`artifact-generation-gate-action${workingDraft ? " warning" : ""}`} onClick={generateHandler} disabled={actionDisabled}>
            {workingDraft ? "Proceed anyway" : releaseReady ? `Generate ${copy.label}` : "Go to System Design"}
            <ArrowRight size={17} />
          </button>
          {releaseReady && normalizedKind === "schematic" && typeof onCreateManual === "function" ? (
            <button type="button" className="artifact-generation-gate-action secondary" onClick={onCreateManual}>Create schematic manually</button>
          ) : null}
        </div>
      </div>

      {workingDraft && confirmDraftOpen ? (
        <div className="artifact-draft-confirm-backdrop" role="presentation" onMouseDown={() => setConfirmDraftOpen(false)}>
          <div className="artifact-draft-confirm" role="dialog" aria-modal="true" aria-labelledby="artifact-draft-confirm-title" onMouseDown={(event) => event.stopPropagation()}>
            <button className="artifact-draft-confirm-close" type="button" aria-label="Close" onClick={() => setConfirmDraftOpen(false)}><X size={18} /></button>
            <span className="artifact-draft-confirm-icon"><AlertTriangle size={24} /></span>
            <h2 id="artifact-draft-confirm-title">Proceed with blocked architecture?</h2>
            <p>{blockerCount || "One or more"} build-breaking architecture issue{blockerCount === 1 ? " remains" : "s remain"}. The generated {copy.label.toLowerCase()} may be incomplete or incorrect.</p>
            <p>It will be marked <strong>Draft</strong>, will not replace a canonical artifact, and should be regenerated after architecture repair.</p>
            <div className="artifact-draft-confirm-actions">
              <button type="button" className="secondary" onClick={() => setConfirmDraftOpen(false)}>Cancel</button>
              <button type="button" className="danger" onClick={() => { setConfirmDraftOpen(false); onGenerateDraft?.(); }} disabled={typeof onGenerateDraft !== "function"}>Proceed with draft</button>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
