import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const appSource = await readFile(new URL("../App.jsx", import.meta.url), "utf8");
const reviewerSource = await readFile(new URL("../../backend/review_orchestrator.py", import.meta.url), "utf8");

test("generated schematics queue final zero-memory review after hydration and withhold canonical release", () => {
  const hydrateIndex = appSource.indexOf("const hydrationReceipt = await hydrationPromise");
  const queueIndex = appSource.indexOf("void runAutomaticIndependentReview()");
  const returnIndex = appSource.indexOf("reviewQueued: true");
  assert.ok(hydrateIndex >= 0);
  assert.ok(queueIndex > hydrateIndex);
  assert.ok(returnIndex > queueIndex);
  assert.match(appSource, /VITE_SCHEMATIC_AUTO_INDEPENDENT_REVIEW \?\? "true"/);
  assert.match(appSource, /review_focus: "deterministic_render_then_compact_electrical_review"/);
  assert.match(appSource, /const reviewApproved = independentReview\.status === "approved" && !visibleReviewIssues\.length/);
  assert.match(appSource, /release_status: reviewApproved \? "released" : "working_candidate"/);
  assert.match(appSource, /max_cycles: 3/);
});

test("zero-memory circuit reviewer runs after deterministic render review and cannot override electrical authority", () => {
  assert.match(reviewerSource, /Phase 1: deterministic render review/);
  assert.match(reviewerSource, /Phase 2: deterministic electrical gates are immutable/);
  assert.match(reviewerSource, /Review only the compact canonical Electrical Realization payload supplied in the request/);
  assert.match(reviewerSource, /deterministic findings\/calculations\/gates are non-overridable/);
  assert.match(reviewerSource, /You may NOT suppress a deterministic blocker/);
  assert.match(reviewerSource, /A schematic implementation defect is not an architecture redesign/);
});
