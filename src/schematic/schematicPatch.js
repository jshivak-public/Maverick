const list = (value) => (Array.isArray(value) ? value : []);
const text = (value) => String(value || "").trim();

export const EMPTY_SCHEMATIC_PATCH_PREVIEW = null;

export function normalizeSchematicPatchHistory(value) {
  return list(value)
    .filter((item) => item && typeof item === "object" && text(item.patch_id))
    .slice(-30);
}

export function compactSchematicPatchHistory(value) {
  return normalizeSchematicPatchHistory(value).map((record) => ({
    ...record,
    validation_before: record.validation_before || {},
    validation_after: record.validation_after || {},
    inverse_patch: record.inverse_patch || null,
  }));
}

export function normalizeSchematicPatchPreview(value) {
  if (!value || typeof value !== "object") return null;
  return {
    ...value,
    ok: Boolean(value.ok),
    safe_to_apply: Boolean(value.safe_to_apply),
    patch_program: value.patch_program && typeof value.patch_program === "object" ? value.patch_program : null,
    diff: value.diff && typeof value.diff === "object" ? value.diff : {},
    validation_counts_before: value.validation_counts_before || value.validation_before?.counts || {},
    validation_counts_after: value.validation_counts_after || value.validation_after?.counts || {},
    affected_part_ids: list(value.affected_part_ids),
    affected_net_ids: list(value.affected_net_ids),
    preview_fingerprint: text(value.preview_fingerprint),
  };
}

export function patchPreviewSummary(preview) {
  const normalized = normalizeSchematicPatchPreview(preview);
  if (!normalized) return null;
  const diff = normalized.diff;
  const before = normalized.validation_counts_before;
  const after = normalized.validation_counts_after;
  return {
    intent: text(normalized.patch_program?.intent_summary) || "Proposed schematic change",
    revision: normalized.patch_program?.base_schematic_revision,
    operationCount: list(normalized.patch_program?.operations).length,
    partsAdded: list(diff.parts_added),
    partsRemoved: list(diff.parts_removed),
    partsReplaced: list(diff.parts_replaced),
    netsAdded: list(diff.nets_added),
    netsRemoved: list(diff.nets_removed),
    netsRerouted: list(diff.nets_rerouted),
    manualTracesChanged: list(diff.manual_traces_changed),
    issuesAdded: list(diff.validation_issues_added),
    issuesResolved: list(diff.validation_issues_resolved),
    untouchedParts: Number(diff.untouched_parts || 0),
    untouchedNets: Number(diff.untouched_nets || 0),
    untouchedManualTraces: Number(diff.untouched_manual_traces || 0),
    blockersBefore: Number(before.structural_blockers || 0),
    blockersAfter: Number(after.structural_blockers || 0),
    verificationBefore: Number(before.verification_items || before.verification || 0),
    verificationAfter: Number(after.verification_items || after.verification || 0),
  };
}

export function schematicPatchHighlightRequest(preview) {
  const normalized = normalizeSchematicPatchPreview(preview);
  if (!normalized) return null;
  const partId = normalized.affected_part_ids[0] || "";
  const netId = normalized.affected_net_ids[0] || "";
  if (!partId && !netId) return null;
  return {
    id: `schematic-patch-${Date.now()}`,
    kind: "patch",
    issue: {
      subjectId: partId,
      focus: {
        kind: partId ? "component" : "net",
        partId,
        netId,
      },
    },
  };
}
