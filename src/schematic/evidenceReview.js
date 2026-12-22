import { applySchematicSupportRequirements, serializeSchematicTrace } from "./architectureToSchematic.js";

const asArray = (value) => (Array.isArray(value) ? value : []);
const text = (value) => String(value || "").trim();

const materialKey = (material) => {
  const documentation = material?.documentation || {};
  return (
    text(material?.id) ||
    [text(documentation.manufacturer), text(documentation.mpn)].filter(Boolean).join(":") ||
    text(material?.exact_part) ||
    text(material?.name)
  ).toLowerCase();
};

export function materialEvidenceFingerprint(materials) {
  return JSON.stringify(
    asArray(materials).map((material) => ({
      id: text(material?.id),
      name: text(material?.name),
      exact_part: text(material?.exact_part),
    })),
  );
}

export function mergeEvidenceMaterials(currentMaterials, resolvedMaterials) {
  const resolvedByKey = new Map(
    asArray(resolvedMaterials)
      .filter((material) => material && typeof material === "object")
      .map((material) => [materialKey(material), material]),
  );

  const merged = asArray(currentMaterials).map((material) => {
    const resolved = resolvedByKey.get(materialKey(material));
    if (!resolved) return material;
    resolvedByKey.delete(materialKey(material));
    return {
      ...material,
      ...resolved,
      documentation: { ...(material?.documentation || {}), ...(resolved.documentation || {}) },
      procurement: { ...(material?.procurement || {}), ...(resolved.procurement || {}) },
      evidence: { ...(material?.evidence || {}), ...(resolved.evidence || {}) },
      evidence_resolution: resolved.evidence_resolution || material?.evidence_resolution || null,
    };
  });

  resolvedByKey.forEach((material) => merged.push(material));
  return merged;
}

export function mergeEvidenceBomSections(sections, resolvedMaterials) {
  if (!sections || typeof sections !== "object") return sections || {};
  return Object.fromEntries(
    Object.entries(sections).map(([key, value]) => [
      key,
      Array.isArray(value) ? mergeEvidenceMaterials(value, resolvedMaterials) : value,
    ]),
  );
}

function patchExistingPins(state, rawPinPatches) {
  const patches = asArray(rawPinPatches);
  if (!patches.length) return state;
  const byPinId = new Map(patches.map((patch) => [text(patch?.pinId), patch]));
  const parts = asArray(state?.schematicParts).map((part) => {
    const partId = text(part?.id);
    if (!partId) return part;
    let changed = false;
    const pins = asArray(part?.pins).map((pin, index) => {
      const number = text(pin?.number) || String(index + 1);
      const patch = byPinId.get(`${partId}-pin-${number}`);
      if (!patch || text(patch.partId) !== partId) return pin;
      changed = true;
      const allowed = {};
      [
        "label",
        "function",
        "electrical_type",
        "datasheet_pin_number",
        "datasheet_pin_name",
        "mapping_status",
        "evidence_reference",
        "physical_terminal_id",
        "canonical_pin_id",
        "equivalent_pin_ids",
        "physical_terminal_id",
        "canonical_pin_id",
        "equivalent_pin_ids",
      ].forEach((key) => {
        if (patch[key] !== undefined && patch[key] !== null && patch[key] !== "") {
          allowed[key] = patch[key];
        }
      });
      return { ...pin, ...allowed };
    });
    return changed ? { ...part, pins, evidenceReviewed: true } : part;
  });
  return { ...state, schematicParts: parts };
}


