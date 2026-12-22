import test from "node:test";
import assert from "node:assert/strict";
import {
  applySemanticEvidencePatch,
  materialEvidenceFingerprint,
  mergeEvidenceMaterials,
  structuralBlockerCount,
} from "./evidenceReview.js";

test("merges documentation, procurement, and evidence without mixing the contracts", () => {
  const merged = mergeEvidenceMaterials(
    [{ id: "u1", name: "Sensor", category: "Sensor", documentation: { manufacturer: "ACME" } }],
    [{ id: "u1", documentation: { mpn: "A-1", datasheet_url: "https://example.com/a.pdf" }, procurement: { distributor_links: [{ provider: "DigiKey" }] }, evidence: { document_hash: "abc" } }],
  );
  assert.equal(merged[0].category, "Sensor");
  assert.equal(merged[0].documentation.manufacturer, "ACME");
  assert.equal(merged[0].documentation.mpn, "A-1");
  assert.equal(merged[0].procurement.distributor_links[0].provider, "DigiKey");
  assert.equal(merged[0].evidence.document_hash, "abc");
});

test("applies only semantic pin annotations and deterministic support requirements", () => {
  const state = {
    schematicParts: [{
      id: "u1",
      type: "blank_ic",
      x: 0,
      y: 0,
      pins: [
        { number: "1", label: "VIN" },
        { number: "2", label: "GND" },
      ],
    }],
    traces: [
      { points: [{ pinId: "u1-pin-1" }, { x: 32, y: 0 }], netId: "VCC", netClass: "POWER" },
      { points: [{ pinId: "u1-pin-2" }, { x: 32, y: 32 }], netId: "GND", netClass: "GND" },
    ],
  };
  const result = applySemanticEvidencePatch(state, {
    pin_patches: [{ partId: "u1", pinId: "u1-pin-1", function: "Supply input", datasheet_pin_number: "14" }],
    support_requirements: [{
      id: "EVIDENCE.DECOUPLING:u1",
      kind: "decoupling",
      targetPartId: "u1",
      positivePinId: "u1-pin-1",
      returnPinId: "u1-pin-2",
      positiveNetId: "VCC",
      returnNetId: "GND",
      label: "100 nF",
    }],
    verification_issues: [{ message: "Confirm package." }],
  }, 123);

  assert.equal(result.rejected, false);
  assert.equal(result.state.schematicParts[0].pins[0].datasheet_pin_number, "14");
  assert.equal(result.state.schematicParts[0].x, 0);
  assert.equal(result.addedSupportCount, 1);
  assert.equal(result.state.evidenceReview.reviewedAt, 123);
});

test("fingerprint is stable and blocker count defaults to zero", () => {
  const materials = [{ id: "u1", documentation: { mpn: "A-1" } }];
  assert.equal(materialEvidenceFingerprint(materials), materialEvidenceFingerprint(materials));
  assert.equal(structuralBlockerCount(null), 0);
});

test("applies typed connectivity and nonconductive trace actions deterministically", () => {
  const state = {
    schematicParts: [
      { id: "u1", pins: [{ number: "1", label: "OUT" }] },
      { id: "u2", pins: [{ number: "1", label: "IN" }] },
    ],
    traces: [
      {
        netId: "RF:1",
        netClass: "RF",
        points: [{ pinId: "u1-pin-1" }, { pinId: "u2-pin-1" }],
      },
    ],
  };
  const result = applySemanticEvidencePatch(state, {
    pin_patches: [],
    support_requirements: [],
    resolution_actions: [
      { type: "mark_nonconductive", netId: "RF:1" },
      {
        type: "connect_pins",
        fromPinId: "u1-pin-1",
        toPinId: "u2-pin-1",
        netId: "SIGNAL:1",
        netClass: "SIGNAL",
        label: "Verified signal",
      },
    ],
    verification_issues: [],
  });
  assert.equal(result.rejected, false);
  assert.equal(result.appliedActionCount, 1);
  assert.equal(result.state.traces[0].nonConductiveRelationship, true);
});

test("trace evidence selectors match one exact conductor instead of an entire shared power net", () => {
  const state = {
    schematicParts: [
      { id: "source", pins: [{ number: "1", label: "GND" }] },
      { id: "left", pins: [{ number: "1", label: "GND" }] },
      { id: "right", pins: [{ number: "1", label: "GND" }] },
    ],
    traces: [
      {
        netId: "GND_COMMON",
        sourceArchitectureEdgeId: "edge_left",
        points: [{ pinId: "source-pin-1" }, { pinId: "left-pin-1" }],
      },
      {
        netId: "GND_COMMON",
        sourceArchitectureEdgeId: "edge_right",
        points: [{ pinId: "source-pin-1" }, { pinId: "right-pin-1" }],
      },
    ],
  };
  const result = applySemanticEvidencePatch(state, {
    resolution_actions: [{
      type: "mark_nonconductive",
      netId: "GND_COMMON",
      sourceArchitectureEdgeId: "edge_left",
    }],
  });

  assert.equal(result.rejected, false);
  assert.equal(result.state.traces[0].nonConductiveRelationship, true);
  assert.equal(Boolean(result.state.traces[1].nonConductiveRelationship), false);
});
