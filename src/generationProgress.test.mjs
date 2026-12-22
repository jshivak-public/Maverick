import test from "node:test";
import assert from "node:assert/strict";
import {
  displayedGenerationElapsed,
  elapsedSecondsSince,
  mergeGenerationProgress,
} from "./generationProgress.js";

test("stamps zero or missing backend elapsed values at receipt time", () => {
  const startedAt = 1_000;
  const progress = mergeGenerationProgress([], {
    id: "inspect",
    message: "Inspecting",
    status: "active",
    elapsed: 0,
  }, startedAt, 6_900);
  assert.equal(progress[0].elapsed, 5);
  assert.equal(elapsedSecondsSince(startedAt, 6_900), 5);
});

test("advancing stages closes and timestamps the prior active stage", () => {
  const startedAt = 1_000;
  const first = mergeGenerationProgress([], { id: "inspect", status: "active", elapsed: 0 }, startedAt, 2_000);
  const second = mergeGenerationProgress(first, { id: "layout", status: "active", elapsed: 0 }, startedAt, 8_500);
  assert.deepEqual(second.map((item) => [item.id, item.status, item.elapsed]), [
    ["inspect", "done", 7],
    ["layout", "active", 7],
  ]);
});

test("latest active stage visibly tracks the live overall timer", () => {
  assert.equal(displayedGenerationElapsed({ status: "active", elapsed: 2 }, 1, 2, 11), 11);
  assert.equal(displayedGenerationElapsed({ status: "done", elapsed: 2 }, 0, 2, 11), 2);
});
