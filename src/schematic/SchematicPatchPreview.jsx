import { AlertTriangle, Check, ChevronDown, ChevronUp, RotateCcw, X } from "lucide-react";
import { useEffect, useState } from "react";
import { patchPreviewSummary } from "./schematicPatch";

function ChangeList({ label, items, destructive = false }) {
  if (!items?.length) return null;
  return (
    <div className={`schematic-patch-change-list ${destructive ? "destructive" : ""}`}>
      <strong>{label}</strong>
      <span>{items.join(", ")}</span>
    </div>
  );
}

export default function SchematicPatchPreview({
  preview,
  busy = false,
  isUndo = false,
  onApply,
  onCancel,
  onHighlight,
  onRequestRevision,
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [unsafeAcknowledged, setUnsafeAcknowledged] = useState(false);
  const summary = patchPreviewSummary(preview);
  const unsafe = !preview?.safe_to_apply;

  useEffect(() => {
    setUnsafeAcknowledged(false);
  }, [preview?.preview_fingerprint]);

  if (!summary) return null;

  return (
    <section className={`schematic-patch-preview ${preview.safe_to_apply ? "is-safe" : "is-unsafe"}`}>
      <header>
        <div>
          <span className="schematic-patch-kicker">{isUndo ? "Undo preview" : "Proposed schematic change"}</span>
          <h3>{summary.intent}</h3>
          <p>
            Revision {summary.revision} · {summary.operationCount} operation{summary.operationCount === 1 ? "" : "s"}
          </p>
        </div>
        {preview.safe_to_apply ? <Check size={20} /> : <AlertTriangle size={20} />}
      </header>

      <div className="schematic-patch-validation-grid">
        <div><span>Structural blockers</span><strong>{summary.blockersBefore} → {summary.blockersAfter}</strong></div>
        <div><span>Verification items</span><strong>{summary.verificationBefore} → {summary.verificationAfter}</strong></div>
        <div><span>Untouched parts</span><strong>{summary.untouchedParts}</strong></div>
        <div><span>Untouched nets</span><strong>{summary.untouchedNets}</strong></div>
      </div>

      <ChangeList label="Add parts" items={summary.partsAdded} />
      <ChangeList label="Replace parts" items={summary.partsReplaced} />
      <ChangeList label="Remove parts" items={summary.partsRemoved} destructive />
      <ChangeList label="Add nets" items={summary.netsAdded} />
      <ChangeList label="Remove nets" items={summary.netsRemoved} destructive />
      <ChangeList label="Reroute nets" items={summary.netsRerouted} />
      <ChangeList label="Manual traces affected" items={summary.manualTracesChanged} destructive />

      {summary.issuesAdded.length ? (
        <div className="schematic-patch-warning">
          <AlertTriangle size={15} />
          <span>New issues: {summary.issuesAdded.join(", ")}</span>
        </div>
      ) : null}

      {unsafe ? (
        <label className="schematic-patch-unsafe-approval">
          <input
            type="checkbox"
            checked={unsafeAcknowledged}
            onChange={(event) => setUnsafeAcknowledged(event.target.checked)}
            disabled={busy}
          />
          <span>
            I understand this change increases structural blockers. Apply it anyway and keep the new blockers visible for follow-up.
          </span>
        </label>
      ) : null}

      <button type="button" className="schematic-patch-details-toggle" onClick={() => setDetailsOpen((open) => !open)}>
        {detailsOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
        Inspect operation details
      </button>
      {detailsOpen ? (
        <pre className="schematic-patch-operation-json">
          {JSON.stringify(preview.patch_program?.operations || [], null, 2)}
        </pre>
      ) : null}

      <div className="schematic-patch-preview-actions">
        <button type="button" className="secondary" onClick={onCancel} disabled={busy}>
          <X size={15} /> Cancel
        </button>
        <button type="button" className="secondary" onClick={onHighlight} disabled={busy}>
          Highlight affected
        </button>
        {onRequestRevision ? (
          <button type="button" className="secondary" onClick={onRequestRevision} disabled={busy}>
            Request revised plan
          </button>
        ) : null}
        <button
          type="button"
          className={`primary ${unsafe ? "danger-override" : ""}`}
          onClick={() => onApply?.({ allowUnsafe: unsafe })}
          disabled={busy || (unsafe && !unsafeAcknowledged)}
        >
          {isUndo ? <RotateCcw size={15} /> : unsafe ? <AlertTriangle size={15} /> : <Check size={15} />}
          {busy ? "Applying…" : isUndo ? "Undo change" : unsafe ? "Apply anyway" : "Apply changes"}
        </button>
      </div>
    </section>
  );
}
