import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const navigation = fs.readFileSync(new URL("./UnifiedProjectNavigation.jsx", import.meta.url), "utf8");
const workspace = fs.readFileSync(new URL("./UnifiedProjectWorkspace.jsx", import.meta.url), "utf8");
const app = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
const assistant = fs.readFileSync(new URL("./ArchitectureAssistant.jsx", import.meta.url), "utf8");
const software = fs.readFileSync(new URL("./SoftwareWorkspace.jsx", import.meta.url), "utf8");
const styles = fs.readFileSync(new URL("./styles.css", import.meta.url), "utf8");

test("engineering UX removes the false numbered waterfall", () => {
  assert.match(workspace, /Architecture is the shared source/);
  assert.match(workspace, /develop in parallel/);
  assert.doesNotMatch(workspace, /unified-flow-number/);
  assert.doesNotMatch(app, /<UnifiedArtifactTabs/);
});

test("Physical Design remains available without competing with the canonical System Map sidebar route", () => {
  assert.match(navigation, /id: "system_map"/);
  assert.match(workspace, /Physical Design/);
  assert.match(app, /viewMode === "virtual_prototype"/);
});

test("requirements use a scalable list and detail inspector", () => {
  assert.match(workspace, /RequirementWorkbench/);
  assert.match(workspace, /Search requirements/);
  assert.match(workspace, /Propose requirement/);
  assert.match(workspace, /Propose change/);
  assert.match(styles, /\.unified-requirements-workbench/);
  assert.match(styles, /\.unified-requirement-inspector/);
});

test("editor shell keeps only Home and AI Assistant as persistent chrome", () => {
  assert.doesNotMatch(app, /<UnifiedArtifactTabs/);
  assert.match(assistant, /AI Assistant/);
  assert.match(app, /onBrandClick=\{\(\) => openUnifiedDestination\("overview"\)\}/);
  assert.match(software, /Back to Overview/);
  assert.match(styles, /Simplified engineering-editor chrome/);
});

test("project phase is not inferred from generated artifact count", () => {
  assert.match(workspace, /Phase not set/);
  assert.doesNotMatch(navigation, /generated >=/);
  assert.doesNotMatch(workspace, /generated >=/);
});
