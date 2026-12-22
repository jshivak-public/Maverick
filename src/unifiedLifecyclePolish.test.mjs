import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname);
const read = (name) => fs.readFileSync(path.join(root, name), "utf8");
const navigation = read("UnifiedProjectNavigation.jsx");
const workspace = read("UnifiedProjectWorkspace.jsx");
const tabs = read("UnifiedArtifactTabs.jsx");
const app = read("App.jsx");
const chat = read("MaverickChat.jsx");

function buttonTags(source) {
  return source.match(/<button\b[\s\S]*?>/g) || [];
}

test("unified lifecycle navigation exposes real project and administration destinations", () => {
  for (const destination of ["overview", "requirements", "system_design", "implementation", "verification", "changes", "project_history", "project_settings"]) {
    assert.match(navigation, new RegExp(destination));
  }
  assert.match(navigation, /Maverick Assistant/);
  assert.match(navigation, /NAV_COLLAPSED_KEY/);
});

test("every button introduced by the unified lifecycle components has a click action", () => {
  for (const [name, source] of [["navigation", navigation], ["workspace", workspace], ["artifact tabs", tabs]]) {
    const buttons = buttonTags(source);
    assert.ok(buttons.length > 0, `${name} should contain interactive buttons`);
    for (const tag of buttons) assert.match(tag, /onClick=/, `${name} contains a button without an onClick handler: ${tag}`);
  }
});

test("all lifecycle launch destinations are handled by App", () => {
  const requiredTargets = [
    "overview", "requirements", "system_design", "implementation", "verification", "changes", "project_settings", "chat",
    "project_history", "architecture", "electrical_architecture", "system_map", "interfaces", "software_architecture",
    "virtual_prototype", "connections", "software_workspace", "bom", "build_plan", "architecture_auditor", "live_analysis",
    "schematic_evidence", "cad",
  ];
  for (const target of requiredTargets) assert.match(app, new RegExp(`\\b${target}\\b`), `App must handle ${target}`);
});

test("changes workspace is wired to the real patch preview and approval actions", () => {
  assert.match(workspace, /<SystemPatchPreview/);
  assert.match(workspace, /onApprove=\{\(\) => onWorkflowAction\?\.\("approve"\)\}/);
  assert.match(workspace, /onReject=\{\(\) => onWorkflowAction\?\.\("reject"\)\}/);
  assert.match(workspace, /onEdit=\{\(\) => onWorkflowAction\?\.\("edit"\)\}/);
  assert.match(chat, /api\/system\/change\/preview/);
  assert.match(chat, /api\/system\/patch\/apply/);
});

test("project settings actions use the existing workspace dialogs", () => {
  assert.match(workspace, /onProjectAction\?\.\("rename"\)/);
  assert.match(workspace, /onProjectAction\?\.\("delink"\)/);
  assert.match(workspace, /onProjectAction\?\.\("delete"\)/);
  assert.match(app, /setPendingWorkspaceRenameId/);
  assert.match(app, /setPendingWorkspaceDelinkId/);
  assert.match(app, /setPendingWorkspaceDeleteId/);
});

test("artifact tabs preserve every existing primary engineering workspace", () => {
  for (const label of ["Architecture", "Electrical Wiring Map", "System Map", "Physical Design", "BOM", "Schematic", "Firmware", "Mechanical / CAD", "Build Plan"]) {
    assert.match(tabs, new RegExp(label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
  }
});


test("Implementation navigation removes the Assembly / As-Built lifecycle tab", () => {
  assert.doesNotMatch(navigation, /Assembly \/ As-Built/);
  assert.doesNotMatch(tabs, /Assembly \/ As-Built/);
  assert.doesNotMatch(app, /prototype_configurations/);
  assert.match(navigation, /Electrical Wiring Map/);
});
