import assert from "node:assert/strict";
import test from "node:test";

import {
  architectureCanCommit,
  architectureCanDisplay,
  architectureAllowsDraftGeneration,
  architectureAllowsDownstreamGeneration,
  architectureHasCurrentCanonicalAuthority,
  architectureHasUsableGraph,
  architectureIsBlockedCandidate,
  architectureStreamFingerprint,
  markArchitectureCommitted,
  markArchitectureWorking,
  shouldApplyArchitectureResponse,
  shouldRunIndependentArchitectureReview,
} from "./architectureResponsePolicy.js";

const currentGate = {
  complete: true,
  blocker_count: 0,
  error_count: 0,
  warning_count: 1,
  all_must_requirements_have_implementation: true,
  all_must_requirements_have_verification: true,
  canonical_model_schema_valid: true,
};

const currentCanonicalModel = {
  schema_version: "7.0",
  revision: 12,
  status: "complete",
  completion_gate: currentGate,
  projection_metadata: {
    canonical_revision: 12,
    validation_status: "complete",
    downstream_generation_allowed: true,
  },
};

const usable = {
  components: [{ id: "battery" }, { id: "controller" }],
  connections: [{ id: "power", from: "battery", to: "controller" }],
  structural_blockers: [],
  commit_allowed: true,
  buildable: true,
  lifecycle_state: "buildable_unverified",
  canonical_model: currentCanonicalModel,
  canonical_completion_gate: currentGate,
};

const blocked = {
  ...usable,
  structural_blockers: [{ rule_id: "POWER.MISSING_RETURN", message: "Controller return is missing." }],
  commit_allowed: false,
  buildable: false,
  lifecycle_state: "working_architecture",
  workspace_display_allowed: true,
  downstream_generation_allowed: false,
};

const emptyErrorShell = {
  title: "Architecture Candidate Incomplete",
  components: [],
  connections: [],
  materials: [],
  design_status: "generation_error",
};

test("zero-blocker generated graphs are reviewed and applied", () => {
  const finalData = { mode: "architecture", architecture: usable };
  assert.equal(architectureHasUsableGraph(usable), true);
  assert.equal(architectureCanDisplay(usable), true);
  assert.equal(architectureCanCommit(usable), true);
  assert.equal(shouldRunIndependentArchitectureReview({ requestMode: "agent", finalData, autoReview: true }), true);
  assert.equal(shouldApplyArchitectureResponse({ requestMode: "agent", finalData, architecture: usable }), true);
});

test("backend-authorized buildable candidates can seed downstream artifacts before physical verification", () => {
  assert.equal(architectureAllowsDownstreamGeneration(usable), true);
  const committed = markArchitectureCommitted(usable, {
    revision: 4,
    committedAt: "2026-08-02T00:00:00.000Z",
  });
  assert.equal(committed.lifecycle_state, "committed_architecture");
  assert.equal(committed.architecture_revision, 4);
  assert.equal(committed.downstream_generation_allowed, true);
  assert.equal(architectureAllowsDownstreamGeneration(committed), true);
});

test("legacy graphs remain viewable but cannot silently become newly verified", () => {
  const legacy = {
    components: usable.components,
    connections: usable.connections,
    structural_blockers: [],
    buildable: true,
  };
  assert.equal(architectureCanDisplay(legacy), true);
  assert.equal(architectureCanCommit(legacy), false);
  assert.equal(markArchitectureCommitted(legacy), null);
  assert.equal(architectureAllowsDownstreamGeneration(legacy), false);
});

test("stale release flags cannot promote a legacy or migrated graph", () => {
  const stale = {
    components: usable.components,
    connections: usable.connections,
    structural_blockers: [],
    commit_allowed: true,
    buildable: true,
    downstream_generation_allowed: true,
    lifecycle_state: "committed_architecture",
  };
  assert.equal(architectureCanDisplay(stale), true);
  assert.equal(architectureHasCurrentCanonicalAuthority(stale), false);
  assert.equal(architectureCanCommit(stale), false);
  assert.equal(architectureAllowsDownstreamGeneration(stale), false);
});

test("canonical release authority requires the current schema and matching validation provenance", () => {
  const oldSchema = {
    ...usable,
    canonical_model: { ...currentCanonicalModel, schema_version: "6.0" },
  };
  const staleRevision = {
    ...usable,
    canonical_model: {
      ...currentCanonicalModel,
      projection_metadata: {
        ...currentCanonicalModel.projection_metadata,
        canonical_revision: 11,
      },
    },
  };
  const unvalidatedProjection = {
    ...usable,
    canonical_model: {
      ...currentCanonicalModel,
      projection_metadata: {
        ...currentCanonicalModel.projection_metadata,
        validation_status: "repair_required",
      },
    },
  };
  const contradictoryProjectedGate = {
    ...usable,
    canonical_completion_gate: { ...currentGate, complete: false },
  };

  for (const architecture of [oldSchema, staleRevision, unvalidatedProjection, contradictoryProjectedGate]) {
    assert.equal(architectureCanDisplay(architecture), true);
    assert.equal(architectureHasCurrentCanonicalAuthority(architecture), false);
    assert.equal(architectureCanCommit(architecture), false);
  }
});

