import { snapToGrid } from "./constants.js";

const list = (value) => (Array.isArray(value) ? value : []);

export function inspectSchematicHydrationReceipt(receipt, expected = {}) {
  const safeReceipt = receipt && typeof receipt === "object" ? receipt : {};
  const safeExpected = expected && typeof expected === "object" ? expected : {};
  const commitId = String(safeReceipt.commitId || "");
  const expectedCommitId = String(safeExpected.commitId || "");
  const partCount = Math.max(0, Number(safeReceipt.partCount) || 0);
  const traceCount = Math.max(0, Number(safeReceipt.traceCount) || 0);
  const expectedPartCount = Math.max(0, Number(safeExpected.partCount) || 0);
  const expectedNetCount = Math.max(0, Number(safeExpected.netCount) || 0);
  const renderedRouteIssueCount = Math.max(0, Number(safeReceipt.renderedRouteIssueCount) || 0);
  const structuralRouteIssueCount = Math.max(0, Number(safeReceipt.structuralRouteIssueCount) || 0);
  const renderedRouteIssues = list(safeReceipt.renderedRouteIssues);
  const errors = [];

  if (!commitId) errors.push("The schematic editor did not report a generation commit ID.");
  if (expectedCommitId && commitId !== expectedCommitId) {
    errors.push("The schematic editor acknowledged a stale generation commit.");
  }
  if (partCount < 1) errors.push("The schematic editor hydrated zero electrical parts.");
  if (expectedPartCount > 0 && partCount < expectedPartCount) {
    errors.push(`The schematic editor hydrated ${partCount} of ${expectedPartCount} generated parts.`);
  }
  if (expectedNetCount > 0 && traceCount < 1) {
    errors.push("The generated netlist contained electrical nets, but the editor hydrated zero traces.");
  }
  const routeReviewRequired = structuralRouteIssueCount > 0;

  return {
    // Hydration proves that the editable state reached the editor. Route review
    // is a separate quality signal and must not erase a usable generated
    // schematic or make the assistant report a false commit failure.
    ok: errors.length === 0,
    reviewRequired: routeReviewRequired,
    commitId,
    partCount,
    traceCount,
    expectedPartCount,
    expectedNetCount,
    renderedRouteIssueCount,
    structuralRouteIssueCount,
    renderedRouteIssues,
    errors,
  };
}

export function schematicEditorEmissionMatchesGeneration(currentState, incomingState) {
  const currentCommitId = String(currentState?.generationCommitId || "");
  const incomingCommitId = String(incomingState?.generationCommitId || "");
  if (!currentCommitId) return true;
  return incomingCommitId === currentCommitId;
}

export function clientPointToSchematicPoint({ clientX, clientY, rect, offset, zoom }) {
  const safeRect = rect || { left: 0, top: 0, width: 0, height: 0 };
  const safeOffset = offset || { x: 0, y: 0 };
  const safeZoom = Number(zoom) || 1;
  return {
    x: snapToGrid((clientX - safeRect.left - safeRect.width / 2 - (Number(safeOffset.x) || 0)) / safeZoom),
    y: snapToGrid((clientY - safeRect.top - safeRect.height / 2 - (Number(safeOffset.y) || 0)) / safeZoom),
  };
}

export function markManualPartPosition(part, x, y, revision = 0) {
  if (!part || typeof part !== "object") return part;
  return {
    ...part,
    x,
    y,
    position: { x, y },
    placement_source: "manual",
    manual_position: true,
    layout_locked: true,
    manualPositionRevision: Math.max(Number(part.manualPositionRevision) || 0, Number(revision) || 0),
  };
}

export function mergeHydratedParts(currentParts, incomingParts) {
  const currentById = new Map(list(currentParts).map((part) => [String(part?.id || ""), part]));
  return list(incomingParts).map((incoming) => {
    const current = currentById.get(String(incoming?.id || ""));
    if (!current?.manual_position && !current?.layout_locked) return incoming;
    const currentRevision = Number(current.manualPositionRevision) || 0;
    const incomingRevision = Number(incoming?.manualPositionRevision) || 0;
    if ((incoming?.manual_position || incoming?.layout_locked) && incomingRevision > currentRevision) return incoming;
    return {
      ...incoming,
      x: current.x,
      y: current.y,
      position: { x: current.x, y: current.y },
      placement_source: "manual",
      manual_position: true,
      layout_locked: true,
      manualPositionRevision: currentRevision,
    };
  });
}

export function mergeSchematicStateManualPositions(currentState, incomingState) {
  if (!incomingState || typeof incomingState !== "object") return incomingState;
  if (!Array.isArray(incomingState.schematicParts)) return incomingState;
  return {
    ...incomingState,
    schematicParts: mergeHydratedParts(currentState?.schematicParts, incomingState.schematicParts),
  };
}

