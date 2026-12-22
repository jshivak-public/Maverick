import assert from "node:assert/strict";
import test from "node:test";

import {
  affectedSystemPatchNodeIds,
  compactSystemPatchRequest,
  formatSystemPatchValue,
  groupSystemPatchChanges,
  mergePatchedCanvasNodes,
  normalizeSystemPatchPreview,
  systemPatchApplyBlockReason,
  systemPatchCanApply,
  systemPatchPreviewSummary,
} from "./systemPatch.js";

function previewPayload() {
  return {
    ok: true,
    handled: true,
    impact_analysis: {
      id: "impact-payload",
      base_revision: 12,
      request: { summary: "Increase payload to 40 lb" },
      changes: [
        { id: "req", domain: "requirements", target_ids: ["req_payload"], impact_type: "required_change", before: 20, after: 40 },
        { id: "motor", domain: "mechanical", target_ids: ["mech_motor"], impact_type: "recommended_change" },
        { id: "driver", domain: "electrical", target_ids: ["electrical_motor_driver"], impact_type: "rating_recheck", verification_required: true },
        { id: "software", domain: "software", target_ids: ["sw_motor_control"], impact_type: "configuration_change" },
      ],
      affected_artifacts: [
        { artifact: "architecture", status: "will_synchronize" },
        { artifact: "bom", status: "will_synchronize" },
        { artifact: "schematic", status: "will_synchronize" },
        { artifact: "virtual_prototype", status: "will_synchronize" },
        { artifact: "software_workspace", status: "will_synchronize" },
        { artifact: "verification", status: "will_synchronize" },
      ],
      unaffected_artifacts: [{ artifact: "project_metadata", status: "current" }],
      unresolved_questions: ["Select exact motors."],
      warnings: [],
      affected_domains: ["requirements", "mechanical", "electrical", "software"],
      risk_level: "high",
    },
    system_patch: {
      id: "patch-payload",
      base_revision: 12,
      operations: [{ op: "update_requirement" }, { op: "mark_artifact_stale" }],
      affected_artifacts: [{ artifact: "schematic", status: "will_synchronize" }],
    },
    synchronization_plan: {
      revision_label: "Revision 13 — Architecture, BoM, schematic, prototype, and firmware synchronized",
      proposed_values: {
        payload_lb: 40,
        maximum_motor_current_a_per_channel: 21,
        motor: { exact_part: "Greartisan 24V 350W 60RPM DC Worm Gear Motor" },
        motor_driver: { exact_part: "Cytron MDDS30 7-35V 30A Dual Channel SmartDrive" },
        battery: { exact_part: "ECO-WORTHY 24V 25Ah LiFePO4 Battery", capacity_ah: 25 },
        protection: { fuse_rating_a: 60, main_wire_awg: 8 },
        projected_total_usd: 938,
      },
      artifacts: [
        { artifact: "architecture", status: "synchronized", summary: "Requirements and selected parts update together." },
        { artifact: "bom", status: "synchronized", summary: "Exact parts and pricing update." },
        { artifact: "schematic", status: "synchronized", summary: "Focused patch preserves manual routing." },
        { artifact: "virtual_prototype", status: "synchronized", summary: "Geometry and mass properties update." },
        { artifact: "software_workspace", status: "synchronized", summary: "Architecture-linked constants update." },
        { artifact: "verification", status: "synchronized", summary: "Checks rerun on the complete revision." },
      ],
    },
  };
}

test("impact previews normalize into an approval state without mutating data", () => {
  const preview = normalizeSystemPatchPreview(previewPayload());
  assert.equal(preview.status, "awaiting_approval");
  assert.equal(preview.action, "impact_preview");
  assert.equal(preview.impact_analysis.changes.length, 4);
  assert.equal(preview.system_patch.operations.length, 2);
  assert.equal(preview.impact_analysis.unaffected_artifacts[0].artifact, "project_metadata");
});

test("synchronization plans preserve concrete cross-artifact values", () => {
  const preview = normalizeSystemPatchPreview(previewPayload());
  assert.equal(
    preview.synchronization_plan.revision_label,
    "Revision 13 — Architecture, BoM, schematic, prototype, and firmware synchronized",
  );
  assert.equal(preview.synchronization_plan.proposed_values.payload_lb, 40);
  assert.equal(preview.synchronization_plan.proposed_values.battery.capacity_ah, 25);
  assert.equal(preview.synchronization_plan.proposed_values.protection.fuse_rating_a, 60);
  assert.equal(preview.synchronization_plan.artifacts.length, 6);
});

