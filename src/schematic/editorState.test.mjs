import test from "node:test";
import assert from "node:assert/strict";
import { clientPointToSchematicPoint, initialGenerationSupportRequirements, inspectSchematicHydrationReceipt, lockedPartPositionMap, markManualPartPosition, mergeGeneratedSchematicWithProtectedEdits, mergeHydratedParts, mergeSchematicStateManualPositions, restoreLockedPartPositions, schematicEditorEmissionMatchesGeneration } from "./editorState.js";

test("zoomed and panned pointer coordinates are converted exactly once", () => {
  assert.deepEqual(clientPointToSchematicPoint({
    clientX: 580,
    clientY: 390,
    rect: { left: 100, top: 50, width: 640, height: 480 },
    offset: { x: 64, y: -32 },
    zoom: 2,
  }), { x: 48, y: 64 });
});


test("generated schematic success requires a matching editor hydration receipt", () => {
  assert.deepEqual(
    inspectSchematicHydrationReceipt(
      { commitId: "generation-1", partCount: 16, traceCount: 44 },
      { commitId: "generation-1", partCount: 16, netCount: 30 },
    ),
    {
      ok: true,
      reviewRequired: false,
      commitId: "generation-1",
      partCount: 16,
      traceCount: 44,
      expectedPartCount: 16,
      expectedNetCount: 30,
      renderedRouteIssueCount: 0,
      structuralRouteIssueCount: 0,
      renderedRouteIssues: [],
      errors: [],
    },
  );

  const stale = inspectSchematicHydrationReceipt(
    { commitId: "old-generation", partCount: 0, traceCount: 0 },
    { commitId: "generation-2", partCount: 16, netCount: 30 },
  );
  assert.equal(stale.ok, false);
  assert.match(stale.errors.join(" "), /stale generation commit/);
  assert.match(stale.errors.join(" "), /zero electrical parts/);
  assert.match(stale.errors.join(" "), /zero traces/);
});


test("stale editor emissions cannot erase a newly generated schematic commit", () => {
  assert.equal(
    schematicEditorEmissionMatchesGeneration(
      { generationCommitId: "generation-new", schematicParts: [{ id: "battery" }] },
      { generationCommitId: "", schematicParts: [] },
    ),
    false,
  );
  assert.equal(
    schematicEditorEmissionMatchesGeneration(
      { generationCommitId: "generation-new" },
      { generationCommitId: "generation-new", schematicParts: [{ id: "battery" }] },
    ),
    true,
  );
  assert.equal(
    schematicEditorEmissionMatchesGeneration(
      { schematicParts: [] },
      { schematicParts: [{ id: "battery" }] },
    ),
    true,
  );
});


test("generated schematic hydration succeeds while rendered conductor defects remain reviewable", () => {
  const result = inspectSchematicHydrationReceipt(
    {
      commitId: "generation-routes",
      partCount: 8,
      traceCount: 12,
      renderedRouteIssueCount: 1,
      structuralRouteIssueCount: 1,
      renderedRouteIssues: [{
        code: "SCHEMATIC.ROUTE_END_NOT_SNAPPED",
        severity: "structural_blockers",
        requiredRenderedRoute: true,
        subjectLabel: "Fuse output",
      }],
    },
    { commitId: "generation-routes", partCount: 8, netCount: 12 },
  );
  assert.equal(result.ok, true);
  assert.equal(result.reviewRequired, true);
  assert.equal(result.structuralRouteIssueCount, 1);
  assert.equal(result.renderedRouteIssues[0].subjectLabel, "Fuse output");
  assert.deepEqual(result.errors, []);
});

test("manual position survives stale hydration and serialization-shaped rerenders", () => {
  const moved = markManualPartPosition({ id: "camera", x: 0, y: 0 }, 160, -64, 3);
  const [merged] = mergeHydratedParts([moved], [{ id: "camera", x: 16, y: 32 }]);
  assert.deepEqual({ x: merged.x, y: merged.y }, { x: 160, y: -64 });
  assert.equal(merged.placement_source, "manual");
  assert.equal(merged.layout_locked, true);
});

test("newer explicit manual revisions can implement undo or remote patches", () => {
  const current = markManualPartPosition({ id: "camera" }, 160, -64, 3);
  const incoming = markManualPartPosition({ id: "camera" }, 32, 48, 4);
  assert.deepEqual(mergeHydratedParts([current], [incoming])[0], incoming);
});

