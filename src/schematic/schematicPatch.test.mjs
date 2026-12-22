import assert from "node:assert/strict";
import test from "node:test";
import {
  compactSchematicPatchHistory,
  normalizeSchematicPatchPreview,
  patchPreviewSummary,
} from "./schematicPatch.js";

test("patch preview summary reports preservation and validation deltas", () => {
  const preview = normalizeSchematicPatchPreview({
    ok: true,
    safe_to_apply: true,
    patch_program: { intent_summary: "Replace MCU", base_schematic_revision: 12, operations: [{ op: "replace_part" }] },
    validation_counts_before: { structural_blockers: 2, verification_items: 3 },
    validation_counts_after: { structural_blockers: 0, verification_items: 2 },
    diff: { parts_replaced: ["mcu"], untouched_parts: 5, untouched_nets: 4, untouched_manual_traces: 4 },
  });
  const summary = patchPreviewSummary(preview);
  assert.equal(summary.intent, "Replace MCU");
  assert.equal(summary.blockersBefore, 2);
  assert.equal(summary.blockersAfter, 0);
  assert.deepEqual(summary.partsReplaced, ["mcu"]);
  assert.equal(summary.untouchedManualTraces, 4);
});

test("patch history remains bounded and retains inverse patches", () => {
  const records = Array.from({ length: 35 }, (_, index) => ({ patch_id: `p${index}`, inverse_patch: { command_type: "patch" } }));
  const compact = compactSchematicPatchHistory(records);
  assert.equal(compact.length, 30);
  assert.equal(compact[0].patch_id, "p5");
  assert.equal(compact.at(-1).inverse_patch.command_type, "patch");
});