export function mergeGeneratedSchematicWithProtectedEdits(currentState, generatedState) {
  const merged = mergeSchematicStateManualPositions(currentState, generatedState);
  if (!merged || typeof merged !== "object") return merged;
  const protectedParts = list(currentState?.schematicParts).filter((part) => {
    const source = String(part?.source || "");
    if (source === "bootstrap_placeholder" || source === "palette_preview") return false;
    if (source === "user_added" || source === "imported") return true;
    return !part?.generatedFromArchitecture && !part?.architectureNodeId;
  });
  const incomingIds = new Set(list(merged.schematicParts).map((part) => String(part?.id || "")));
  const extras = protectedParts.filter((part) => !incomingIds.has(String(part?.id || "")));
  if (!extras.length) return merged;

  const protectedIds = new Set(extras.map((part) => String(part.id)));
  const traceTouchesProtectedPart = (trace) => {
    const points = Array.isArray(trace) ? trace : list(trace?.points);
    return points.some((point) => {
      const pinId = String(point?.pinId || "");
      return [...protectedIds].some((partId) => pinId.startsWith(`${partId}-pin-`));
    });
  };
  const preservedTraces = list(currentState?.traces).filter(
    (trace) => (trace?.source === "user_added" || trace?.source === "imported" || trace?.manual) && traceTouchesProtectedPart(trace),
  );
  const traceKey = (trace) => String(trace?.id || trace?.traceId || JSON.stringify((Array.isArray(trace) ? trace : trace?.points) || []));
  const incomingTraceKeys = new Set(list(merged.traces).map(traceKey));
  return {
    ...merged,
    schematicParts: [...list(merged.schematicParts), ...extras],
    traces: [...list(merged.traces), ...preservedTraces.filter((trace) => !incomingTraceKeys.has(traceKey(trace)))],
  };
}

export function initialGenerationSupportRequirements(state, validation) {
  const revision = Number(state?.schematicRevision || 1);
  if (state?.supportAutoMaterializationEligible !== true || revision > 1 || state?.supportAutoMaterializedAt) return [];
  const partsById = new Map(list(state?.schematicParts).map((part) => [String(part?.id || ""), part]));
  const looksLikeFinishedModule = (part) => {
    if (!part || part.requiresExternalDecoupling === true || part.requires_external_decoupling === true) return false;
    if (part.moduleLevel === true || part.module_level === true || part.selfContainedModule === true || part.self_contained_module === true) return true;
    const haystack = [part.label, part.name, part.type, part.category, part.description, part.exactPart, part.partNumber]
      .map((value) => String(value || "").toLowerCase())
      .join(" ");
    if (/\b(?:bare|discrete|integrated circuit|sensor ic|transceiver ic|\bic\b|chip|soc|die)\b/.test(haystack)) return false;
    return /\b(?:development board|dev board|evaluation board|single[- ]board|pcb assembly|breakout|carrier(?: board)?|controller board|compute module|sensor module|imu module|camera module|power module|regulator module|converter module|motor driver|driver board|nucleo|arduino|raspberry pi|openmv|sabertooth|pololu|adafruit|finished module)\b/.test(haystack);
  };
  return list(validation?.support_requirements).filter((requirement) => {
    if (!requirement || requirement.required !== true) return false;
    if (requirement.provenance !== "deterministic_support_policy" || Number(requirement.confidence) < 0.95) return false;
    if (!requirement.id || !requirement.targetPartId || !requirement.label) return false;
    const targetPart = partsById.get(String(requirement.targetPartId));
    if ((requirement.kind === "decoupling" || requirement.kind === "pullup") && looksLikeFinishedModule(targetPart)) {
      return false;
    }
    if (requirement.kind === "decoupling") {
      return Boolean(requirement.positivePinId && requirement.returnPinId && requirement.positiveNetId && requirement.returnNetId);
    }
    if (requirement.kind === "pullup") {
      return Boolean(requirement.signalPinId && requirement.supplyPinId && requirement.signalNetId && requirement.supplyNetId);
    }
    return false;
  });
}

export function restoreLockedPartPositions(parts, lockedPositions) {
  const positions = lockedPositions instanceof Map ? lockedPositions : new Map();
  return list(parts).map((part) => {
    const locked = positions.get(String(part?.id || ""));
    return locked ? { ...part, ...locked, position: { x: locked.x, y: locked.y } } : part;
  });
}

export function lockedPartPositionMap(parts) {
  return new Map(list(parts)
    .filter((part) => part?.manual_position || part?.layout_locked || part?.placement_source === "manual")
    .map((part) => [String(part.id), {
      x: Number(part.x) || 0,
      y: Number(part.y) || 0,
      placement_source: "manual",
      manual_position: true,
      layout_locked: true,
      manualPositionRevision: Number(part.manualPositionRevision) || 0,
    }]));
}
