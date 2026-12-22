import assert from "node:assert/strict";
import test from "node:test";
import {
  normalizeSchematicReleaseBlockers,
  projectSchematicPartForVerification,
  schematicRealizationPresentation,
  schematicReviewPresentation,
  stampCanonicalSchematic,
  stampWorkingSchematicCandidate,
} from "./generationState.js";

const planState = (id) => ({
  generatedFromArchitecture: true,
  schematicParts: [{ id }],
  traces: [{ id: `${id}:logical` }],
});

test("schematic blockers and pending electrical dependencies remain distinct", () => {
  const ui = schematicReviewPresentation({
    generationState: {
      working: true,
      status: "parts_resolving",
      progress: {
        blocking_roots: 3,
        pending_dependencies: 99,
        verification_items: 13,
        primary_parts: { completed: 2, total: 12 },
      },
    },
    schematicBlockerCount: 5,
    schematicVerificationCount: 2,
    safeAutomaticRepairCount: 1,
  });

  assert.equal(ui.candidate.structuralErcBlockers, 5);
  assert.equal(ui.realization.blockingRoots, 3);
  assert.equal(ui.realization.pendingDependencies, 99);
  assert.equal(ui.realization.verificationItems, 13);
  assert.notEqual(ui.candidate.structuralErcBlockers, ui.realization.pendingDependencies);
});

test("logical connectivity is explicitly labeled before physical netlist authority", () => {
  const ui = schematicRealizationPresentation({
    working: true,
    status: "pins_resolving",
    progress: {
      physical_netlist_authoritative: false,
      primary_parts: { completed: 2, total: 12 },
      pins_verified: { completed: 0, total: 72 },
      support_circuits: { completed: 1, total: 2 },
      electrical_gates: { completed: 0, total: 0, pending: 7, declared: 7 },
    },
  });

  assert.equal(ui.artifactLabel, "Logical schematic draft");
  assert.match(ui.artifactDetail, /design intent/i);
  assert.match(ui.artifactDetail, /not yet verified physical-pin wiring/i);
  assert.equal(ui.physicalTerminalsText, "waiting on part evidence");
  assert.equal(ui.electricalGatesText, "pending");
});

test("canonical schematic is visually and semantically distinct from a working candidate", () => {
  const canonicalState = stampCanonicalSchematic(planState("released"), {
    status: "complete_reviewable",
    progress: {
      physical_netlist_authoritative: true,
      electrical_gates: { completed: 7, total: 7, applicable: 7, pending: 0, declared: 7 },
    },
  });
  const workingState = stampWorkingSchematicCandidate(planState("candidate"), {
    status: "wiring_partial",
    progress: { physical_netlist_authoritative: false },
  });

  const canonical = schematicRealizationPresentation({
    working: canonicalState.workingSchematicCandidate,
    status: canonicalState.schematicGenerationStatus,
    progress: canonicalState.schematicGenerationProgress,
  });
  const working = schematicRealizationPresentation({
    working: workingState.workingSchematicCandidate,
    status: workingState.schematicGenerationStatus,
    progress: workingState.schematicGenerationProgress,
  });

  assert.equal(canonical.artifactLabel, "Canonical schematic");
  assert.equal(canonical.stageLabel, "Complete reviewable schematic");
  assert.notEqual(canonical.artifactLabel, working.artifactLabel);
});

test("realization stage labels advance from part resolution through ERC", () => {
  const stages = [
    ["parts_resolving", "Resolving primary parts"],
    ["pins_resolving", "Resolving physical terminals"],
    ["support_synthesis", "Synthesizing support circuits"],
    ["wiring_partial", "Building physical netlist"],
    ["electrically_blocked", "Running electrical checks"],
    ["complete_reviewable", "Complete reviewable schematic"],
  ];

  for (const [status, expected] of stages) {
    const ui = schematicRealizationPresentation({
      working: status !== "complete_reviewable",
      status,
      progress: {
        status,
        physical_netlist_authoritative: ["electrically_blocked", "complete_reviewable"].includes(status),
      },
    });
    assert.equal(ui.stageLabel, expected);
  }
});

test("stalled automatic realization keeps the best working candidate visible", () => {
  const working = stampWorkingSchematicCandidate(planState("stalled-candidate"), {
    status: "parts_resolving",
    progress: {
      blocking_roots: 2,
      pending_dependencies: 84,
      verification_items: 13,
      automatic_realization_stalled: true,
      maverick_continuing_automatically: false,
      physical_netlist_authoritative: false,
    },
  });
  const ui = schematicRealizationPresentation({
    working: working.workingSchematicCandidate,
    status: working.schematicGenerationStatus,
    progress: working.schematicGenerationProgress,
  });

  assert.equal(working.schematicParts[0].id, "stalled-candidate");
  assert.equal(working.workingSchematicCandidate, true);
  assert.equal(ui.stalled, true);
  assert.equal(ui.stageLabel, "Automatic realization stalled");
  assert.equal(ui.continuationText, "Automatic electrical realization did not converge.");
  assert.equal(ui.pendingDependencies, 84);
  assert.equal(ui.blockingRoots, 2);
});

