import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const assistantPath = new URL("../ArchitectureAssistant.jsx", import.meta.url);
const appPath = new URL("../App.jsx", import.meta.url);

test("normal Schematic Agent requests use the dedicated patch endpoints", async () => {
  const source = await readFile(assistantPath, "utf8");
  assert.match(source, /api\/schematic\/agent\/plan\/stream/);
  assert.match(source, /api\/schematic\/agent\/preview/);
  assert.match(source, /workspaceSection === "schematic"/);
  assert.equal(source.includes("buildSchematicAgentMessages"), false);
  assert.equal(source.includes("onApplySchematic?."), false);
  assert.match(source, /assistant-patch-approval-shell/);
  assert.match(source, /onApply=\{applyPendingSchematicPatch\}/);
});

test("App wires preview, apply, undo, history, and revision props without full regeneration", async () => {
  const source = await readFile(appPath, "utf8");
  assert.match(source, /onApplySchematicPatch=\{applySchematicPatch\}/);
  assert.match(source, /onUndoSchematicPatch=\{undoSchematicPatch\}/);
  assert.match(source, /schematicPatchHistory=\{schematicPatchHistory\}/);
  assert.match(source, /api\/schematic\/agent\/apply/);
  assert.match(source, /api\/schematic\/agent\/undo/);
  assert.equal(source.includes("onApplySchematic={applySchematicFromArchitecture}"), false);
  assert.match(source, /assistantInset=\{assistantOpen \? assistantPanelWidth : 0\}/);
});

test("unsafe schematic previews remain user-applicable through an explicit override", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  const app = await readFile(appPath, "utf8");
  const previewPath = new URL("./SchematicPatchPreview.jsx", import.meta.url);
  const preview = await readFile(previewPath, "utf8");
  assert.match(preview, /Apply anyway/);
  assert.match(preview, /allowUnsafe/);
  assert.match(preview, /I understand this change increases structural blockers/);
  assert.match(assistant, /allowUnsafe/);
  assert.match(app, /allow_unsafe: Boolean\(allowUnsafe\)/);
});

test("schematic evidence review uses a live streamed progress endpoint", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /api\/schematic\/evidence\/review\/stream/);
  assert.match(app, /readNdjsonResponse/);
  assert.match(app, /progressEvents/);
  assert.match(app, /busyStartedAt/);
});

test("architecture and schematic assistants stay mounted with stable section session keys", async () => {
  const app = await readFile(appPath, "utf8");
  const mountedAssistants = app.match(/<ArchitectureAssistant/g) || [];
  assert.equal(mountedAssistants.length, 2);
  assert.match(app, /visible=\{viewMode === "architecture"\}/);
  assert.match(app, /visible=\{viewMode === "connections"\}/);
  assert.match(app, /sessionKey=\{`\$\{activeWorkspaceId \|\| "unlinked"\}:architecture`\}/);
  assert.match(app, /sessionKey=\{`\$\{activeWorkspaceId \|\| "unlinked"\}:schematic`\}/);
  assert.equal(app.includes('sessionKey={`${activeWorkspaceId || "unlinked"}:${viewMode}`}'), false);
});

test("Convert to schematic opens the Schematic Agent and streams an AI semantic netlist", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  const app = await readFile(appPath, "utf8");
  assert.match(assistant, /api\/schematic\/generate\/stream/);
  assert.match(assistant, /generateSchematicFromArchitecture/);
  assert.match(assistant, /packet\.type === "progress"/);
  assert.match(assistant, /onApplyGeneratedSchematic/);
  assert.match(app, /queueAiSchematicGeneration/);
  assert.match(app, /setViewMode\("connections"\)/);
  assert.match(app, /setAssistantOpen\(true\)/);
  assert.match(app, /setSchematicAssistantMode\("agent"\)/);
  assert.match(app, /action: "generate_from_architecture"/);
  assert.match(app, /architectureHasUsableGraph\(architecture\)/);
  assert.match(app, /allowWorkingArchitecture: draftOverride/);
  assert.match(app, /userConfirmedBlockerOverride: draftOverride/);
  assert.match(app, /Resolve the architecture blockers or explicitly continue with a draft/);
  assert.match(app, /draftMode=\{schematicConversionReady && !architectureArtifactReady\}/);
  assert.match(app, /onGenerateDraft=\{createDraftSchematicFromCurrentArchitecture\}/);
  assert.match(app, /onApplyGeneratedSchematic=\{applyGeneratedSchematicPlan\}/);
  assert.equal(app.includes("applySchematicFromArchitecture"), false);
  assert.equal(assistant.includes("without another model call"), false);
});

test("generated schematic success waits for the editor hydration commit", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  const app = await readFile(appPath, "utf8");
  const editorPath = new URL("../ArduinoNanoPage.jsx", import.meta.url);
  const editor = await readFile(editorPath, "utf8");

  assert.match(app, /generationCommitId/);
  assert.match(app, /schematicHydrationWaitersRef/);
  assert.match(app, /onHydratedState=\{handleSchematicHydrated\}/);
  assert.match(app, /editor did not confirm that it rendered/);
  assert.match(editor, /scheduledExternalRevision !== externalStateRevisionRef\.current/);
  assert.match(editor, /onHydratedState\?\.\(/);
  assert.match(assistant, /commitReceipt = await onApplyGeneratedSchematic/);
  assert.match(assistant, /commitReceipt\.state \|\| commitReceipt/);
});


test("empty schematic action requests recover by regeneration instead of patch clarification", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(assistant, /shouldGenerateSchematicFromArchitecture/);
  assert.match(assistant, /schematicStateRef/);
  assert.match(assistant, /regenerate_from_architecture/);
  assert.match(assistant, /generateAndCommitSchematic/);
  assert.match(assistant, /architecture: architectureModel \|\| \{\}/);
});


test("dense generated schematic rendering skips hidden traces and bounds the GPU grid layer", async () => {
  const pageSource = await readFile(new URL("../ArduinoNanoPage.jsx", import.meta.url), "utf8");
  const cssSource = await readFile(new URL("../ArduinoNanoPage.css", import.meta.url), "utf8");
  assert.match(pageSource, /tracePlan\.intentionallyHidden\) return null/);
  assert.match(pageSource, /trace\.manual \|\| wholeSelected \? getTraceHandlePointsFromPlan/);
  assert.ok(cssSource.includes("browser/GPU crashes while panning dense generated schematics"));
  assert.match(cssSource, /width:\s*4096px;[\s\S]*height:\s*4096px;/);
});
