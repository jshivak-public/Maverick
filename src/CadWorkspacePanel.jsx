import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Box,
  Braces,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  FileCode2,
  GitBranch,
  LoaderCircle,
  RefreshCw,
  Ruler,
  Settings2,
} from "lucide-react";
import { apiFetch, apiUrl } from "./apiConfig.js";
import {
  cadFeaturesForPart,
  cadParametersForPart,
  normalizeCadModel,
  validateCadModel,
} from "./cadModel.js";
import { stripFileReferences } from "./workspacePersistence.js";

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename || "maverick-cad.zip";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function operationLabel(feature) {
  return String(feature?.type || "feature").replaceAll("_", " ");
}

function CadSummary({ prototype, model, validation }) {
  return (
    <div className="cad-summary-grid">
      <div><strong>{model.parameters.length}</strong><span>Parameters</span></div>
      <div><strong>{model.bodies.length}</strong><span>Bodies</span></div>
      <div><strong>{model.features.length}</strong><span>Features</span></div>
      <div><strong>{model.joints.length}</strong><span>Joints</span></div>
      <div className="wide">
        <span className={`cad-status-pill ${validation.valid ? "is-valid" : "is-blocked"}`}>
          {validation.valid ? <CheckCircle2 size={13} /> : <AlertTriangle size={13} />}
          {validation.valid ? "Parametric handoff structurally valid" : `${validation.errors.length} CAD blocker${validation.errors.length === 1 ? "" : "s"}`}
        </span>
        <small>Revision {model.revision} · {prototype?.units || "mm"} · exports editable Fusion 360 and OpenSCAD source for native regeneration</small>
      </div>
    </div>
  );
}

function ParameterRow({ parameter, busy, onApply }) {
  const [value, setValue] = useState(String(parameter.value ?? ""));
  useEffect(() => setValue(String(parameter.value ?? "")), [parameter.id, parameter.value]);
  const changed = Number(value) !== Number(parameter.value);
  return (
    <div className="cad-parameter-row">
      <div className="cad-parameter-copy">
        <strong>{parameter.label || parameter.name}</strong>
        <code>{parameter.symbol}</code>
        {parameter.description ? <small>{parameter.description}</small> : null}
      </div>
      <div className="cad-parameter-editor">
        <input
          type="number"
          step="0.1"
          min={parameter?.target?.kind === "part_dimension" ? "0.01" : undefined}
          value={value}
          disabled={busy || parameter.locked}
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && changed) onApply(parameter, Number(value));
          }}
        />
        <span>{parameter.unit || "mm"}</span>
        <button type="button" disabled={!changed || busy || !Number.isFinite(Number(value))} onClick={() => onApply(parameter, Number(value))}>Apply</button>
      </div>
    </div>
  );
}

