import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { aiSchematicPlanToState } from "./architectureToSchematic.js";

const fixture = JSON.parse(await readFile(
  new URL("./fixtures/rover_semantic_commit_regression.json", import.meta.url),
  "utf8",
));

test("exact rover semantic plan commits every canonical part and compiler-added return endpoint", () => {
  const state = aiSchematicPlanToState(fixture.plan, fixture.architecture, {
    title: fixture.plan.title,
  });
  const physical = state.schematicParts.filter((part) => !part.visualOnly);
  const renderedIds = new Set(physical.map((part) => part.architectureInstanceId));

  assert.equal(fixture.plan.parts.length, 15);
  assert.equal(fixture.plan.nets.length, 23);
  assert.ok(renderedIds.has("vision_computer"));
  assert.ok(renderedIds.has("supervisor"));
  assert.equal(state.renderedSemanticIssues.length, 0);
  assert.ok(state.traces.filter((trace) => !trace.visualOnly).length >= 35);
});
