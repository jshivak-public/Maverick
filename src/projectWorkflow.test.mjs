import assert from "node:assert/strict";
import test from "node:test";
import {
  collectBuildSteps,
  collectProjectAssumptions,
  collectProjectComponents,
  collectProjectInterfaces,
  collectProjectRisks,
  collectRevisionHistory,
  collectValidationIssues,
  projectWorkflowIssueCount,
  summarizeChangeSynchronization,
} from "./projectWorkflow.js";

test("project workflow normalizes cross-domain project records", () => {
  const architecture = {
    assumptions: [{ id: "a1", statement: "Indoor use only", confidence: 0.7 }],
    risks: [{ id: "r1", failure: "Regulator overheats", severity: "high" }],
    interfaces: [{ id: "i1", name: "IMU SPI", protocol: "SPI", voltage_domain: "3.3 V" }],
    components: [{ id: "c1", name: "ESP32-S3", mpn: "ESP32-S3-WROOM-1" }],
    workflow: [{ id: "w1", title: "Bring up controller" }],
    revisions: [{ revision: 4, summary: "Controller update" }],
  };
  assert.equal(collectProjectAssumptions(architecture)[0].text, "Indoor use only");
  assert.equal(collectProjectRisks(architecture)[0].text, "Regulator overheats");
  assert.equal(collectProjectInterfaces(architecture)[0].type, "SPI");
  assert.equal(collectProjectComponents(architecture)[0].mpn, "ESP32-S3-WROOM-1");
  assert.equal(collectBuildSteps(architecture)[0].title, "Bring up controller");
  assert.equal(collectRevisionHistory(architecture)[0].revision, 4);
});

test("project workflow merges live validation findings and counts blocking issues", () => {
  const projectContext = {
    validationSummary: {
      issues: [
        { code: "POWER.1", message: "Regulator capacity is insufficient", severity: "blocker" },
        { code: "DOC.1", message: "Add evidence", severity: "warning" },
      ],
    },
  };
  assert.equal(collectValidationIssues(projectContext).length, 2);
  assert.equal(projectWorkflowIssueCount(projectContext), 1);
});


test("approved changes become complete when every affected artifact is current", () => {
  const summary = {
    revision: 2,
    artifacts: [
      { id: "architecture", status: "current" },
      { id: "virtual_prototype", status: "current" },
      { id: "schematic", status: "current" },
      { id: "software_workspace", status: "current" },
    ],
    attentionArtifacts: [],
  };
  const latestChange = {
    design_revision_after: 2,
    affected_artifacts: [{ artifact: "virtual_prototype" }],
  };
  const result = summarizeChangeSynchronization(summary, latestChange);
  assert.equal(result.complete, true);
  assert.equal(result.state, "resolved");
  assert.equal(result.pendingArtifacts.length, 0);
});

test("approved changes remain synchronizing while an affected artifact is stale", () => {
  const summary = {
    revision: 3,
    artifacts: [
      { id: "architecture", status: "current" },
      { id: "virtual_prototype", status: "requires_review" },
      { id: "schematic", status: "current" },
      { id: "software_workspace", status: "current" },
    ],
    attentionArtifacts: [{ id: "virtual_prototype", status: "requires_review" }],
  };
  const latestChange = {
    design_revision_after: 3,
    affected_artifacts: [{ artifact: "virtual_prototype" }],
  };
  const result = summarizeChangeSynchronization(summary, latestChange);
  assert.equal(result.complete, false);
  assert.equal(result.state, "pending");
  assert.equal(result.pendingArtifacts[0].id, "virtual_prototype");
});


test("explicit propagation graph keeps each affected discipline separate", () => {
  const graph = {
    revision: 14,
    nodes: [
      { id: "change:battery", node_type: "change", label: "Battery requirement changed", affected: true, terminal: true, resolution: "applied" },
      { id: "artifact:system_map", node_type: "artifact", artifact_type: "system_map", label: "Architecture", status: "current", resolution: "applied", affected: true, terminal: true },
      { id: "artifact:power_budget", node_type: "metric", artifact_type: "power_budget", label: "Power budget", status: "recalculated", resolution: "recalculated", affected: true, terminal: true },
      { id: "artifact:bom", node_type: "artifact", artifact_type: "bom", label: "BOM", status: "substitution_required", resolution: "pending_regeneration", affected: true, terminal: false },
      { id: "artifact:schematic", node_type: "artifact", artifact_type: "schematic", label: "Schematic", status: "unchanged_requires_acceptance", resolution: "pending_acceptance", affected: true, terminal: false },
      { id: "artifact:firmware_workspace", node_type: "artifact", artifact_type: "firmware_workspace", label: "Firmware", status: "unaffected", resolution: "not_applicable", affected: false, terminal: true },
      { id: "artifact:virtual_prototype", node_type: "artifact", artifact_type: "virtual_prototype", label: "Mechanical model", status: "requires_regeneration", resolution: "pending_regeneration", affected: true, terminal: false },
      { id: "artifact:mass_estimate", node_type: "metric", artifact_type: "mass_estimate", label: "Mass estimate", status: "recalculated", resolution: "recalculated", affected: true, terminal: true },
      { id: "artifact:flight_time_test", node_type: "metric", artifact_type: "flight_time_test", label: "Flight-time test", status: "invalidated", resolution: "pending_regeneration", affected: true, terminal: false },
    ],
    summary: { state: "pending", complete: false, all_current: false, affected_count: 7, resolved_count: 3, pending_count: 4, unresolved_count: 0 },
  };
  const result = summarizeChangeSynchronization({ revision: 14, artifacts: [], changePropagationGraph: graph }, { design_revision_after: 14 });
  assert.equal(result.state, "pending");
  assert.equal(result.totalCount, 7);
  assert.equal(result.pendingArtifacts.length, 4);
  assert.equal(result.affectedArtifacts.find((item) => item.artifactType === "bom").status, "substitution_required");
  assert.equal(result.affectedArtifacts.find((item) => item.artifactType === "schematic").resolution, "pending_acceptance");
  assert.equal(result.affectedArtifacts.some((item) => item.artifactType === "firmware_workspace"), false);
  assert.equal(result.displayArtifacts.find((item) => item.artifactType === "firmware_workspace").status, "unaffected");
  assert.equal(result.unaffectedArtifacts.length, 1);
});

test("unresolved nodes close accounting without claiming all artifacts are current", () => {
  const graph = {
    revision: 15,
    nodes: [
      { id: "change:x", node_type: "change", affected: true, terminal: true, resolution: "applied" },
      { id: "artifact:virtual_prototype", node_type: "artifact", artifact_type: "virtual_prototype", label: "Mechanical model", status: "unresolved", resolution: "unresolved", affected: true, terminal: true },
    ],
    summary: { state: "resolved_with_unresolved", complete: true, all_current: false, affected_count: 1, resolved_count: 1, pending_count: 0, unresolved_count: 1 },
  };
  const result = summarizeChangeSynchronization({ revision: 15, artifacts: [], changePropagationGraph: graph }, { design_revision_after: 15 });
  assert.equal(result.complete, true);
  assert.equal(result.allCurrent, false);
  assert.equal(result.state, "resolved_with_unresolved");
  assert.equal(result.unresolvedCount, 1);
});
