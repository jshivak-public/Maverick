import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const appSource = await readFile(new URL("../App.jsx", import.meta.url), "utf8");
const assistantSource = await readFile(new URL("../ArchitectureAssistant.jsx", import.meta.url), "utf8");
const issuePanelSource = await readFile(new URL("../IssueFoldersPanel.jsx", import.meta.url), "utf8");
const stylesSource = await readFile(new URL("../styles.css", import.meta.url), "utf8");

test("schematic zero-memory review and verification are coordinated by the right Schematic Agent", () => {
  assert.match(assistantSource, /SchematicReviewAgentCard/);
  assert.match(assistantSource, /Review and verification/);
  assert.match(assistantSource, /Run zero-memory review/);
  assert.match(assistantSource, /Verify with evidence/);
  assert.match(assistantSource, /Resolve safe issues/);
  assert.match(appSource, /schematicAuditorState=\{schematicAuditorState\}/);
  assert.match(appSource, /onRunSchematicAudit=\{runSchematicAudit\}/);
  assert.match(appSource, /onVerifySchematic=\{runVerifiedSchematicReview\}/);
  assert.match(appSource, /onApplySchematicEvidenceProposal=\{applyPendingSchematicProposal\}/);
  assert.match(assistantSource, /Evidence-backed repair ready/);
  assert.match(stylesSource, /\.assistant-schematic-review/);
});

test("left schematic issue drawer is results-only and routes repairs into the Schematic Agent", () => {
  assert.match(appSource, /managedByAssistant/);
  assert.match(issuePanelSource, /This panel only lists the resulting issues/);
  assert.match(appSource, /action: "resolve_existing_schematic_issue"/);
  assert.equal(appSource.includes('{ id: "evidence", label: "Evidence agent", icon: Search }'), false);
});

test("schematic review card participates in the assistant message scrollbar", () => {
  assert.match(assistantSource, /className="assistant-schematic-review-scroll-item"/);
  const messagesStart = assistantSource.indexOf('className="assistant-messages"');
  const reviewPlacement = assistantSource.indexOf('className="assistant-schematic-review-scroll-item"');
  const architecturePatchPlacement = assistantSource.indexOf('workspaceSection === "architecture" && systemPatchPreview');
  assert.ok(messagesStart >= 0);
  assert.ok(reviewPlacement > messagesStart);
  assert.ok(architecturePatchPlacement > reviewPlacement);
  assert.match(stylesSource, /\.assistant-schematic-review-scroll-item/);
  assert.match(stylesSource, /\.assistant-schematic-review \{[\s\S]*?margin: 4px 0 8px/);
});
