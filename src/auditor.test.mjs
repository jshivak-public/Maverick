import assert from "node:assert/strict";
import test from "node:test";

import {
  EMPTY_AUDITOR_STATE,
  architectureForAudit,
  auditorCounts,
  auditorRunSummary,
  auditorStateFromResponse,
  auditorStateFromReviewResult,
  isAuditorApprovalIntent,
  isAuditorDismissIntent,
  nextSchematicSyncState,
  normalizeAuditorState,
  operationForDismissal,
  operationForPhysicalTest,
  toggleAuditorOperationSelection,
} from "./auditor.js";

const operation = {
  operation_id: "operation_1",
  operation: "connect_pins",
  reason: "Connect the unique endpoints",
};

const issue = {
  issue_id: "I2C.MISSING_SDA:imu",
  rule_id: "I2C.MISSING_SDA",
  severity: "structural_blockers",
  category: "automatically_repairable",
  resolution_state: "open",
  proposed_operations: [operation],
};

test("empty auditor state normalizes to stable serializable arrays", () => {
  const state = normalizeAuditorState();
  assert.deepEqual(state.issues, []);
  assert.deepEqual(state.runs, []);
  assert.equal(state.status, "idle");
});

test("auditor chat recognizes plain-language approval and dismissal commands", () => {
  assert.equal(isAuditorApprovalIntent("you have my approval to make this fix"), true);
  assert.equal(isAuditorApprovalIntent("make the fix"), true);
  assert.equal(isAuditorApprovalIntent("go ahead and apply it"), true);
  assert.equal(isAuditorApprovalIntent("do not apply it yet"), false);
  assert.equal(isAuditorDismissIntent("not now"), true);
  assert.equal(isAuditorDismissIntent("reject this proposal"), true);
});

test("normalization removes selected operations no longer present", () => {
  const state = normalizeAuditorState({ operations: [operation], selectedOperationIds: ["operation_1", "stale"] });
  assert.deepEqual(state.selectedOperationIds, ["operation_1"]);
});

test("audit response stores normalized issues and safe selections", () => {
  const next = auditorStateFromResponse(EMPTY_AUDITOR_STATE, {
    auditor_run_id: "audit_1",
    issues: [issue],
    operations: [operation],
    selected_safe_operation_ids: ["operation_1"],
  });
  assert.equal(next.currentRunId, "audit_1");
  assert.equal(next.issues.length, 1);
  assert.deepEqual(next.selectedOperationIds, ["operation_1"]);
});

test("resolution response records a persistent run summary", () => {
  const next = auditorStateFromResponse(EMPTY_AUDITOR_STATE, {
    auditor_run_id: "audit_2",
    status: "completed_with_remaining_items",
    issue_counts_before: { structural_blockers: 2, verification_items: 3 },
    issue_counts_after: { structural_blockers: 0, verification_items: 2 },
    automatically_resolved: 2,
    evidence_resolved: 0,
    remaining_issues: [],
  });
  assert.equal(next.runs.length, 1);
  assert.equal(next.lastRun.issue_counts_after.structural_blockers, 0);
});

test("an explicit empty issue list clears blockers fixed by a refreshed audit", () => {
  const prior = normalizeAuditorState({ issues: [issue], operations: [operation] });
  const next = auditorStateFromResponse(prior, {
    auditor_run_id: "audit_cleared",
    issues: [],
    validation_counts: { structural_blockers: 0, verification_items: 0 },
  });
  assert.deepEqual(next.issues, []);
  assert.deepEqual(next.operations, []);
});

test("an explicit empty remaining issue list does not resurrect stale blockers", () => {
  const prior = normalizeAuditorState({ issues: [issue], operations: [operation] });
  const next = auditorStateFromResponse(prior, {
    auditor_run_id: "audit_resolution_cleared",
    remaining_issues: [],
    issue_counts_before: { structural_blockers: 1 },
    issue_counts_after: { structural_blockers: 0 },
  });
  assert.deepEqual(next.issues, []);
});

test("architectureForAudit preserves an existing typed model", () => {
  const model = { title: "Typed", components: [{ id: "mcu" }], connections: [] };
  const result = architectureForAudit({ architectureModel: model, revision: 7 });
  assert.equal(result.components[0].id, "mcu");
  assert.equal(result.architecture_revision, 7);
});

test("architectureForAudit reconstructs a legacy canvas workspace", () => {
  const result = architectureForAudit({
    nodes: [{ id: "canvas_mcu", raw_id: "mcu", label: "MCU", typed_interfaces: [{ id: "mcu-sda" }] }],
    edges: [{ id: "edge", from: "canvas_mcu", to: "canvas_sensor", label: "SDA" }],
    title: "Legacy",
    revision: 3,
  });
  assert.equal(result.components[0].id, "mcu");
  assert.equal(result.connections[0].from, "mcu");
  assert.equal(result.architecture_revision, 3);
});

test("auditorCounts uses issue categories and validation fallback", () => {
  const counts = auditorCounts({ issues: [issue] }, { counts: { structural_blockers: 4, verification_items: 2 } });
  assert.equal(counts.structural_blockers, 4);
  assert.equal(counts.automatically_repairable, 1);
});

