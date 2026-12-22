import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

import { architectureAllowsDownstreamGeneration } from "./architectureResponsePolicy.js";

const completeGate = {
  complete: true,
  blocker_count: 0,
  error_count: 0,
  warning_count: 2,
  all_must_requirements_have_implementation: true,
  all_must_requirements_have_verification: true,
  canonical_model_schema_valid: true,
};

function buildableArchitecture(modelKey = "canonical_model") {
  return {
    components: [{ id: "controller" }, { id: "motor" }],
    connections: [{ id: "control", from: "controller", to: "motor" }],
    structural_blockers: [],
    commit_allowed: true,
    buildable: true,
    downstream_generation_allowed: true,
    lifecycle_state: "buildable_unverified",
    canonical_completion_gate: completeGate,
    [modelKey]: {
      schema_version: "7.0",
      revision: 3,
      status: "complete",
      completion_gate: completeGate,
      projection_metadata: {
        canonical_revision: 3,
        validation_status: "complete",
        downstream_generation_allowed: true,
      },
    },
  };
}

test("buildable_unverified is downstream-ready when the canonical backend gate authorizes it", () => {
  assert.equal(architectureAllowsDownstreamGeneration(buildableArchitecture()), true);
  assert.equal(architectureAllowsDownstreamGeneration(buildableArchitecture("system_model")), true);
});

test("evidence-pending labels do not override a complete structural release gate", () => {
  const architecture = buildableArchitecture();
  architecture.verification_items = [{ status: "unverified", message: "Bench test pending" }];
  architecture.canonical_model.requirements = [{ id: "REQ-1", evidence_state: "unverified" }];
  assert.equal(architectureAllowsDownstreamGeneration(architecture), true);
});

test("blockers or missing backend release authorization still prevent downstream generation", () => {
  const blocked = buildableArchitecture();
  blocked.structural_blockers = [{ rule_id: "POWER.MISSING_RETURN" }];
  assert.equal(architectureAllowsDownstreamGeneration(blocked), false);

  const unauthorized = buildableArchitecture();
  unauthorized.downstream_generation_allowed = false;
  assert.equal(architectureAllowsDownstreamGeneration(unauthorized), false);
});

test("App resolves canonical_model and uses the centralized downstream policy", () => {
  const source = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
  assert.match(source, /architectureModel\?\.canonical_model/);
  assert.match(source, /const architectureArtifactReady = architectureAllowsDownstreamGeneration\(architectureModel\)/);
  assert.doesNotMatch(source, /architectureReleaseReady\s*&&/);
});
