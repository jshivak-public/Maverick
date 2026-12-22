import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname);
const app = fs.readFileSync(path.join(root, "App.jsx"), "utf8");
const styles = fs.readFileSync(path.join(root, "styles.css"), "utf8");
const service = fs.readFileSync(path.join(root, "../backend/architecture/service.py"), "utf8");
const chatbotBackend = fs.readFileSync(path.join(root, "../backend/chatbot_backend.py"), "utf8");

test("BOM always exposes documentation and sourcing links in a dark standalone layout", () => {
  assert.match(app, /function materialReferenceLinks/);
  assert.match(app, /Datasheet search/);
  assert.match(app, /Supplier search/);
  assert.match(app, /https:\/\/www\.amazon\.com\/s\?k=/);
  assert.match(styles, /material-document-link-purchase/);
  assert.match(styles, /standalone-bom-workspace \.material-card[\s\S]*background: #151c24/);
  assert.match(styles, /\.material-document-link[\s\S]*text-decoration: none/);
});

test("standalone Build Plan excludes Macro View and supports more than five generated steps", () => {
  assert.match(app, /function buildPlanStepEntries/);
  assert.match(app, /!step\?\.macro_view/);
  assert.match(app, /visibleSteps\.length/);
  assert.match(app, /handleVisibleStepChange/);
  assert.doesNotMatch(service, /Max 5 workflow_steps/);
  assert.doesNotMatch(service, /max 5 workflow steps/);
  assert.match(service, /max 12 workflow steps/);
  assert.match(service, /never exceed 12/);
});


test("Build Plan exposes detailed work packages and a grounded right-side agent", () => {
  assert.match(app, /BUILD PLAN AGENT/);
  assert.match(app, /Required project references/);
  assert.match(app, /Verification and evidence/);
  assert.match(app, /Safety gates/);
  assert.match(app, /api\/build-plan\/chat/);
  assert.match(chatbotBackend, /@chatbot_bp\.route\("\/build-plan\/chat"/);
  assert.match(chatbotBackend, /Never invent a part rating, pin, dependency, completed test, or safety claim/);
  assert.match(styles, /\.build-plan-agent-panel[\s\S]*position: sticky/);
  assert.match(styles, /standalone-build-plan-layout\.is-detailed[\s\S]*grid-template-columns/);
});
