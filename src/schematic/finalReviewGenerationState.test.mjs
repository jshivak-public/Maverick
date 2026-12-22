import assert from "node:assert/strict";
import test from "node:test";

import {
  buildSchematicGenerationReceipt,
  canonicalSchematicStateFromConnections,
  stampCanonicalSchematic,
  stampWorkingSchematicCandidate,
} from "./generationState.js";

function baseState() {
  return {
    architectureSourceRevision: 7,
    canonicalArchitectureSource: {
      electrical_design: {
        architecture_revision_id: "arch-7",
        electrical_design_revision_id: "elec-11",
        implementation_roles: [
          { id: "role-mcu", component_id: "mcu", implementation_class: "bare_ic", included_in_electrical_realization: true },
        ],
        selected_parts: [
          { id: "part-mcu", component_id: "mcu", manufacturer: "Example", mpn: "MCU-1" },
        ],
        physical_terminals: [
          { id: "term-a", part_id: "part-mcu", physical_pin_number: "1", status: "document_supported" },
          { id: "term-b", part_id: "part-mcu", physical_pin_number: "2", status: "deterministically_verified" },
        ],
        terminal_resolution_summary: { unresolved_endpoint_ids: [], decision_endpoint_ids: [] },
        support_synthesis_summary: { required_support_component_count: 1, unresolved_component_ids: [], provisional_component_ids: [] },
        electrical_analysis_summary: { calculation_count: 3, pass_count: 3 },
        findings: [],
      },
    },
    canonicalSemanticNetlist: [
      { id: "net-uart", endpoints: [{ physical_terminal_id: "term-a" }, { physical_terminal_id: "term-b" }] },
    ],
    traces: [
      {
        id: "trace-uart",
        netId: "net-uart",
        points: [
          { x: 10, y: 20, pinId: "term-a" },
          { x: 50, y: 20 },
          { x: 50, y: 60, pinId: "term-b" },
        ],
      },
    ],
  };
}

test("canonical receipt contains the complete machine-readable release contract", () => {
  const receipt = buildSchematicGenerationReceipt(baseState(), { review_status: "approved", release_status: "released" });
  assert.deepEqual(new Set(Object.keys(receipt)), new Set([
    "architecture_revision_id",
    "electrical_revision_id",
    "selected_part_count",
    "unresolved_part_count",
    "verified_pin_count",
    "unresolved_pin_count",
    "support_obligations",
    "calculation_summary",
    "deterministic_blockers",
    "pending_dependencies",
    "verification_items",
    "advisories",
    "review_status",
    "netlist_hash",
    "render_hash",
    "release_status",
  ]));
  assert.equal(receipt.architecture_revision_id, "arch-7");
  assert.equal(receipt.electrical_revision_id, "elec-11");
  assert.equal(receipt.selected_part_count, 1);
  assert.equal(receipt.unresolved_part_count, 0);
  assert.equal(receipt.verified_pin_count, 2);
  assert.equal(receipt.release_status, "released");
});

test("render hash ignores XY geometry but changes when rendered connectivity changes", () => {
  const original = baseState();
  const moved = structuredClone(original);
  moved.traces[0].points[0].x = 900;
  moved.traces[0].points[1].x = 920;
  moved.traces[0].points[1].y = 480;
  const changedEndpoint = structuredClone(original);
  changedEndpoint.traces[0].points[2].pinId = "term-c";

  const originalReceipt = buildSchematicGenerationReceipt(original);
  const movedReceipt = buildSchematicGenerationReceipt(moved);
  const changedReceipt = buildSchematicGenerationReceipt(changedEndpoint);
  assert.equal(originalReceipt.render_hash, movedReceipt.render_hash);
  assert.notEqual(originalReceipt.render_hash, changedReceipt.render_hash);
});

test("only canonical stamping creates a released generation receipt", () => {
  const state = baseState();
  const working = stampWorkingSchematicCandidate(state, {
    status: "reviewing",
    generation_receipt: { architecture_revision_id: "arch-7" },
  });
  assert.equal(working.schematicCanonical, false);
  assert.equal(working.generationReceipt.release_status, "working_candidate");

  const canonical = stampCanonicalSchematic(state, {
    status: "complete_reviewable",
    review_status: "approved",
    release_status: "released",
  });
  assert.equal(canonical.schematicCanonical, true);
  assert.equal(canonical.generationReceipt.review_status, "approved");
  assert.equal(canonical.generationReceipt.release_status, "released");
  assert.ok(canonical.generationReceipt.netlist_hash);
  assert.ok(canonical.generationReceipt.render_hash);
});


test("legacy canonical schematics receive a machine-readable release receipt on hydration", () => {
  const legacy = baseState();
  legacy.generatedFromArchitecture = true;
  legacy.schematicCanonical = true;
  legacy.workingSchematicCandidate = false;
  legacy.schematicGenerationStatus = "complete_reviewable";
  delete legacy.generationReceipt;
  const canonical = canonicalSchematicStateFromConnections({ canonicalState: legacy, state: legacy });
  assert.equal(canonical.generationReceipt.release_status, "released");
  assert.equal(canonical.generationReceipt.review_status, "legacy_release");
  assert.ok(canonical.generationReceipt.netlist_hash);
  assert.ok(canonical.generationReceipt.render_hash);
});