test("stale async metadata responses cannot overwrite newer manual geometry", () => {
  const current = {
    schematicRevision: 8,
    schematicParts: [markManualPartPosition({ id: "camera", validation: "old" }, 192, -80, 4)],
  };
  const incoming = {
    schematicRevision: 7,
    schematicParts: [{ id: "camera", x: 16, y: 32, validation: "reviewed" }],
  };
  const merged = mergeSchematicStateManualPositions(current, incoming);
  assert.deepEqual({ x: merged.schematicParts[0].x, y: merged.schematicParts[0].y }, { x: 192, y: -80 });
  assert.equal(merged.schematicParts[0].validation, "reviewed");
});

test("generation preserves user and imported edits and drops only proven placeholders", () => {
  const current = {
    schematicParts: [
      { id: "user_led", type: "led", source: "user_added", x: 32, y: 48 },
      { id: "imported_led", type: "led", source: "imported", x: 80, y: 96 },
      { id: "legacy_led", type: "led", x: 0, y: 0 },
      { id: "preview_led", type: "led", source: "palette_preview", x: 0, y: 0 },
    ],
    traces: [],
  };
  const generated = { schematicParts: [{ id: "arch_controller", type: "blank_ic", source: "architecture_component" }], traces: [] };
  const merged = mergeGeneratedSchematicWithProtectedEdits(current, generated);
  assert.deepEqual(merged.schematicParts.map((part) => part.id), ["arch_controller", "user_led", "imported_led", "legacy_led"]);
});

test("only a brand-new generation accepts fully typed deterministic support automatically", () => {
  const requirement = {
    id: "SUPPORT.DECOUPLING:camera:5v", kind: "decoupling", required: true,
    confidence: 1, provenance: "deterministic_support_policy", label: "100 nF",
    targetPartId: "camera", positivePinId: "camera-pin-1", returnPinId: "camera-pin-2",
    positiveNetId: "5V", returnNetId: "GND",
  };
  assert.deepEqual(
    initialGenerationSupportRequirements(
      { generatedByAi: true, schematicRevision: 1, supportAutoMaterializationEligible: true },
      { support_requirements: [requirement] },
    ),
    [requirement],
  );
  assert.deepEqual(
    initialGenerationSupportRequirements(
      { generatedByAi: true, schematicRevision: 2, supportAutoMaterializationEligible: true },
      { support_requirements: [requirement] },
    ),
    [],
  );
  assert.deepEqual(
    initialGenerationSupportRequirements(
      { generatedByAi: true, schematicRevision: 1, supportAutoMaterializationEligible: true },
      { support_requirements: [{ ...requirement, confidence: 0.5 }] },
    ),
    [],
  );
});


test("first-run support materialization does not add external passives to finished modules", () => {
  const requirement = {
    id: "SUPPORT.DECOUPLING:nucleo:5v", kind: "decoupling", required: true,
    confidence: 1, provenance: "deterministic_support_policy", label: "100 nF",
    targetPartId: "nucleo", positivePinId: "nucleo-pin-1", returnPinId: "nucleo-pin-2",
    positiveNetId: "5V", returnNetId: "GND",
  };
  const state = {
    generatedByAi: true, schematicRevision: 1, supportAutoMaterializationEligible: true,
    schematicParts: [{ id: "nucleo", label: "STMicroelectronics NUCLEO-F405RG development board" }],
  };
  assert.deepEqual(initialGenerationSupportRequirements(state, { support_requirements: [requirement] }), []);
  assert.deepEqual(
    initialGenerationSupportRequirements(
      { ...state, schematicParts: [{ ...state.schematicParts[0], requiresExternalDecoupling: true }] },
      { support_requirements: [requirement] },
    ),
    [requirement],
  );
});

test("layout restoration changes only locked parts", () => {
  const before = [markManualPartPosition({ id: "manual" }, 80, 96, 2), { id: "generated", x: 0, y: 0 }];
  const laidOut = [{ ...before[0], x: 400, y: 400 }, { ...before[1], x: 160, y: 160 }];
  const restored = restoreLockedPartPositions(laidOut, lockedPartPositionMap(before));
  assert.deepEqual(restored.map(({ id, x, y }) => ({ id, x, y })), [{ id: "manual", x: 80, y: 96 }, { id: "generated", x: 160, y: 160 }]);
});
