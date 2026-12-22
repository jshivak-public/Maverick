import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const appPath = new URL("../App.jsx", import.meta.url);
const orchestratorPath = new URL("../../backend/review_orchestrator.py", import.meta.url);
const reviewContractPath = new URL("../../backend/schematic_review.py", import.meta.url);

test("frontend keeps the generated plan as a working candidate until final review approves it", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /const reviewApproved = independentReview\.status === "approved" && !visibleReviewIssues\.length/);
  assert.match(app, /reviewApproved\s*\? stampCanonicalSchematic\(mergedReviewedState, reviewedGeneration\)\s*:\s*stampWorkingSchematicCandidate/);
  assert.match(app, /canonicalState: sameGeneration && sameRevision && reviewApproved/);
  assert.match(app, /Final review did not release this candidate; the previous canonical schematic is preserved\./);
});

test("frontend sends compact electrical authority for circuit review rather than full architecture", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /architecture:\s*stripFileReferences\(\{\s*architecture_revision:/s);
  assert.match(app, /electrical_design: architecture\?\.electrical_design \|\| architecture\?\.system_model\?\.electrical_design \|\| \{\}/);
  assert.match(app, /review_focus: "deterministic_render_then_compact_electrical_review"/);
  assert.match(app, /Deterministic render review \+ compact independent circuit review/);
});

test("failed final review keeps the working candidate visible and preserves prior canonical state", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /Final review failed before release:/);
  assert.match(app, /const failedCandidate = stampWorkingSchematicCandidate/);
  assert.match(app, /canonicalState: workspace\.connections\?\.canonicalState \|\| \(canonicalSchematicStateRef\.current/);
  assert.match(app, /canCommit: false/);
});

test("backend runs deterministic render review before the independent circuit reviewer", async () => {
  const source = await readFile(orchestratorPath, "utf8");
  const start = source.indexOf("def orchestrate_schematic_review");
  assert.ok(start >= 0);
  const body = source.slice(start);
  const renderAudit = body.indexOf("schematic_auditor._audit");
  const compactReview = body.indexOf("_fresh_review_call(");
  assert.ok(renderAudit >= 0, "missing deterministic render audit");
  assert.ok(compactReview > renderAudit, "independent review ran before deterministic render audit");
  assert.match(body, /final_review_release_allowed/);
});

test("independent schematic review payload has semantic-only allowlisted sections", async () => {
  const source = await readFile(reviewContractPath, "utf8");
  for (const key of [
    "selected_parts",
    "physical_pin_facts",
    "semantic_nets",
    "net_classes",
    "voltage_domains",
    "support_components",
    "calculation_results",
    "deterministic_findings",
    "evidence_summaries",
    "permitted_repair_operations",
  ]) {
    assert.ok(source.includes(`"${key}"`), `missing compact payload section ${key}`);
  }
  assert.match(source, /RECOVERY_TIERS = \(/);
  assert.match(source, /"architecture_redesign"/);
  assert.match(source, /"user_decision"/);
});
