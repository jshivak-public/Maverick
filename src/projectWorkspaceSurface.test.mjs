import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const chatSource = fs.readFileSync(new URL("./MaverickChat.jsx", import.meta.url), "utf8");
const appSource = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
const panelSource = fs.readFileSync(new URL("./ProjectWorkspacePanel.jsx", import.meta.url), "utf8");

test("Chat reuses the canonical system change preview and apply endpoints", () => {
  assert.match(chatSource, /api\/system\/change\/preview/);
  assert.match(chatSource, /api\/system\/patch\/apply/);
  assert.match(chatSource, /normalizeSystemPatchPreview/);
  assert.match(chatSource, /SystemPatchPreview/);
});

test("App passes the active canonical artifacts into the project command center", () => {
  assert.match(appSource, /const unifiedProjectContext = \{/);
  assert.match(appSource, /projectContext=\{unifiedProjectContext\}/);
  assert.match(appSource, /architecture: projectArchitectureContext/);
  assert.match(appSource, /const canonicalProjectArchitecture = activeWorkspaceId/);
  assert.match(appSource, /mergeExtractedRequirements\(canonicalProjectArchitecture, activeConversationRequirements/);
  assert.match(appSource, /onApplySystemPatch=\{applySystemPatchResult\}/);
  assert.match(appSource, /schematicSyncStatus/);
});

test("project command center exposes requirements and downstream artifact review", () => {
  assert.match(panelSource, /Review requirements/);
  assert.match(panelSource, /Downstream artifact queue/);
  assert.match(panelSource, /Current trusted baseline/);
  assert.match(panelSource, /Propose a change/);
});
