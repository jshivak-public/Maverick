import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const navigationPath = new URL("./WorkspaceNavigation.jsx", import.meta.url);
const appPath = new URL("./App.jsx", import.meta.url);
const surfacePath = new URL("./SoftwareWorkspace.jsx", import.meta.url);

test("Software Workspace is the third System Design destination and an architecture conversion target", async () => {
  const navigation = await readFile(navigationPath, "utf8");
  const app = await readFile(appPath, "utf8");
  assert.match(navigation, /software_workspace/);
  assert.match(navigation, /Software Workspace/);
  assert.match(app, /Convert to Software Workspace/);
  assert.match(app, /queueSoftwareWorkspaceGeneration/);
  assert.match(app, /api\/software\/generate/);
});

test("Software Workspace uses a Cursor-like full IDE and exposes the review workflow", async () => {
  const source = await readFile(surfacePath, "utf8");
  assert.match(source, /software-activity-rail/);
  assert.match(source, /EXPLORER/);
  assert.match(source, /REQUIREMENTS/);
  assert.match(source, /SYSTEM MODEL LINKS/);
  assert.match(source, /MAVERICK SOFTWARE AGENT · FIRMWARE/);
  assert.match(source, /software-assistant-surface/);
  assert.match(source, /software-assistant-drawer/);
  assert.match(source, /assistant-drawer-open/);
  assert.match(source, /Describe the firmware to generate from this system design/);
  assert.match(source, /Generate from prompt/);
  assert.match(source, /software-generation-progress/);
  assert.doesNotMatch(source, /Object\.keys\(normalized\.files\)\.length} files<\/span>/);
  assert.match(source, /renderEditorWorkbench\(\)/);
  assert.match(source, /assistantVisible \? renderAssistantDrawer\(\) : null/);
  assert.match(source, /highlightSoftwareCode/);
  assert.match(source, /Approve patch/);
  assert.match(source, /Reject/);
  assert.match(source, /Undo/);
  assert.match(source, /Download/);
  assert.match(source, /api\/software\/validate/);
  assert.match(source, /Changes are never written silently/);
  assert.doesNotMatch(source, /WorkspaceNavigation/);
  assert.match(source, /unified-software-header/);
  assert.match(source, /CANONICAL FIRMWARE/);
  assert.match(source, /source_system_revision/);
  assert.match(source, /bindings: nextWorkspace\.bindings/);
});

test("Firmware stays available through the unified Implementation navigation", async () => {
  const app = await readFile(appPath, "utf8");
  const navigation = await readFile(new URL("./UnifiedProjectNavigation.jsx", import.meta.url), "utf8");
  const lifecycle = await readFile(new URL("./UnifiedProjectWorkspace.jsx", import.meta.url), "utf8");
  assert.doesNotMatch(app, /<UnifiedArtifactTabs/);
  assert.match(app, /viewMode === "software_workspace"/);
  assert.match(navigation, /label: "Firmware"/);
  assert.match(lifecycle, /label: "Firmware"/);
  assert.match(lifecycle, /software_workspace/);
});


test("Firmware automatically generates from an accepted architecture and offers confirmed draft generation for a blocked usable architecture", async () => {
  const app = await readFile(appPath, "utf8");
  const surface = await readFile(surfacePath, "utf8");
  assert.match(app, /viewMode !== "software_workspace"/);
  assert.match(app, /softwareAutoGenerationAttemptRef/);
  assert.match(app, /queueSoftwareWorkspaceGeneration\(\{ replaceExisting: false, prompt \}\)/);
  assert.match(app, /kind="software"/);
  assert.match(app, /prerequisiteReady=\{architectureDraftReady\}/);
  assert.match(app, /draftMode=\{architectureDraftReady && !architectureArtifactReady\}/);
  assert.match(app, /userConfirmedBlockerOverride: true/);
  assert.match(app, /import \{ apiFetch, apiUrl \} from "\.\/apiConfig"/);
  assert.match(app, /onWorkspaceChange=\{persistSoftwareWorkspaceState\}/);
  assert.match(surface, /software-activity-rail/);
  assert.match(surface, /software-assistant-drawer/);
  assert.match(surface, /setSoftwareWorkspaceUiState/);
  assert.match(surface, /pagehide/);
});
