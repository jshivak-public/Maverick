import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname);
const read = (name) => fs.readFileSync(path.join(root, name), "utf8");
const navigation = read("UnifiedProjectNavigation.jsx");
const assistant = read("ArchitectureAssistant.jsx");
const software = read("SoftwareWorkspace.jsx");
const workspace = read("UnifiedProjectWorkspace.jsx");
const app = read("App.jsx");

test("sidebar exposes one canonical System Map route and keeps implementation artifacts live", () => {
  assert.match(navigation, /system_design:\s*\[\s*\{ id: "system_map"/);
  for (const destination of ["connections", "software_workspace"]) {
    assert.match(navigation, new RegExp(`id: "${destination}"`));
  }
  assert.match(navigation, /projectArtifactStatusLabel/);
  assert.match(navigation, /unified-engineering-status-dot/);
  assert.match(navigation, /onNavigate\?\.\(item\.id\)/);
});

test("engineering editors use a minimal Home and AI Assistant shell", () => {
  assert.match(assistant, /AI Assistant/);
  assert.match(app, /onBrandClick=\{\(\) => openUnifiedDestination\("overview"\)\}/);
  assert.match(software, /Back to Overview/);
  assert.doesNotMatch(app, /<UnifiedArtifactTabs/);
});

test("system design and implementation use the same connected flow component", () => {
  assert.match(workspace, /function EngineeringArtifactFlow/);
  assert.match(workspace, /emphasis="design"/);
  assert.match(workspace, /Physical Design/);
  assert.match(workspace, /develop in parallel/);
  assert.match(workspace, /emphasis="implementation"/);
  assert.match(workspace, /Architecture is the shared source/);
});

test("App routes every editor logo back to Overview", () => {
  assert.match(app, /onBrandClick=\{\(\) => openUnifiedDestination\("overview"\)\}/);
  assert.match(app, /onBackToLifecycle=\{\(\) => openUnifiedDestination\("overview"\)\}/);
});


test("System Design opens its lifecycle page and BOM plus Build Plan use standalone workflow views", () => {
  assert.match(navigation, /onNavigate\?\.\(item\.id\)/);
  assert.match(app, /setViewMode\("bom"\)/);
  assert.match(app, /setViewMode\("build_plan"\)/);
  assert.match(app, /viewMode === "bom"/);
  assert.match(app, /<StandaloneBomWorkspace/);
  assert.match(app, /<StandaloneBuildPlanWorkspace/);
});

test("System Map begins with its internal System Functions Interfaces and Traceability toolbar", () => {
  const map = read("ArchitectureLanes.jsx");
  assert.match(map, /aria-label="System Map views"/);
  assert.doesNotMatch(map, /engineering-system-map-header/);
});

test("System Map owns the assistant toggle and collapsed project navigation is icon only", () => {
  const map = read("ArchitectureLanes.jsx");
  const styles = read("styles.css");
  assert.match(map, /engineering-map-assistant-button/);
  assert.match(map, /onToggleAssistant/);
  assert.match(app, /showToggle=\{!\(architectureViewMode === "system_map" && systemMapAvailable\)\}/);
  assert.match(navigation, /hidden=\{collapsed \|\| !open\}/);
  assert.match(styles, /is-collapsed \.unified-engineering-children[\s\S]*display: none !important/);
});

test("System Map keeps zoom controls on the canvas and uses readable contract and traceability workspaces", () => {
  const map = read("ArchitectureLanes.jsx");
  const styles = read("styles.css");
  assert.match(map, /engineering-map-canvas-controls/);
  assert.match(map, /aria-label="System Map zoom controls"/);
  assert.doesNotMatch(map, /engineering-map-zoom-controls/);
  assert.match(map, /Interface contracts/);
  assert.match(map, /engineering-interface-workspace/);
  assert.match(map, /Selected contract/);
  assert.match(map, /Requirement traceability/);
  assert.match(map, /requirement → design allocation → implementation → verification evidence/);
  assert.match(styles, /engineering-interface-list-scroll[\s\S]*overflow-y: auto/);
  assert.match(styles, /engineering-traceability-list[\s\S]*overflow-y: auto/);
  assert.match(styles, /engineering-map-node > strong[\s\S]*white-space: normal/);
});