test("a genuinely current canonical revision keeps the explicit commit path", () => {
  assert.equal(architectureHasCurrentCanonicalAuthority(usable), true);
  const committed = markArchitectureCommitted(usable, {
    revision: 12,
    committedAt: "2026-08-03T00:00:00.000Z",
  });
  assert.ok(committed);
  assert.equal(committed.lifecycle_state, "committed_architecture");
  assert.equal(architectureAllowsDownstreamGeneration(committed), true);
});

test("blocked working architectures render but cannot feed downstream artifacts", () => {
  assert.equal(markArchitectureCommitted(blocked), null);
  const working = markArchitectureWorking(blocked, { revision: 5 });
  assert.equal(working.lifecycle_state, "working_architecture");
  assert.equal(working.architecture_revision, 5);
  assert.equal(working.active_revision_replacement_allowed, true);
  assert.equal(working.downstream_generation_allowed, false);
  assert.equal(architectureAllowsDownstreamGeneration(working), false);
  assert.equal(architectureAllowsDraftGeneration(working), true);
});

test("substantial blocked candidates replace the visible working graph and keep blockers visible", () => {
  const finalData = { mode: "architecture", architecture: blocked };
  assert.equal(architectureHasUsableGraph(blocked), true);
  assert.equal(architectureCanDisplay(blocked), true);
  assert.equal(architectureCanCommit(blocked), false);
  assert.equal(architectureIsBlockedCandidate(blocked), true);
  assert.equal(shouldRunIndependentArchitectureReview({ requestMode: "agent", finalData, autoReview: true }), false);
  assert.equal(shouldApplyArchitectureResponse({ requestMode: "agent", finalData, architecture: blocked }), true);
});

test("empty generation-error shells never replace the current architecture", () => {
  const finalData = { mode: "architecture", architecture: emptyErrorShell, failure_type: "retryable_generation_failure" };
  assert.equal(architectureHasUsableGraph(emptyErrorShell), false);
  assert.equal(architectureCanDisplay(emptyErrorShell), false);
  assert.equal(shouldRunIndependentArchitectureReview({ requestMode: "agent", finalData }), false);
  assert.equal(shouldApplyArchitectureResponse({ requestMode: "agent", finalData, architecture: emptyErrorShell }), false);
});

test("independent architecture review defaults to manual", () => {
  const finalData = { mode: "architecture", architecture: usable };
  assert.equal(shouldRunIndependentArchitectureReview({ requestMode: "agent", finalData }), false);
});

test("frontend release promotion keeps every canonical-model alias synchronized", () => {
  const aliased = {
    ...usable,
    system_model: structuredClone(currentCanonicalModel),
    canonical_model: structuredClone(currentCanonicalModel),
    systemModel: structuredClone(currentCanonicalModel),
  };
  const committed = markArchitectureCommitted(aliased, { revision: 12 });
  assert.ok(committed);
  for (const key of ["system_model", "canonical_model", "systemModel"]) {
    assert.equal(committed[key].projection_metadata.downstream_generation_allowed, true);
    assert.equal(committed[key].projection_metadata.architecture_lifecycle_state, "committed_architecture");
  }

  const blockedAliases = {
    ...blocked,
    system_model: structuredClone(currentCanonicalModel),
    canonical_model: structuredClone(currentCanonicalModel),
    systemModel: structuredClone(currentCanonicalModel),
  };
  const working = markArchitectureWorking(blockedAliases, { revision: 13 });
  for (const key of ["system_model", "canonical_model", "systemModel"]) {
    assert.equal(working[key].projection_metadata.downstream_generation_allowed, false);
    assert.equal(working[key].projection_metadata.architecture_lifecycle_state, "working_architecture");
  }
});


test("stream fingerprints distinguish an unreleased snapshot from the final canonical release", () => {
  const workingSnapshot = {
    ...usable,
    canonical_model: undefined,
    canonical_completion_gate: undefined,
    commit_allowed: false,
    buildable: false,
    downstream_generation_allowed: false,
    lifecycle_state: "working_architecture",
    candidate_state: "working_architecture",
    repair_in_progress: true,
  };
  const finalRelease = {
    ...usable,
    downstream_generation_allowed: true,
    repair_in_progress: false,
  };
  assert.notEqual(
    architectureStreamFingerprint(workingSnapshot),
    architectureStreamFingerprint(finalRelease),
  );
});

test("canonical release metadata changes the fingerprint even when the graph and lifecycle label match", () => {
  const preCanonical = {
    ...usable,
    canonical_model: undefined,
    canonical_completion_gate: undefined,
    repair_in_progress: true,
  };
  const released = {
    ...usable,
    repair_in_progress: false,
  };
  assert.notEqual(
    architectureStreamFingerprint(preCanonical),
    architectureStreamFingerprint(released),
  );
});

test("exhausted repair candidates stay visible without replacing canonical authority", () => {
  const paused = {
    ...blocked,
    status_label: "Working architecture — repair paused",
    active_revision_replacement_allowed: false,
    recovery_exhausted: true,
    failure_type: "repair_exhausted",
  };
  const working = markArchitectureWorking(paused, { revision: 17 });
  assert.ok(working);
  assert.equal(working.status_label, "Working architecture — repair paused");
  assert.equal(working.active_revision_replacement_allowed, false);
  assert.equal(working.workspace_display_allowed, true);
  assert.equal(working.commit_allowed, false);
  assert.equal(working.downstream_generation_allowed, false);
  assert.equal(shouldApplyArchitectureResponse({
    requestMode: "agent",
    finalData: { mode: "architecture", architecture: paused },
    architecture: paused,
  }), true);
});
