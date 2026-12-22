import test from "node:test";
import assert from "node:assert/strict";
import {
  EMPTY_SCHEMATIC_AUDITOR_STATE,
  normalizeSchematicAuditorState,
  schematicAuditorStateFromResponse,
  currentSchematicReviewIssues,
  schematicGenerationIssues,
  schematicStructuralBlockerCount,
  toggleSchematicAuditorOperation,
} from "./schematicAuditor.js";

test("schematic auditor state normalizes safely", () => {
  assert.deepEqual(normalizeSchematicAuditorState(null), EMPTY_SCHEMATIC_AUDITOR_STATE);
});

test("schematic auditor response persists run, issues, and selected safe operations", () => {
  const state = schematicAuditorStateFromResponse(null, {
    schematic_auditor_run_id: "run_1",
    status: "audit_complete",
    schematic_revision_before: 2,
    schematic_revision_after: 2,
    issue_counts_before: { structural_blockers: 1 },
    issue_counts_after: { structural_blockers: 1 },
    issues: [{ issue_id: "route:1", proposed_operations: [{ operation_id: "op_1" }] }],
    operations: [{ operation_id: "op_1" }],
    selected_safe_operation_ids: ["op_1"],
  });
  assert.equal(state.currentRunId, "run_1");
  assert.equal(state.runs.length, 1);
  assert.deepEqual(state.selectedOperationIds, ["op_1"]);
});

test("schematic auditor operation selection is deterministic", () => {
  assert.deepEqual(toggleSchematicAuditorOperation(["a"], "b", true).sort(), ["a", "b"]);
  assert.deepEqual(toggleSchematicAuditorOperation(["a", "b"], "a", false), ["b"]);
});


test("current generation reviewer blocker is visible before post-layout review", () => {
  const issues = schematicGenerationIssues({
    status: "partial",
    can_commit: false,
    compiler_review: {
      approved: false,
      blocking_issues: [{
        rule_id: "ARCH.TOF_ADDRESS_CONTROL_UNWIRED",
        subject_id: "front_tof",
        message: "ToF address control is missing.",
      }],
      cycles: [{
        blocking_issues: [{
          rule_id: "OLD.REVIEW.CLAIM",
          subject_id: "old",
          message: "Historical finding that must not accumulate.",
        }],
      }],
    },
  });
  assert.equal(issues.length, 1);
  assert.equal(issues[0].rule_id, "ARCH.TOF_ADDRESS_CONTROL_UNWIRED");
  assert.equal(issues[0].severity, "structural_blockers");
  assert.equal(issues[0].source, "independent_reviewer");
});


test("committable schematic does not import architecture blockers into the schematic panel", () => {
  const issues = schematicGenerationIssues({
    status: "complete",
    can_commit: true,
    schematic_plan: { parts: [{ id: "controller" }] },
    architecture_blockers: [{
      rule_id: "POWER.VOLTAGE_INCOMPATIBLE",
      subject_id: "contactor_driver_coil_enable",
      message: "The source architecture edge needs review.",
    }],
    compiler_review: { approved: true, remaining_issues: [] },
  });
  assert.deepEqual(issues, []);
});


test("compiler review advisories remain non-blocking generation issues", () => {
  const issues = schematicGenerationIssues({
    status: "partial",
    compiler_review: {
      approved: false,
      remaining_issues: [{
        rule_id: "SCHEMATIC.VALUE_VERIFY",
        subject_id: "pullup",
        severity: "verification",
        blocking: false,
        message: "Confirm the provisional pull-up value from the selected module datasheet.",
      }],
    },
  });
  assert.equal(issues.length, 1);
  assert.equal(issues[0].severity, "verification");
  assert.equal(issues[0].blocking, false);
  assert.equal(schematicStructuralBlockerCount({ issues: [] }, { issues }), 0);
});

