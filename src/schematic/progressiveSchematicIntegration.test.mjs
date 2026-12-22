import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const appPath = new URL("../App.jsx", import.meta.url);
const assistantPath = new URL("../ArchitectureAssistant.jsx", import.meta.url);
const pcbPath = new URL("./PCBReadinessPanel.jsx", import.meta.url);

test("stream candidates update the working canvas before final release", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(assistant, /packet\.type === "candidate"/);
  assert.match(assistant, /onApplyWorkingSchematicCandidate/);
  assert.match(assistant, /candidate\.schematic_plan \|\| null/);
});

test("canonical promotion requires complete-reviewable plus can_commit", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  const app = await readFile(appPath, "utf8");
  assert.match(assistant, /generated\.can_commit === true && generated\.status === "complete_reviewable"/);
  assert.match(app, /generationResult\?\.can_commit !== true \|\| releaseStatus !== "complete_reviewable"/);
  assert.match(app, /stampCanonicalSchematic/);
});

test("working and canonical schematic state are stored separately", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /const \[canonicalSchematicState, setCanonicalSchematicState\]/);
  assert.match(app, /canonicalState: canonicalSchematicStateRef\.current/);
  assert.match(app, /schematicSyncStatus: "candidate"/);
});

test("PCB and downstream artifacts are pinned to canonical schematic", async () => {
  const app = await readFile(appPath, "utf8");
  const panel = await readFile(pcbPath, "utf8");
  assert.match(app, /downstreamCanonicalSchematic\(connectionWorkspaceState, canonicalSchematicState\)/);
  assert.match(app, /buildPcbReadinessReport\(downstreamSchematicState \|\| \{\}/);
  assert.match(app, /locked=\{!downstreamSchematicState\}/);
  assert.match(app, /schematic: downstreamSchematicState/);
  assert.match(panel, /PCB readiness locked to canonical schematic/);
});

test("right-side schematic agent exposes causal realization metrics separately from schematic review", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  for (const label of [
    "Electrical realization",
    "Schematic-ready parts",
    "Physical terminals",
    "Support circuits",
    "Electrical gates",
    "Blocking roots",
    "Pending dependencies",
    "Verification items",
    "Schematic/ERC candidate",
    "Structural/ERC blockers",
    "Safe automatic repairs",
  ]) {
    assert.ok(assistant.includes(label), `missing progress label ${label}`);
  }
  assert.match(assistant, /schematicReviewPresentation/);
  assert.match(assistant, /Retry automatic realization/);
  assert.match(assistant, /action: "generate_from_architecture"/);
  assert.doesNotMatch(assistant, /Math\.max\(blockerCount, Number\(generationProgress\.blockers\)/);
});

test("long-running schematic streams deduplicate render-equivalent candidates and throttle persistence", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  const app = await readFile(appPath, "utf8");
  assert.match(assistant, /SCHEMATIC_CANDIDATE_APPLY_THROTTLE_MS = 5000/);
  assert.match(assistant, /schematicCandidateRenderKey/);
  assert.match(assistant, /candidateKey === lastAppliedCandidateKey/);
  assert.match(app, /schematicCandidatePersistenceRef/);
  assert.match(app, /persistWorkingSchematicCandidate/);
  assert.match(app, /now - state\.lastSavedAt >= 5000/);
});

test("interrupted schematic generation exposes checkpoint resume after a renderer restart", async () => {
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(assistant, /writeSchematicGenerationRecovery/);
  assert.match(assistant, /readSchematicGenerationRecovery/);
  assert.match(assistant, /Interrupted schematic generation can resume/);
  assert.match(assistant, /displayText: "Resume interrupted schematic generation"/);
});
