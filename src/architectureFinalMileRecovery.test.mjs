import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import {
  ARCHITECTURE_RECOVERY_STATES,
  architectureAllowsDownstreamGeneration,
  markArchitectureCommitted,
  markArchitectureWorking,
} from "./architectureResponsePolicy.js";

const assistantPath = new URL("./ArchitectureAssistant.jsx", import.meta.url);

function blockedArchitecture(recoveryState) {
  return {
    title: "Working architecture",
    architecture_revision: 4,
    components: [{ id: "battery" }, { id: "controller" }],
    connections: [{ id: "power", from: "battery", to: "controller" }],
    structural_blockers: [{
      rule_id: "UART.MISSING_TX_RX",
      subject_id: "controller",
      severity: "structural_blocker",
      blocking: true,
    }],
    recovery_state: recoveryState,
    automatic_repair_in_progress: recoveryState === ARCHITECTURE_RECOVERY_STATES.AUTOMATED_REPAIR_IN_PROGRESS,
    commit_allowed: false,
    downstream_generation_allowed: false,
    lifecycle_state: "working_architecture",
  };
}

test("working architecture keeps explicit automatic recovery state while remaining downstream locked", () => {
  const working = markArchitectureWorking(blockedArchitecture(ARCHITECTURE_RECOVERY_STATES.AUTOMATED_REPAIR_IN_PROGRESS), { revision: 4 });
  assert.equal(working.recovery_state, ARCHITECTURE_RECOVERY_STATES.AUTOMATED_REPAIR_IN_PROGRESS);
  assert.equal(working.automatic_repair_in_progress, true);
  assert.equal(architectureAllowsDownstreamGeneration(working), false);
});

test("exhausted recovery remains a visible working graph rather than becoming canonical", () => {
  const working = markArchitectureWorking(blockedArchitecture(ARCHITECTURE_RECOVERY_STATES.AUTOMATED_REPAIR_EXHAUSTED), { revision: 4 });
  assert.equal(working.recovery_state, ARCHITECTURE_RECOVERY_STATES.AUTOMATED_REPAIR_EXHAUSTED);
  assert.equal(working.commit_allowed, false);
  assert.equal(working.downstream_generation_allowed, false);
});

test("zero-blocker committed architecture exposes CANONICAL_READY and unlocks downstream", () => {
  const gate = {
    complete: true,
    blocker_count: 0,
    error_count: 0,
    warning_count: 0,
    all_must_requirements_have_implementation: true,
    all_must_requirements_have_verification: true,
    canonical_model_schema_valid: true,
  };
  const committed = markArchitectureCommitted({
    title: "Ready",
    architecture_revision: 5,
    components: [{ id: "battery" }, { id: "controller" }],
    connections: [{ id: "power", from: "battery", to: "controller" }],
    structural_blockers: [],
    commit_allowed: true,
    buildable: true,
    downstream_generation_allowed: true,
    lifecycle_state: "buildable_unverified",
    canonical_completion_gate: gate,
    canonical_model: {
      schema_version: "7.0",
      revision: 5,
      status: "complete",
      completion_gate: gate,
      projection_metadata: {
        canonical_revision: 5,
        validation_status: "complete",
        downstream_generation_allowed: true,
      },
    },
  }, { revision: 5 });

  assert.ok(committed);
  assert.equal(committed.recovery_state, ARCHITECTURE_RECOVERY_STATES.CANONICAL_READY);
  assert.equal(architectureAllowsDownstreamGeneration(committed), true);
});

test("architecture UI exposes retry-only final-mile recovery controls", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(assistant, /AUTOMATED_REPAIR_IN_PROGRESS/);
  assert.match(assistant, /WAITING_FOR_USER_DECISION/);
  assert.match(assistant, /WAITING_FOR_EXTERNAL_EVIDENCE/);
  assert.match(assistant, /AUTOMATED_REPAIR_EXHAUSTED/);
  assert.match(assistant, /Automatic architecture repair did not converge/);
  assert.match(assistant, /Canonical revision unchanged/);
  assert.match(assistant, /Downstream locked/);
  assert.match(assistant, /Retry automatic repair/);
  assert.match(assistant, /const manualRetryAvailable = working && \(automatedRepairExhausted \|\| repairPaused\)/);
  assert.match(assistant, /onClick=\{\(\) => onRecoverArchitecture\?\.\(workingCandidate \|\| undefined\)\}/);
  assert.equal(assistant.includes("Resolve provable"), false);
});