test("approved generation ignores historical reviewer findings that were resolved", () => {
  const issues = schematicGenerationIssues({
    status: "complete",
    compiler_review: {
      approved: true,
      remaining_issues: [],
      cycles: [{ blocking_issues: [{ rule_id: "OLD", subject_id: "old", message: "Resolved." }] }],
    },
  });
  assert.deepEqual(issues, []);
});

test("an explicit empty review response clears seeded generation blockers", () => {
  const seeded = normalizeSchematicAuditorState({
    issues: [{ issue_id: "old", severity: "structural_blockers", blocking: true }],
  });
  const cleared = schematicAuditorStateFromResponse(seeded, { remaining_issues: [] });
  assert.deepEqual(cleared.issues, []);
});

test("schematic blocker badge counts visible auditor-only blockers", () => {
  assert.equal(schematicStructuralBlockerCount(
    { issues: [] },
    { issues: [{ issue_id: "reviewer", severity: "structural_blockers", blocking: true }] },
  ), 1);
});


test("fresh post-layout audit replaces stale generation and reviewer history", () => {
  const generationIssues = schematicGenerationIssues({
    status: "partial",
    can_commit: false,
    blockers: [{
      code: "CANONICAL_PART_OMITTED_UNCONNECTED",
      part_id: "motors_1",
      message: "Motor 1 has no grounded terminal path.",
    }],
    architecture_blockers: [{
      code: "POWER.VOLTAGE_INCOMPATIBLE",
      subject_id: "contactor_driver_coil_enable",
      message: "A stale source edge has incompatible voltage domains.",
    }],
  });
  const routeOperation = {
    operation_id: "reroute_gnd",
    operation: "reroute_net",
    issue_category: "automatically_repairable",
  };
  const currentRouteIssue = {
    issue_id: "SCHEMATIC.ROUTE_DANGLING:GND_COMMON",
    rule_id: "SCHEMATIC.ROUTE_DANGLING",
    subject_id: "GND_COMMON",
    severity: "structural_blockers",
    blocking: true,
    message: "The current ground route is dangling.",
    proposed_operations: [routeOperation],
  };

  const visibleIssues = currentSchematicReviewIssues(generationIssues, {
    status: "review_required",
    remaining_issues: [
      currentRouteIssue,
      { rule_id: "REVIEW.OLD_NET_DOMAIN_SHORT", subject_id: "arch_c20", message: "Historical reviewer claim." },
    ],
    audit: {
      issues: [currentRouteIssue],
      remaining_issues: [currentRouteIssue],
    },
    cycles: [{ blocking_issues: [{ rule_id: "OLD", subject_id: "old", message: "Old cycle." }] }],
  });

  assert.equal(visibleIssues.length, 1);
  assert.equal(visibleIssues[0].rule_id, "SCHEMATIC.ROUTE_DANGLING");
  assert.deepEqual(visibleIssues[0].proposed_operations, [routeOperation]);
  assert.equal(schematicStructuralBlockerCount({ issues: [] }, { issues: visibleIssues }), 1);
});


test("explicit empty post-layout audit clears all generation seeds", () => {
  const seeded = schematicGenerationIssues({
    status: "partial",
    blockers: [{ rule_id: "OLD", subject_id: "old", message: "Old blocker." }],
  });
  assert.equal(seeded.length, 1);
  assert.deepEqual(currentSchematicReviewIssues(seeded, { audit: { issues: [], remaining_issues: [] } }), []);
});


test("schematic auditor preserves genuine electrical implementation decisions", () => {
  const state = schematicAuditorStateFromResponse({}, {
    status: "awaiting_user_approval",
    pending_decision: {
      artifact_scope: "electrical_realization",
      title: "Choose grounded implementation",
      summary: "Two documented variants remain electrically valid.",
      options: [{ id: "variant_a", title: "Variant A" }],
    },
  }, { status: "review_required" });
  assert.equal(state.pendingDecision.artifact_scope, "electrical_realization");
  assert.equal(state.pendingDecision.options[0].id, "variant_a");
});
