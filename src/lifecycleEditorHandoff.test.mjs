import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname);
const read = (name) => fs.readFileSync(path.join(root, name), "utf8");
const app = read("App.jsx");
const workspace = read("UnifiedProjectWorkspace.jsx");
const chat = read("MaverickChat.jsx");
const software = read("SoftwareWorkspace.jsx");
const styles = read("styles.css");


test("overview can start an isolated new project conversation", () => {
  assert.match(workspace, /New project/);
  assert.match(workspace, /onCreateProject/);
  assert.match(app, /createNewUnifiedProject/);
  assert.match(app, /action: "new_project"/);
  assert.match(chat, /action === "new_project"/);
  assert.match(chat, /startNewChat\(\)/);
});

test("global lifecycle navigation hands off to full engineering editors", () => {
  assert.match(app, /isEngineeringEditorView\(viewMode\)/);
  assert.match(app, /showLifecycleNavigation/);
  assert.match(app, /showWorkspaceToolRail/);
  assert.match(app, /workspace-shell-transition/);
  assert.match(app, /engineering-editor-mode/);
});

test("editor logos return to Overview", () => {
  assert.match(app, /onBrandClick=\{\(\) => openUnifiedDestination\("overview"\)\}/);
  assert.match(software, /onBackToLifecycle/);
  assert.match(software, /Back to Overview/);
  assert.match(app, /onBackToLifecycle=\{\(\) => openUnifiedDestination\("overview"\)\}/);
});

test("engineering editors do not render a competing top lifecycle menu", () => {
  assert.doesNotMatch(app, /<UnifiedArtifactTabs/);
  assert.match(app, /engineering-editor-mode/);
});

test("overview is an operational engineering control panel", () => {
  assert.match(workspace, /Current engineering focus/);
  assert.match(workspace, /Needs attention/);
  assert.match(workspace, /Artifact health/);
  assert.match(workspace, /Recent changes/);
  assert.match(workspace, /Continue work/);
  assert.doesNotMatch(workspace.slice(workspace.indexOf("function Overview("), workspace.indexOf("function requirementField")), /EngineeringArtifactFlow/);
});


test("project rail morphs into the editor shell without competing navigation", () => {
  assert.match(app, /deriveWorkspaceShellTransition/);
  assert.match(app, /data-shell-transition/);
  assert.match(styles, /maverickLifecycleRailOut/);
  assert.match(styles, /maverickEditorRailIn/);
  assert.match(styles, /maverickMarkIntoEditor/);
  assert.match(styles, /prefers-reduced-motion/);
});
