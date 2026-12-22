import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const appUrl = new URL("./App.jsx", import.meta.url);
const workspaceUrl = new URL("./UnifiedProjectWorkspace.jsx", import.meta.url);
const stylesUrl = new URL("./styles.css", import.meta.url);
const prototypeAssistantUrl = new URL("./VirtualPrototypeAssistant.jsx", import.meta.url);

test("the propagation queue provides explicit regeneration and disposition actions", async () => {
  const workspace = await readFile(workspaceUrl, "utf8");
  assert.match(workspace, /SYNCHRONIZABLE_ARTIFACT_STATUSES/);
  assert.match(workspace, /onSynchronizeArtifact\(\{ \.\.\.artifact, id: artifactId/);
  assert.match(workspace, /Regenerate/);
  assert.match(workspace, /Regenerating…/);
  assert.match(workspace, /onResolvePropagation/);
  assert.match(workspace, /Accept unchanged/);
  assert.match(workspace, /Mark unresolved/);
  assert.match(workspace, /hasPendingArtifactWork/);
});

test("Virtual Prototype synchronization re-prompts the existing artifact with the approved revision", async () => {
  const [app, assistant] = await Promise.all([
    readFile(appUrl, "utf8"),
    readFile(prototypeAssistantUrl, "utf8"),
  ]);
  assert.match(app, /buildArtifactSynchronizationRequest/);
  assert.match(app, /queueVirtualPrototypeGeneration\(\{ replaceExisting: true, synchronizationContext \}\)/);
  assert.match(assistant, /buildVirtualPrototypeGenerationPayload\(\{/);
  assert.match(assistant, /prototype: stripFileReferences\(prototype\)/);
  assert.match(app, /Preserve valid unaffected placements and traceability IDs/);
});

test("committed downstream artifacts clear their stale architecture status", async () => {
  const app = await readFile(appUrl, "utf8");
  assert.match(app, /markDerivedArtifactCurrent/);
  assert.match(app, /markDerivedArtifactCurrent\(\s*"virtual_prototype"/);
  assert.match(app, /status: statusToken/);
  assert.match(app, /source_revision: sourceRevision/);
  assert.match(app, /artifact_revision_history/);
  assert.match(app, /system_revision_id: sourceSystemRevisionId/);
});

test("synchronization actions have an explicit in-progress presentation", async () => {
  const styles = await readFile(stylesUrl, "utf8");
  assert.match(styles, /\.unified-artifact-row-action/);
  assert.match(styles, /button\.can-synchronize/);
  assert.match(styles, /cursor: wait/);
});

test("artifact completion is persisted to both architecture and change memory", async () => {
  const app = await readFile(appUrl, "utf8");
  assert.match(app, /changeWorkflow: markChangeMemory\(workspace\.changeWorkflow\)/);
  assert.match(app, /model: markArchitectureModel\(architectureSnapshot\.model\)/);
  assert.match(app, /synchronized_artifacts:/);
  assert.match(app, /review_status: committed \? "current" : "requires_review"/);
  assert.match(app, /preview_only: !committed/);
});
