import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";

const gate = await readFile(new URL("./ArtifactGenerationGate.jsx", import.meta.url), "utf8");
const app = await readFile(new URL("./App.jsx", import.meta.url), "utf8");
const prototype = await readFile(new URL("./VirtualPrototypeAssistant.jsx", import.meta.url), "utf8");


test("all downstream artifact gates expose explicit confirmed draft generation", () => {
  assert.match(gate, /Proceed with blocked architecture\?/);
  assert.match(gate, /Proceed anyway/);
  assert.match(gate, /Proceed with draft/);
  assert.match(app, /onGenerateDraft=\{createDraftSchematicFromCurrentArchitecture\}/);
  assert.match(app, /allowWorkingArchitecture: true,[\s\S]*userConfirmedBlockerOverride: true/);
});


test("virtual prototype forwards explicit blocked-architecture confirmation", () => {
  assert.match(prototype, /userConfirmedBlockerOverride/);
  assert.match(prototype, /allowWorkingArchitecture/);
});


test("firmware draft does not automatically become current", () => {
  assert.match(app, /const previewOnly = normalizedWorkspace\.preview_only === true/);
  assert.match(app, /if \(!previewOnly\) \{[\s\S]*markDerivedArtifactCurrent/);
});