test("auditorRunSummary produces before-and-after numbers", () => {
  const summary = auditorRunSummary({
    auditor_run_id: "audit_3",
    issue_counts_before: { structural_blockers: 3, verification_items: 6 },
    issue_counts_after: { structural_blockers: 0, verification_items: 3 },
    automatically_resolved: 2,
  });
  assert.equal(summary.blockersBefore, 3);
  assert.equal(summary.blockersAfter, 0);
  assert.equal(summary.automaticallyResolved, 2);
});

test("operation selection can include and exclude safe repairs", () => {
  assert.deepEqual(toggleAuditorOperationSelection([], "op", true), ["op"]);
  assert.deepEqual(toggleAuditorOperationSelection(["op"], "op", false), []);
});

test("physical test operation uses the restricted public contract", () => {
  const result = operationForPhysicalTest({
    issue_id: "THERMAL.TEST:motor",
    rule_id: "THERMAL.TEST",
    message: "Measure motor temperature",
    physical_test: { acceptance_evidence: ["temperature"] },
  }, 8);
  assert.equal(result.operation, "mark_requires_build_test");
  assert.equal(result.expected_design_revision, 8);
  assert.equal(result.test.status, "pending");
});

test("false-positive dismissal is scoped to the current revision", () => {
  const result = operationForDismissal({ issue_id: "RULE:x", rule_id: "RULE" }, 9, "The component is external and not wired.");
  assert.equal(result.operation, "dismiss_issue");
  assert.equal(result.expected_result.issue_dismissed_for_revision, 9);
  assert.equal(result.approval_required, true);
});

test("schematic sync is out of date when source revision differs", () => {
  assert.deepEqual(nextSchematicSyncState({ hasSchematic: true, architectureRevision: 5, schematicSourceRevision: 4 }), {
    schematicSourceRevision: 4,
    schematicSyncStatus: "out_of_date",
  });
});

test("schematic sync is synced when revisions match", () => {
  assert.equal(nextSchematicSyncState({ hasSchematic: true, architectureRevision: 5, schematicSourceRevision: 5 }).schematicSyncStatus, "synced");
});

test("schematic sync remains not generated without a derived schematic", () => {
  assert.equal(nextSchematicSyncState({ hasSchematic: false, architectureRevision: 5, schematicSourceRevision: 0 }).schematicSyncStatus, "not_generated");
});

test("operation results survive a refreshed audit response", () => {
  const prior = normalizeAuditorState({ operationResults: [{ operation: { operation_id: "op" }, committed: true }] });
  const next = auditorStateFromResponse(prior, { auditor_run_id: "audit_4", issues: [issue], operations: [operation] });
  assert.equal(next.operationResults.length, 1);
  assert.equal(next.operationResults[0].committed, true);
});

test("auditor redesign decisions persist as structured pending state", () => {
  const decision = {
    issue_id: "DRIVER.MISSING_OUTPUT:controller",
    title: "Redesign controller output",
    options: [{ id: "option_1", label: "Add explicit driver stage" }],
  };
  const state = normalizeAuditorState({ pendingDecision: decision });
  assert.equal(state.pendingDecision.issue_id, decision.issue_id);
  assert.equal(state.pendingDecision.options[0].id, "option_1");
});

test("independent review result becomes an approval-gated auditor decision", () => {
  const state = auditorStateFromReviewResult({}, {
    review_run_id: "review_arch_1",
    status: "awaiting_user_approval",
    design_revision: 4,
    reviewer_summary: "Replace the undersized driver.",
    remaining_issues: [{ issue_id: "driver", rule_id: "DRIVER.CURRENT", category: "requires_user_decision" }],
    pending_decision: {
      issue_id: "driver",
      title: "Driver replacement required",
      options: [{ id: "replace", operation: { operation_id: "op", operation: "architecture_patch" } }],
    },
    audit: { validation_counts: { structural_blockers: 1 }, issues: [] },
  });
  assert.equal(state.status, "decision");
  assert.equal(state.currentRunId, "review_arch_1");
  assert.equal(state.pendingDecision.title, "Driver replacement required");
  assert.match(state.chatMessages.at(-1).content, /Replace the undersized driver/);
});

test("architectureForAudit ignores divergent legacy components when a canonical revision exists", () => {
  const result = architectureForAudit({
    architectureModel: {
      architecture_revision: 14,
      components: [{ id: "legacy", label: "Stale legacy node" }],
      connections: [],
      system_model: {
        project_id: "proj_demo",
        revision: 14,
        system_revision_id: "proj_demo:system_revision:14:abc",
        components: [{ id: "canonical", label: "Canonical node" }],
        interfaces: [{ id: "power", from_component_id: "canonical", to_component_id: "battery", interface_type: "power" }],
        requirements: [{ id: "req_1" }],
        verification_items: [],
        artifact_manifests: {},
      },
    },
    revision: 99,
  });

  assert.deepEqual(result.components.map((item) => item.id), ["canonical"]);
  assert.equal(result.connections[0].from, "canonical");
  assert.equal(result.architecture_revision, 14);
  assert.equal(result.system_revision_id, "proj_demo:system_revision:14:abc");
  assert.equal(result.authority_status, "canonical_system_revision");
});
