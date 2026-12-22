export const SYSTEM_PATCH_SECTIONS = [
  { id: "requirements", label: "Requirements" },
  { id: "mechanical", label: "Mechanical" },
  { id: "electrical", label: "Electrical" },
  { id: "software", label: "Software" },
];

const IMPACT_LABELS = {
  required_change: "Required change",
  recommended_change: "Recommended change",
  rating_recheck: "Rating recheck",
  configuration_change: "Configuration change",
  verification_change: "Verification change",
  possible_conflict: "Possible conflict",
  unresolved_question: "Unresolved question",
  no_change: "No change",
};

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

export function humanizeSystemPatchToken(value) {
  return String(value || "")
    .replaceAll("_", " ")
    .replace(/\b\w/g, (character) => character.toUpperCase());
}

export function formatSystemPatchValue(value) {
  if (value === undefined || value === null || value === "") return "Not yet selected";
  if (Array.isArray(value)) return value.map(formatSystemPatchValue).join(", ");
  if (typeof value === "object") {
    if ("value" in value && "unit" in value) return `${value.value} ${value.unit}`.trim();
    return Object.entries(value)
      .map(([key, item]) => `${humanizeSystemPatchToken(key)}: ${formatSystemPatchValue(item)}`)
      .join(" · ");
  }
  return String(value);
}


export function compactSystemPatchRequest(value, maxLength = 112) {
  const normalized = String(value || "")
    .replace(/\s+/g, " ")
    .replace(/^[*\-•]+\s*/, "")
    .trim();
  if (!normalized) return "Proposed system change";

  let candidate = normalized.split(/(?<=[.!?])\s+/)[0] || normalized;
  const purposeClause = candidate.match(
    /^((?:replace|swap|upgrade|change|move|add|remove|update)\b.{24,}?)\s+to\s+(?:improve|increase|reduce|avoid|support|enable|achieve|extend|keep|meet|ensure)\b/i,
  );
  if (purposeClause?.[1]) candidate = purposeClause[1];
  candidate = candidate.replace(/[,:;.\s]+$/, "").trim();

  if (candidate.length <= maxLength) return candidate;
  const clipped = candidate.slice(0, Math.max(24, maxLength - 1));
  const wordBoundary = clipped.lastIndexOf(" ");
  return `${clipped.slice(0, wordBoundary > 48 ? wordBoundary : clipped.length).trim()}…`;
}

export function normalizeSystemPatchPreview(payload) {
  if (!payload || typeof payload !== "object" || !payload.handled) return null;
  if (payload.action === "undo") {
    return {
      ...payload,
      action: "undo",
      status: payload.undo_available ? "awaiting_approval" : "unavailable",
      history_record: payload.history_record || null,
    };
  }
  const analysis = asObject(payload.impact_analysis);
  const patch = asObject(payload.system_patch);
  const synchronizationPlan = asObject(payload.synchronization_plan);
  return {
    ...payload,
    action: "impact_preview",
    status: payload.ok === false ? "validation_failed" : "awaiting_approval",
    impact_analysis: {
      ...analysis,
      changes: asArray(analysis.changes),
      affected_artifacts: asArray(analysis.affected_artifacts),
      unaffected_artifacts: asArray(analysis.unaffected_artifacts),
      unresolved_questions: asArray(analysis.unresolved_questions),
      warnings: asArray(analysis.warnings),
      affected_domains: asArray(analysis.affected_domains),
    },
    system_patch: {
      ...patch,
      operations: asArray(patch.operations),
      affected_artifacts: asArray(patch.affected_artifacts),
      validation_plan: asArray(patch.validation_plan),
    },
    synchronization_plan: {
      ...synchronizationPlan,
      artifacts: asArray(synchronizationPlan.artifacts),
      proposed_values: asObject(synchronizationPlan.proposed_values),
    },
  };
}

export function groupSystemPatchChanges(preview) {
  const changes = asArray(preview?.impact_analysis?.changes);
  return Object.fromEntries(
    SYSTEM_PATCH_SECTIONS.map((section) => [
      section.id,
      changes.filter((change) => change?.domain === section.id),
    ]),
  );
}