function applyResolutionActions(state, rawActions) {
  const actions = asArray(rawActions);
  if (!actions.length) return { state, appliedActionCount: 0 };

  let traces = asArray(state?.traces).map(serializeSchematicTrace).filter(Boolean);
  let appliedActionCount = 0;

  const traceMatches = (trace, index, action) => {
    const hasTraceIndex = Number.isInteger(action?.traceIndex);
    const netId = text(action?.netId);
    const sourceArchitectureEdgeId = text(action?.sourceArchitectureEdgeId);
    if (!hasTraceIndex && !netId && !sourceArchitectureEdgeId) return false;

    // Treat the supplied selectors as one compound identity. Evidence repairs
    // commonly include both a shared net ID and a unique source edge ID. OR
    // matching here used to retire every conductor on GND/24 V when only one
    // malformed trace was selected, which then manufactured many false power
    // and return blockers in the preview.
    if (hasTraceIndex && action.traceIndex !== index) return false;
    if (netId && text(trace?.netId) !== netId) return false;
    if (
      sourceArchitectureEdgeId &&
      text(trace?.sourceArchitectureEdgeId) !== sourceArchitectureEdgeId
    ) return false;
    return true;
  };

  actions.forEach((action, actionIndex) => {
    const type = text(action?.type).toLowerCase();
    if (type === "connect_pins") {
      const fromPinId = text(action?.fromPinId);
      const toPinId = text(action?.toPinId);
      if (!fromPinId || !toPinId || fromPinId === toPinId) return;
      const alreadyExists = traces.some((trace) => {
        const pinIds = asArray(trace?.points).map((point) => text(point?.pinId)).filter(Boolean);
        return pinIds.includes(fromPinId) && pinIds.includes(toPinId);
      });
      if (alreadyExists) return;
      const netClass = text(action?.netClass || "SIGNAL").toUpperCase();
      const netId = text(action?.netId) || `EVIDENCE:${netClass}:${Date.now()}:${actionIndex + 1}`;
      traces.push({
        points: [{ pinId: fromPinId }, { pinId: toPinId }],
        manual: false,
        autoGenerated: true,
        evidenceGenerated: true,
        evidenceActionId: text(action?.id),
        netId,
        netClass,
        netKeys: [`NET:${netId}`],
        label: text(action?.label) || "Evidence-backed connection",
        reason: text(action?.reason),
      });
      appliedActionCount += 1;
      return;
    }

    if (type === "set_trace_properties" || type === "mark_nonconductive") {
      let changed = false;
      traces = traces.map((trace, index) => {
        if (!traceMatches(trace, index, action)) return trace;
        changed = true;
        const next = { ...trace, evidenceActionId: text(action?.id) };
        if (text(action?.label)) next.label = text(action.label);
        if (text(action?.netClass)) next.netClass = text(action.netClass).toUpperCase();
        if (type === "mark_nonconductive" || action?.nonConductiveRelationship) {
          next.nonConductiveRelationship = true;
          next.nonConductive = true;
          next.renderAsNetLabel = false;
        }
        return next;
      });
      if (changed) appliedActionCount += 1;
    }
  });

  return { state: { ...state, traces }, appliedActionCount };
}

export function applySemanticEvidencePatch(state, patch, reviewedAt = Date.now()) {
  if (!state || typeof state !== "object") {
    return { state, appliedPinCount: 0, addedSupportCount: 0, rejected: true };
  }
  if (!patch || typeof patch !== "object" || patch.rejected) {
    return { state, appliedPinCount: 0, addedSupportCount: 0, rejected: true };
  }

  const pinPatches = asArray(patch.pin_patches);
  const pinPatchedState = patchExistingPins(state, pinPatches);
  const actionMerge = applyResolutionActions(pinPatchedState, patch.resolution_actions);
  const supportMerge = applySchematicSupportRequirements(
    actionMerge.state,
    asArray(patch.support_requirements),
  );
  const nextState = {
    ...supportMerge.state,
    evidenceReview: {
      status: "applied",
      reviewedAt,
      appliedPinCount: pinPatches.length,
      addedSupportCount: supportMerge.addedCount,
      appliedActionCount: actionMerge.appliedActionCount,
      verificationIssueCount: asArray(patch.verification_issues).length,
    },
    evidenceReviewIssues: asArray(patch.verification_issues),
  };
  return {
    state: nextState,
    appliedPinCount: pinPatches.length,
    addedSupportCount: supportMerge.addedCount,
    appliedActionCount: actionMerge.appliedActionCount,
    rejected: false,
  };
}

export function structuralBlockerCount(summary) {
  return Number(summary?.counts?.structural_blockers || 0);
}
