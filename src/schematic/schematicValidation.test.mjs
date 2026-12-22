import test from "node:test";
import assert from "node:assert/strict";
import { mergeSchematicValidationSummaries, schematicValidationUnavailable } from "./schematicValidation.js";

test("merges architecture and post-conversion issues without weakening blockers", () => {
  const merged = mergeSchematicValidationSummaries(
    { issues: [{ id: "a", severity: "structural_blockers", message: "Architecture blocker" }] },
    { issues: [{ id: "s", severity: "verification", message: "Schematic review" }], stats: { trace_count: 2 } },
  );
  assert.equal(merged.counts.structural_blockers, 1);
  assert.equal(merged.counts.verification, 1);
  assert.equal(merged.status, "needs_structural_fix");
  assert.equal(merged.conversionStats.trace_count, 2);
});

test("validation transport failures never falsely mark a schematic structurally valid or blocked", () => {
  const result = schematicValidationUnavailable(new Error("offline"));
  assert.equal(result.counts.structural_blockers, 0);
  assert.equal(result.counts.verification, 1);
  assert.equal(result.status, "validation_unavailable");
});