export function systemPatchPreviewSummary(preview) {
  if (!preview) return null;
  if (preview.action === "undo") {
    const record = preview.history_record || {};
    return {
      title: record.user_request || record.intent_summary || "Undo last system patch",
      baseRevision: record.new_revision || record.base_revision || 0,
      domainCount: Number(record.impact_summary?.affected_domains?.length || 0),
      artifactCount: Number(record.artifacts_changed?.length || 0),
      verificationCount: 0,
      unresolvedCount: 0,
      riskLevel: "reversible",
      operationCount: Number(record.operations?.length || 0),
    };
  }
  const analysis = preview.impact_analysis || {};
  const patch = preview.system_patch || {};
  const requestText = String(analysis.request?.summary || patch.intent_summary || "Proposed system change").trim();
  const intentTitle = String(patch.intent_summary || "").trim();
  const titleSource = intentTitle && intentTitle.length < requestText.length ? intentTitle : requestText;
  return {
    title: compactSystemPatchRequest(titleSource),
    requestText,
    baseRevision: Number(analysis.base_revision || patch.base_revision || 0),
    domainCount: new Set(asArray(analysis.changes).map((item) => item?.domain).filter(Boolean)).size,
    artifactCount: asArray(preview.synchronization_plan?.artifacts).length || asArray(analysis.affected_artifacts).length,
    verificationCount: asArray(analysis.changes).filter((item) => item?.verification_required).length,
    unresolvedCount: asArray(analysis.unresolved_questions).length,
    riskLevel: analysis.risk_level || patch.risk_level || "medium",
    operationCount: asArray(patch.operations).length,
  };
}

export function impactTypeLabel(value) {
  return IMPACT_LABELS[value] || humanizeSystemPatchToken(value || "impact");
}

export function systemPatchApplyBlockReason(preview, currentRevision) {
  if (!preview) return "No patch preview is available.";
  if (preview.action === "undo") return preview.undo_available ? "" : "There is no reversible patch to undo.";
  const baseRevision = Number(preview.system_patch?.base_revision || preview.impact_analysis?.base_revision || 0);
  const activeRevision = Number(currentRevision || 0);
  if (baseRevision && activeRevision && baseRevision !== activeRevision) {
    return `This preview targets revision ${baseRevision}, but the project is now revision ${activeRevision}.`;
  }
  const validationErrors = asArray(preview.patch_validation?.errors);
  if (validationErrors.length) {
    return validationErrors[0]?.message || "The generated patch failed validation and must be regenerated.";
  }
  const status = String(preview.status || "").trim();
  if (preview.ok === false || status === "validation_failed") return "The generated patch failed validation and must be regenerated.";
  if (status === "revision_conflict") return "The project changed after this preview was generated.";
  if (!baseRevision) return "The patch has no base revision.";
  if (!asArray(preview.system_patch?.operations).length) return "The patch contains no operations.";
  // Older project-memory snapshots did not persist the normalized approval
  // status. A structurally complete, handled preview with no validation error
  // is still the same pending candidate and must remain actionable after reload.
  if (status && status !== "awaiting_approval") return "This patch is not awaiting approval.";
  return "";
}

export function systemPatchCanApply(preview, currentRevision) {
  return systemPatchApplyBlockReason(preview, currentRevision) === "";
}

export function mergePatchedCanvasNodes(currentNodes, generatedNodes) {
  const currentById = new Map(asArray(currentNodes).map((node) => [node?.id, node]));
  return asArray(generatedNodes).map((node) => {
    const existing = currentById.get(node?.id);
    if (!existing) return node;
    const preservedUi = {};
    for (const key of [
      "manual_metadata",
      "userNotes",
      "custom_metadata",
      "positionLocked",
      "position_locked",
      "locked",
      "pinned",
      "ui",
    ]) {
      if (existing[key] !== undefined) preservedUi[key] = existing[key];
    }
    return {
      ...node,
      ...preservedUi,
      x: Number.isFinite(existing.x) ? existing.x : node.x,
      y: Number.isFinite(existing.y) ? existing.y : node.y,
    };
  });
}

export function affectedSystemPatchNodeIds(preview) {
  return [...new Set(
    asArray(preview?.impact_analysis?.changes)
      .flatMap((change) => asArray(change?.target_ids))
      .filter(Boolean),
  )];
}
