import assert from "node:assert/strict";
import test from "node:test";
import {
  buildSchematicGenerationReceipt,
  canonicalSchematicStateFromConnections,
  downstreamCanonicalSchematic,
  isCanonicalSchematicState,
  normalizeSchematicGenerationProgress,
  schematicStatusLabel,
  stampCanonicalSchematic,
  stampWorkingSchematicCandidate,
} from "./generationState.js";

const planState = (id) => ({
  generatedFromArchitecture: true,
  schematicParts: [{ id }],
  traces: [{ id: `${id}-trace` }],
});

test("blocker-bearing working schematic remains visible but noncanonical", () => {
  const working = stampWorkingSchematicCandidate(planState("candidate"), {
    status: "electrically_blocked",
    progress: { blockers: 3, electrical_gates: { completed: 6, total: 7 } },
    message: "Three blockers remain.",
  });
  assert.equal(working.schematicParts[0].id, "candidate");
  assert.equal(working.workingSchematicCandidate, true);
  assert.equal(working.schematicCanonical, false);
  assert.equal(isCanonicalSchematicState(working), false);
  assert.equal(working.schematicGenerationProgress.blockers, 3);
});

test("working candidate status updates progressively without canonical promotion", () => {
  const first = stampWorkingSchematicCandidate(planState("candidate-v1"), {
    status: "parts_resolving",
    progress: { primary_parts: { completed: 8, total: 12 } },
  });
  const second = stampWorkingSchematicCandidate({ ...first, schematicParts: [{ id: "candidate-v2" }] }, {
    status: "pins_resolving",
    progress: { primary_parts: { completed: 12, total: 12 }, pins_verified: { completed: 22, total: 28 } },
  });
  assert.equal(first.schematicGenerationStatus, "parts_resolving");
  assert.equal(second.schematicGenerationStatus, "pins_resolving");
  assert.equal(second.schematicParts[0].id, "candidate-v2");
  assert.equal(second.schematicCanonical, false);
});

test("failed candidate preserves the previous canonical schematic", () => {
  const canonical = stampCanonicalSchematic(planState("released"), {
    progress: { electrical_gates: { completed: 7, total: 7 } },
  });
  const working = stampWorkingSchematicCandidate(planState("failed-candidate"), {
    status: "electrically_blocked",
    progress: { blockers: 2 },
  });
  const connections = { state: working, canonicalState: canonical };
  assert.equal(canonicalSchematicStateFromConnections(connections).schematicParts[0].id, "released");
  assert.equal(downstreamCanonicalSchematic(working, canonical).schematicParts[0].id, "released");
});

test("legacy released schematic hydrates as the preserved canonical revision", () => {
  const legacy = planState("legacy-release");
  const hydrated = canonicalSchematicStateFromConnections({ state: legacy });
  assert.equal(hydrated.schematicCanonical, true);
  assert.equal(hydrated.workingSchematicCandidate, false);
  assert.equal(downstreamCanonicalSchematic(null, hydrated), hydrated);
});

test("complete-reviewable promotion becomes canonical", () => {
  const canonical = stampCanonicalSchematic(planState("candidate"), {
    status: "complete_reviewable",
    progress: { electrical_gates: { completed: 7, total: 7 } },
  });
  assert.equal(isCanonicalSchematicState(canonical), true);
  assert.equal(canonical.workingSchematicCandidate, false);
  assert.equal(canonical.schematicGenerationStatus, "complete_reviewable");
  assert.equal(canonical.schematicGenerationProgress.maverick_continuing_automatically, false);
});

test("PCB/downstream selection never consumes a working candidate", () => {
  const working = stampWorkingSchematicCandidate(planState("draft"), { status: "wiring_partial" });
  assert.equal(downstreamCanonicalSchematic(working, null), null);
  const canonical = stampCanonicalSchematic(planState("release"), {});
  assert.equal(downstreamCanonicalSchematic(working, canonical), canonical);
});

test("progress/status text is a normalized projection of backend state", () => {
  const progress = normalizeSchematicGenerationProgress({
    status: "pins_resolving",
    primary_parts: { completed: 12, total: 14 },
    pins_verified: { completed: 38, total: 42 },
    support_circuits: { completed: 17, total: 19 },
    electrical_gates: { completed: 6, total: 7 },
    blocking_roots: 3,
    pending_dependencies: 27,
    verification_items: 4,
    advisories: 2,
  });
  assert.equal(progress.status, "pins_resolving");
  assert.deepEqual(progress.pins_verified, { completed: 38, total: 42 });
  assert.equal(progress.blockers, 3);
  assert.equal(progress.blocking_roots, 3);
  assert.equal(progress.pending_dependencies, 27);
  assert.equal(progress.verification, 4);
  assert.equal(progress.advisories, 2);
  assert.equal(schematicStatusLabel(progress.status), "Resolving physical terminals");
});


test("generation receipt exposes blocker roots separately from pending consequences", () => {
  const state = {
    canonicalArchitectureSource: { electrical_design: {
      implementation_roles: [{ component_id: "mcu", implementation_class: "bare_ic", included_in_electrical_realization: true }],
      selected_parts: [{ id: "part:mcu", component_id: "mcu" }],
      physical_terminals: [],
      findings: [
        { code: "PART_RESOLUTION.UNRESOLVED", severity: "blocker", classification: "blocker", is_root_cause_representative: true, subject_id: "mcu" },
        { code: "PHYSICAL_TERMINAL.CATALOG_EVIDENCE_REQUIRED", severity: "pending_dependency", classification: "pending_dependency", is_root_cause_representative: false, subject_id: "mcu" },
        { code: "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT", severity: "pending_dependency", classification: "pending_dependency", is_root_cause_representative: false, subject_id: "net:1:endpoint:1" },
      ],
      support_synthesis_summary: {},
      terminal_resolution_summary: {},
      electrical_analysis_summary: {},
    } },
    canonicalSemanticNetlist: [],
  };
  const receipt = buildSchematicGenerationReceipt(state, {});
  assert.equal(receipt.deterministic_blockers.length, 1);
  assert.equal(receipt.pending_dependencies.length, 2);
  assert.equal(receipt.verification_items.length, 0);
});