test("stalled root-cause list excludes dependent and verification findings", () => {
  const ui = schematicRealizationPresentation({
    working: true,
    status: "parts_resolving",
    rootBlockers: [
      { code: "PART_RESOLUTION.UNRESOLVED", classification: "blocker", is_root_cause_representative: true, subject_id: "mcu", message: "MCU unresolved" },
      { code: "PHYSICAL_TERMINAL.WAITING", classification: "pending_dependency", is_root_cause_representative: false, subject_id: "mcu:pin:1" },
      { code: "PART.EVIDENCE", classification: "verification_required", subject_id: "mcu" },
    ],
    progress: { automatic_realization_stalled: true, maverick_continuing_automatically: false },
  });

  assert.equal(ui.rootBlockers.length, 1);
  assert.equal(ui.rootBlockers[0].code, "PART_RESOLUTION.UNRESOLVED");
});

test("candidate review counts expose safe automatic repairs separately", () => {
  const ui = schematicReviewPresentation({
    generationState: { working: true, progress: { pending_dependencies: 20 } },
    schematicBlockerCount: 4,
    schematicVerificationCount: 7,
    safeAutomaticRepairCount: 3,
  });
  assert.deepEqual(ui.candidate, {
    structuralErcBlockers: 4,
    verificationItems: 7,
    safeAutomaticRepairs: 3,
  });
});


test("release blocker presentation does not hide verification-blocked roots", () => {
  const releaseBlockers = [
    {
      id: "esc",
      code: "PART_RESOLUTION.UNRESOLVED",
      classification: "blocker",
      subject_id: "esc",
      artifact_release_blocking: true,
      is_root_cause_representative: true,
    },
    {
      id: "motor",
      code: "PART.EVIDENCE",
      classification: "verification_required",
      subject_id: "motor_bank",
      verification_required: true,
      artifact_release_blocking: true,
      is_root_cause_representative: true,
    },
    {
      id: "motor-pin",
      classification: "pending_dependency",
      subject_id: "motor_bank:pin",
      artifact_release_blocking: false,
      is_root_cause_representative: false,
    },
  ];
  assert.equal(normalizeSchematicReleaseBlockers(releaseBlockers).length, 2);

  const ui = schematicRealizationPresentation({
    working: true,
    artifactViewMode: "verified",
    status: "parts_resolving",
    releaseBlockers,
    progress: {
      release_blocker_count: 2,
      verification_blocker_count: 1,
      verification_coverage: { verified: 9, total: 13, component_ids: ["mcu"] },
    },
  });
  assert.equal(ui.artifactLabel, "Verified projection");
  assert.equal(ui.verificationCoverageText, "9 / 13");
  assert.equal(ui.releaseBlockerCount, 2);
  assert.equal(ui.verificationBlockerCount, 1);
  assert.equal(ui.releaseBlockers.length, 2);
});

test("verified projection masks unverified commercial identity without deleting the role", () => {
  const progress = {
    verification_coverage: {
      verified: 1,
      total: 2,
      component_ids: ["mcu"],
      unverified_component_ids: ["esc"],
    },
  };
  const verified = projectSchematicPartForVerification({
    id: "part-mcu",
    label: "STM32F405RGT6",
    sourceComponentIds: ["mcu"],
    architectureType: "Controller",
  }, progress);
  const blocked = projectSchematicPartForVerification({
    id: "part-esc",
    label: "Some exact ESC identity",
    sourceComponentIds: ["esc"],
    architectureType: "Motor Controller",
  }, progress);

  assert.equal(verified.masked, false);
  assert.equal(verified.part.label, "STM32F405RGT6");
  assert.equal(blocked.masked, true);
  assert.match(blocked.part.label, /Motor Controller/);
  assert.doesNotMatch(blocked.part.label, /Some exact ESC identity/);
});

test("working candidate keeps unverified implementation visible but never canonicalizes it", () => {
  const ui = schematicRealizationPresentation({
    working: true,
    artifactViewMode: "working",
    status: "wiring_partial",
    progress: {
      verification_coverage: { verified: 11, total: 13, component_ids: [] },
      release_blocker_count: 2,
      canonical_release_ready: false,
      physical_netlist_authoritative: true,
    },
  });
  assert.equal(ui.artifactLabel, "Working implementation candidate");
  assert.match(ui.artifactDetail, /cannot be promoted to canonical release/i);
  assert.equal(ui.verificationCoverageText, "11 / 13");
});