function BodyTree({ model, selectedPartId, onSelectPart }) {
  const [expanded, setExpanded] = useState(() => new Set(model.bodies.map((body) => body.id)));
  useEffect(() => {
    setExpanded((current) => {
      const next = new Set(current);
      model.bodies.forEach((body) => next.add(body.id));
      return next;
    });
  }, [model.bodies.length]);
  return (
    <div className="cad-feature-tree">
      {model.bodies.map((body) => {
        const bodyFeatures = model.features.filter((feature) => feature.body_id === body.id);
        const open = expanded.has(body.id);
        return (
          <div key={body.id} className={`cad-body-node ${selectedPartId === body.part_id ? "is-selected" : ""}`}>
            <button
              type="button"
              className="cad-body-heading"
              onClick={() => {
                onSelectPart?.(body.part_id);
                setExpanded((current) => {
                  const next = new Set(current);
                  if (next.has(body.id)) next.delete(body.id); else next.add(body.id);
                  return next;
                });
              }}
            >
              {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              <Box size={15} />
              <span><strong>{body.name}</strong><small>{body.material || "Material not assigned"}</small></span>
            </button>
            {open ? (
              <div className="cad-feature-children">
                {bodyFeatures.map((feature, index) => (
                  <div key={feature.id} className={`cad-feature-node ${feature.suppressed ? "is-suppressed" : ""}`}>
                    <span>{index + 1}</span>
                    <GitBranch size={13} />
                    <div><strong>{feature.name}</strong><small>{operationLabel(feature)}</small></div>
                    {feature.suppressed ? <em>suppressed</em> : null}
                  </div>
                ))}
                {!bodyFeatures.length ? <p className="cad-tree-empty">No ordered features</p> : null}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

export default function CadWorkspacePanel({
  mode = "parameters",
  architecture,
  prototype,
  selectedPartId,
  onSelectPart,
  onPrototypeChange,
}) {
  const model = useMemo(() => normalizeCadModel(prototype?.cad_model, prototype), [prototype]);
  const localValidation = useMemo(() => validateCadModel(model, prototype), [model, prototype]);
  const [validation, setValidation] = useState(localValidation);
  const [busyAction, setBusyAction] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  useEffect(() => setValidation(localValidation), [localValidation]);

  const selectedParameters = useMemo(() => {
    const filtered = selectedPartId ? cadParametersForPart(model, selectedPartId) : model.parameters;
    return filtered.length ? filtered : model.parameters;
  }, [model, selectedPartId]);
  const selectedFeatures = useMemo(() => selectedPartId ? cadFeaturesForPart(model, selectedPartId) : model.features, [model, selectedPartId]);

  const post = async (path, payload) => {
    const response = await apiFetch(apiUrl(path), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(stripFileReferences(payload)),
    });
    const contentType = response.headers.get("content-type") || "";
    if (!response.ok) {
      const data = contentType.includes("application/json") ? await response.json() : {};
      throw new Error(data.error || `CAD request failed (HTTP ${response.status}).`);
    }
    return contentType.includes("application/json") ? response.json() : response.blob();
  };

  const applyOperations = async (operations, intentSummary) => {
    setBusyAction("apply");
    setError("");
    setMessage("");
    try {
      const data = await post("api/virtual-prototype/cad/patch/apply", {
        virtual_prototype: prototype,
        operations,
        intent_summary: intentSummary,
        base_cad_revision: model.revision,
      });
      if (!data.virtual_prototype) throw new Error("The CAD patch did not return an updated prototype.");
      onPrototypeChange?.(data.virtual_prototype, { generation_status: "cad_patch", cad_result: data.result });
      setValidation(data.result?.validation || validateCadModel(data.virtual_prototype.cad_model, data.virtual_prototype));
      setMessage(data.result?.intent_summary || "CAD parameter updated.");
    } catch (requestError) {
      setError(requestError.message || "Maverick could not apply the CAD change.");
    } finally {
      setBusyAction("");
    }
  };

  const validate = async () => {
    setBusyAction("validate");
    setError("");
    try {
      const data = await post("api/virtual-prototype/cad/validate", { virtual_prototype: prototype });
      setValidation(data.validation || localValidation);
      setMessage(data.validation?.valid ? "CAD program passed deterministic validation." : "CAD program still has blocking errors.");
    } catch (requestError) {
      setError(requestError.message || "Maverick could not validate the CAD program.");
    } finally {
      setBusyAction("");
    }
  };

  const exportCad = async () => {
    setBusyAction("export");
    setError("");
    try {
      // The export endpoint only needs the derived physical artifact. Sending the
      // entire canonical architecture duplicates tens of thousands of values and
      // can trip the production JSON-complexity guard without improving export.
      const blob = await post("api/virtual-prototype/cad/export", { virtual_prototype: prototype });
      const slug = String(prototype?.assembly?.name || "maverick-cad").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
      downloadBlob(blob, `${slug || "maverick-cad"}-cad.zip`);
      setMessage("Downloaded editable Fusion 360, OpenSCAD, and Maverick CAD sources.");
    } catch (requestError) {
      setError(requestError.message || "Maverick could not export the CAD project.");
    } finally {
      setBusyAction("");
    }
  };

  if (!prototype?.parts?.length) {
    return <div className="prototype-sidebar-empty"><Braces size={21} /><strong>No CAD program yet</strong><p>Generate a Virtual Prototype first. Maverick will derive a named parametric feature program from it.</p></div>;
  }

  return (
    <div className="cad-workspace-panel">
      <CadSummary prototype={prototype} model={model} validation={validation} />
      {message ? <p className="cad-panel-message"><CheckCircle2 size={14} />{message}</p> : null}
      {error ? <p className="cad-panel-error"><AlertTriangle size={14} />{error}</p> : null}

      {mode === "parameters" ? (
        <>
          <div className="cad-panel-section-heading">
            <div><Ruler size={16} /><span><strong>Named parameters</strong><small>{selectedPartId ? "Selected part" : "Entire assembly"}</small></span></div>
            <button type="button" onClick={validate} disabled={Boolean(busyAction)}>{busyAction === "validate" ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />} Validate</button>
          </div>
          <div className="cad-parameter-list">
            {selectedParameters.slice(0, 80).map((parameter) => (
              <ParameterRow
                key={parameter.id}
                parameter={parameter}
                busy={Boolean(busyAction)}
                onApply={(item, value) => applyOperations([{ op: "set_parameter", parameter_id: item.id, value }], `Set ${item.label || item.name} to ${value} ${item.unit || "mm"}`)}
              />
            ))}
          </div>
        </>
      ) : null}

      {mode === "features" ? (
        <>
          <div className="cad-panel-section-heading">
            <div><GitBranch size={16} /><span><strong>Feature history</strong><small>{selectedFeatures.length} selected-context features</small></span></div>
          </div>
          <BodyTree model={model} selectedPartId={selectedPartId} onSelectPart={onSelectPart} />
          <div className="cad-kernel-note"><Settings2 size={15} /><p><strong>Topology-safe by design.</strong> Maverick stores fillet, chamfer, shell, loft, and sweep intent without guessing fragile face or edge indices. Native topology selection is reviewed after export.</p></div>
        </>
      ) : null}

      {mode === "export" ? (
        <div className="cad-export-panel">
          <div className="cad-export-hero"><FileCode2 size={24} /><div><strong>Editable CAD handoff</strong><p>Export the canonical parametric program, a Fusion 360 Python builder, and an OpenSCAD model in one project ZIP.</p></div></div>
          <div className="cad-export-formats">
            <div><strong>Fusion 360 Python</strong><small>User parameters, components, sketches, extrusions, primitive bodies, and assembly transforms.</small></div>
            <div><strong>OpenSCAD</strong><small>Portable named-parameter source for fast deterministic regeneration.</small></div>
            <div><strong>Maverick CAD JSON</strong><small>Stable bodies, ordered features, joints, architecture lineage, and revision history.</small></div>
          </div>
          <button type="button" className="cad-primary-action" onClick={exportCad} disabled={Boolean(busyAction) || !validation.valid}>
            {busyAction === "export" ? <LoaderCircle className="spin" size={16} /> : <Download size={16} />}
            Download CAD project
          </button>
          {!validation.valid ? <p className="cad-export-blocked"><AlertTriangle size={14} />Resolve deterministic CAD errors before export.</p> : null}
          <div className="cad-kernel-note"><Braces size={15} /><p>This is CAD-adjacent, not a browser-native B-Rep kernel. Maverick owns the architecture-linked parametric intent; Fusion 360 or OpenSCAD regenerates editable native geometry.</p></div>
        </div>
      ) : null}
    </div>
  );
}
