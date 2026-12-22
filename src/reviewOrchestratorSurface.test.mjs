import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";

const assistant = fs.readFileSync(new URL("./ArchitectureAssistant.jsx", import.meta.url), "utf8");
const app = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
const main = fs.readFileSync(new URL("../backend/main.py", import.meta.url), "utf8");

test("architecture generation keeps streamed candidates diagnostic and bounds independent review latency", () => {
  assert.match(assistant, /api\/review\/orchestrate/);
  const previewIndex = assistant.indexOf("if (previewOnly)");
  const finalApplyIndex = assistant.indexOf("onApplyArchitecture?.(candidateArchitecture, null)");
  const reviewIndex = assistant.indexOf("await apiFetch(REVIEW_ORCHESTRATE_URL");
  const reviewedApplyIndex = assistant.indexOf("onApplyArchitecture?.(reviewedArchitecture, independentReview)");
  assert.ok(previewIndex >= 0);
  assert.ok(finalApplyIndex > previewIndex);
  assert.ok(reviewIndex > finalApplyIndex);
  assert.ok(reviewedApplyIndex > reviewIndex);
  assert.match(assistant, /Streaming candidates are diagnostic previews, not project revisions/);
  assert.match(assistant, /\{ previewOnly: true \}/);
  assert.match(assistant, /finalGenerationFailed/);
  assert.match(assistant, /setBlockedArchitectureCandidate\(null\)/);
  assert.match(assistant, /Working architecture — automatic repair in progress/);
  assert.match(assistant, /diagnostic preview only; the active project graph remains unchanged/);
  assert.match(assistant, /Retry automatic repair/);
  assert.match(assistant, /AUTOMATED_REPAIR_EXHAUSTED/);
  assert.match(assistant, /const controlsBusy = Boolean\(auditBusy \|\| generationBusy\)/);
  assert.match(assistant, /generationBusy=\{loading\}/);
  assert.doesNotMatch(assistant, /BlockedArchitectureCandidateCard/);
  assert.equal((assistant.match(/<ArchitectureReviewAgentCard/g) || []).length, 1);
  assert.match(assistant, /authoritativeRequirements\(nextMessages\)/);
  assert.match(assistant, /max_cycles: 1/);
  assert.match(assistant, /90000/);
});

test("approved reviewer redesigns launch a new fresh review and stale downstream artifacts", () => {
  assert.match(app, /continuesIndependentReview/);
  assert.match(app, /Approved redesign committed; launching a new zero-memory reviewer/);
  assert.match(app, /parent_review_run_id/);
  assert.match(app, /The approved architecture redesign changed the system source of truth/);
  assert.match(app, /setVirtualPrototypeState/);
});

test("schematic generation enters the same independent review loop", () => {
  assert.match(app, /artifact_type: "schematic"/);
  assert.match(app, /independentReview\.schematic_state/);
  assert.match(app, /pending_decision\?\.artifact_scope === "architecture"/);
});

test("backend registers the review orchestrator routes", () => {
  assert.match(main, /from review_orchestrator import review_orchestrator_bp/);
  assert.match(main, /review_orchestrator_bp,[\s\S]*app\.register_blueprint\(blueprint, url_prefix="\/api"\)/);
});
