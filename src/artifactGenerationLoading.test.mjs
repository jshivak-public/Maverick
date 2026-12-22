import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const appSource = await readFile(new URL("./App.jsx", import.meta.url), "utf8");
const gateSource = await readFile(new URL("./ArtifactGenerationGate.jsx", import.meta.url), "utf8");
const stylesSource = await readFile(new URL("./styles.css", import.meta.url), "utf8");

test("schematic prompting replaces the empty generation gate with a full-canvas loading state", () => {
  assert.match(appSource, /const \[schematicPrompting, setSchematicPrompting\] = useState\(false\)/);
  assert.match(appSource, /generating=\{schematicPrompting\}/);
  assert.match(appSource, /onPromptingChange=\{setSchematicPrompting\}/);
  assert.match(gateSource, /if \(generating\)/);
  assert.match(gateSource, /Building the electrical schematic/);
  assert.match(gateSource, /canonical semantic netlist/);
  assert.match(stylesSource, /\.artifact-generation-gate\.is-generating/);
  assert.match(stylesSource, /artifact-generation-scan/);
});


test("generation opens blank artifact workspaces and offers manual schematic creation", () => {
  assert.match(appSource, /hasGeneratedSchematic \|\| schematicPrompting \|\| connectionWorkspaceState\?\.manualWorkspaceOpen/);
  assert.match(appSource, /generationActive=\{schematicPrompting\}/);
  assert.match(appSource, /virtualPrototype\?\.parts\?\.length \|\| prototypePrompting/);
  assert.match(appSource, /generationActive=\{prototypePrompting\}/);
  assert.match(appSource, /const createManualSchematicWorkspace = useCallback/);
  assert.match(gateSource, /Create schematic manually/);
  assert.match(stylesSource, /prototype-generation-blank-grid/);
  assert.match(stylesSource, /software-workspace-grid\.is-empty-generation/);
});
