import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const appPath = new URL("./App.jsx", import.meta.url);
const panelPath = new URL("./CadWorkspacePanel.jsx", import.meta.url);
const assistantPath = new URL("./VirtualPrototypeAssistant.jsx", import.meta.url);
const prototypePath = new URL("./virtualPrototype.js", import.meta.url);
const stylesPath = new URL("./styles.css", import.meta.url);

test("Virtual Prototype exposes CAD parameters, feature history, and export in the shared tool rail", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /id: "parameters", label: "CAD parameters"/);
  assert.match(app, /id: "features", label: "Feature history"/);
  assert.match(app, /id: "cad_export", label: "CAD export"/);
  assert.match(app, /<CadWorkspacePanel/);
  assert.match(app, /onPrototypeChange=\{applyGeneratedVirtualPrototype\}/);
});

test("CAD workspace provides named parameters, deterministic validation, and editable handoff formats", async () => {
  const panel = await readFile(panelPath, "utf8");
  assert.match(panel, /api\/virtual-prototype\/cad\/patch\/apply/);
  assert.match(panel, /api\/virtual-prototype\/cad\/validate/);
  assert.match(panel, /api\/virtual-prototype\/cad\/export/);
  assert.match(panel, /Fusion 360 Python/);
  assert.match(panel, /OpenSCAD/);
  assert.match(panel, /Maverick CAD JSON/);
  assert.match(panel, /regenerates editable native geometry/);
});

test("CAD Agent proposes typed operations and requires approval before application", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(assistant, /CAD Agent/);
  assert.match(assistant, /api\/virtual-prototype\/cad\/patch\/propose/);
  assert.match(assistant, /api\/virtual-prototype\/cad\/patch\/apply/);
  assert.match(assistant, /Approve patch/);
  assert.match(assistant, /Reject/);
  assert.match(assistant, /Undo last CAD patch/);
  assert.match(assistant, /architecture_change_required/);
  assert.match(assistant, /onArchitectureChangeProposal/);
});

test("Virtual Prototype persistence normalizes the attached CAD program", async () => {
  const prototype = await readFile(prototypePath, "utf8");
  assert.match(prototype, /deriveCadModel/);
  assert.match(prototype, /normalizeCadModel/);
  assert.match(prototype, /cad_model/);
});

test("CAD surfaces have dedicated visual treatment", async () => {
  const styles = await readFile(stylesPath, "utf8");
  assert.match(styles, /\.cad-workspace-panel/);
  assert.match(styles, /\.cad-parameter-row/);
  assert.match(styles, /\.cad-feature-tree/);
  assert.match(styles, /\.cad-agent-proposal/);
});
