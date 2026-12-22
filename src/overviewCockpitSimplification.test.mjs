import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const source = fs.readFileSync(new URL("./UnifiedProjectWorkspace.jsx", import.meta.url), "utf8");
const navigation = fs.readFileSync(new URL("./UnifiedProjectNavigation.jsx", import.meta.url), "utf8");
const start = source.indexOf("function Overview(");
const end = source.indexOf("function requirementField", start);
const overview = source.slice(start, end);

test("Overview answers the five project-control questions", () => {
  assert.match(overview, /summary\.title/);
  assert.match(overview, /summary\.description/);
  assert.match(overview, /Current engineering focus/);
  assert.match(overview, /What to do next/);
  assert.match(overview, /Needs attention/);
  assert.match(overview, /Project workflow status/);
  assert.match(overview, /Artifact health/);
  assert.match(overview, /Recent changes/);
  assert.match(overview, /Continue work/);
  assert.match(overview, /New project/);
  assert.match(overview, /Open project history/);
  assert.doesNotMatch(overview, /Connected engineering disciplines/);
  assert.doesNotMatch(overview, /Trusted system baseline/);
  assert.doesNotMatch(overview, /EngineeringArtifactFlow/);
  assert.doesNotMatch(overview, /unified-metric-grid/);
});

test("sidebar does not duplicate project title and health", () => {
  assert.doesNotMatch(navigation, /className="unified-project-card"/);
  assert.doesNotMatch(navigation, /health-\$\{summary\.health\}/);
});


test("new projects offer upload and chat entry points before a baseline exists", () => {
  assert.match(source, /Upload a project/);
  assert.match(source, /Start a chat/);
  assert.match(source, /projectHasBaseline/);
});
