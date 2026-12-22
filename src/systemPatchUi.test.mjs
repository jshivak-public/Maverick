import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const assistantPath = new URL("./ArchitectureAssistant.jsx", import.meta.url);
const previewPath = new URL("./SystemPatchPreview.jsx", import.meta.url);
const appPath = new URL("./App.jsx", import.meta.url);
const stylesPath = new URL("./styles.css", import.meta.url);

test("the architecture agent routes requirement changes to impact analysis before ordinary regeneration", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(assistant, /requestSystemChangePreview\(trimmed, controller\.signal\)/);
  assert.match(assistant, /setSystemPatchPreview\(impactPreview\)/);
  assert.match(assistant, /Nothing has changed yet/);
  assert.match(assistant, /reasoning_mode: "hybrid_llm"/);
  assert.match(assistant, /if \(impactPreview\)[\s\S]*return;/);
});

test("the system patch preview renders every acceptance section and human-readable diffs", async () => {
  const preview = await readFile(previewPath, "utf8");
  assert.match(preview, /SYSTEM_PATCH_SECTIONS\.map/);
  assert.match(preview, /Generated artifacts/);
  assert.match(preview, /Verification and unresolved questions/);
  assert.match(preview, /Preserved \/ no change/);
  assert.match(preview, /formatSystemPatchValue\(change\.before\)/);
  assert.match(preview, /formatSystemPatchValue\(change\.after\)/);
  assert.match(preview, /Technical patch details/);
  assert.match(preview, /Atomic synchronized revision/);
  assert.match(preview, /Projected total/);
  assert.match(preview, /Cannot apply yet:/);
  assert.match(preview, /systemPatchApplyBlockReason/);
  assert.match(preview, /Original request/);
  assert.match(preview, /View full request/);
  assert.match(preview, /Baseline unchanged/);
});

test("approval, rejection, editing, conflict handling, and undo are explicit controls", async () => {
  const preview = await readFile(previewPath, "utf8");
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(preview, /Update system/);
  assert.match(preview, /> Reject</);
  assert.match(preview, /> Edit request</);
  assert.match(preview, /has-conflict/);
  assert.match(preview, /Re-submit the request to re-evaluate it/);
  assert.match(preview, /Undo patch/);
  assert.match(assistant, /systemPatchBusy/);
  assert.match(assistant, /systemPatchApplyingRef\.current/);
  assert.match(assistant, /disabled=\{systemPatchBusy\}/);
});

test("committed system patches synchronize every returned artifact while preserving manual work", async () => {
  const app = await readFile(appPath, "utf8");
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(app, /const applySystemPatchResult = useCallback/);
  assert.match(app, /mergePatchedCanvasNodes\(nodes, converted\.components \|\| \[\]\)/);
  assert.match(app, /setArchitectureModel\(nextArchitectureModel\)/);
  assert.match(app, /setArchitectureSystemMap\(nextSystemMap\)/);
  assert.match(app, /const synchronized = payload\?\.synchronized_artifacts/);
  assert.match(app, /mergeSchematicStateManualPositions\(current, synchronizedSchematic\)/);
  assert.match(app, /setConnectionWorkspaceState/);
  assert.match(app, /setVirtualPrototypeState/);
  assert.match(app, /setSoftwareWorkspaceState/);
  assert.match(app, /schematicStatus\.startsWith\("synchronized"\) \? "synced" : "out_of_date"/);
  assert.match(app, /systemArtifacts=\{\{/);
  assert.match(assistant, /artifacts: systemArtifacts/);
  assert.equal(app.includes("setConnectionWorkspaceState(nextArchitectureModel"), false);
  assert.match(app, /setSelectedSystemMapNodeId\(firstSystemNode\?\.id \|\| null\)/);
});

test("the impact preview uses a bounded, scrollable assistant surface", async () => {
  const styles = await readFile(stylesPath, "utf8");
  assert.match(styles, /\.assistant-system-patch-shell/);
  assert.match(styles, /max-height: min\(68vh, 720px\)/);
  assert.match(styles, /\.system-patch-preview-actions/);
  assert.match(styles, /position: sticky/);
});