test("changes group into stable multidisciplinary sections", () => {
  const groups = groupSystemPatchChanges(normalizeSystemPatchPreview(previewPayload()));
  assert.equal(groups.requirements[0].id, "req");
  assert.equal(groups.mechanical[0].id, "motor");
  assert.equal(groups.electrical[0].id, "driver");
  assert.equal(groups.software[0].id, "software");
});

test("summary exposes revision, domains, artifacts, verification, and risk", () => {
  const summary = systemPatchPreviewSummary(normalizeSystemPatchPreview(previewPayload()));
  assert.equal(summary.baseRevision, 12);
  assert.equal(summary.domainCount, 4);
  assert.equal(summary.artifactCount, 6);
  assert.equal(summary.verificationCount, 1);
  assert.equal(summary.unresolvedCount, 1);
  assert.equal(summary.riskLevel, "high");
});

test("long change specifications get a concise review title while preserving the full request", () => {
  const payload = previewPayload();
  payload.impact_analysis.request.summary = "Replace the current 4S 1800 mAh LiPo with a 4S 2200 mAh LiPo to increase mixed-flight endurance beyond seven minutes. Update mounting dimensions, mass, power, cost, and verification evidence.";
  const summary = systemPatchPreviewSummary(normalizeSystemPatchPreview(payload));
  assert.equal(summary.title, "Replace the current 4S 1800 mAh LiPo with a 4S 2200 mAh LiPo");
  assert.match(summary.requestText, /Update mounting dimensions/);
  assert.equal(compactSystemPatchRequest("Increase payload to 40 lb"), "Increase payload to 40 lb");
});

test("approval is disabled after a revision conflict", () => {
  const preview = normalizeSystemPatchPreview(previewPayload());
  assert.equal(systemPatchCanApply(preview, 12), true);
  assert.equal(systemPatchCanApply(preview, 13), false);
  assert.match(systemPatchApplyBlockReason(preview, 13), /revision 12/);
});

test("invalid previews explain why approval is disabled", () => {
  const payload = previewPayload();
  payload.ok = false;
  payload.patch_validation = {
    valid: false,
    errors: [{ code: "duplicate_operation", message: "Duplicate system update was generated." }],
  };
  const preview = normalizeSystemPatchPreview(payload);
  assert.equal(systemPatchCanApply(preview, 12), false);
  assert.equal(systemPatchApplyBlockReason(preview, 12), "Duplicate system update was generated.");
});

test("patched canvas nodes retain placement and user metadata", () => {
  const current = [{ id: "driver", x: 420, y: 240, manual_metadata: { locked: true }, userNotes: "Keep this position" }];
  const generated = [{ id: "driver", x: 10, y: 20, label: "Higher-current driver" }, { id: "battery", x: 30, y: 40 }];
  const merged = mergePatchedCanvasNodes(current, generated);
  assert.deepEqual(merged[0], {
    id: "driver",
    x: 420,
    y: 240,
    label: "Higher-current driver",
    manual_metadata: { locked: true },
    userNotes: "Keep this position",
  });
  assert.equal(merged[1].x, 30);
});

test("affected node IDs are unique and include all domains", () => {
  const ids = affectedSystemPatchNodeIds(normalizeSystemPatchPreview(previewPayload()));
  assert.deepEqual(ids, ["req_payload", "mech_motor", "electrical_motor_driver", "sw_motor_control"]);
});

test("values render as readable structured diffs", () => {
  assert.equal(formatSystemPatchValue({ value: 40, unit: "lb" }), "40 lb");
  assert.equal(formatSystemPatchValue({ current_limit_a: 18, status: "requires_review" }), "Current Limit A: 18 · Status: requires_review");
  assert.equal(formatSystemPatchValue(null), "Not yet selected");
});

test("undo previews normalize independently of an impact analysis", () => {
  const preview = normalizeSystemPatchPreview({
    handled: true,
    action: "undo",
    undo_available: true,
    history_record: { patch_id: "patch-1", new_revision: 13, user_request: "Increase payload" },
  });
  assert.equal(preview.action, "undo");
  assert.equal(preview.status, "awaiting_approval");
  assert.equal(systemPatchCanApply(preview, 14), true);
});

test("legacy persisted previews without a status remain actionable", () => {
  const preview = normalizeSystemPatchPreview(previewPayload());
  delete preview.status;
  assert.equal(systemPatchCanApply(preview, 12), true);
  assert.equal(systemPatchApplyBlockReason(preview, 12), "");
});
