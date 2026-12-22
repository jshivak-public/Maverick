import assert from "node:assert/strict";
import test from "node:test";
import {
  deriveWorkspaceShellTransition,
  isEngineeringEditorView,
} from "./workspaceShellTransition.js";

test("recognizes every full engineering editor", () => {
  for (const view of ["architecture", "connections", "virtual_prototype", "software_workspace"]) {
    assert.equal(isEngineeringEditorView(view), true, view);
  }
  assert.equal(isEngineeringEditorView("overview"), false);
  assert.equal(isEngineeringEditorView("implementation"), false);
});

test("derives lifecycle to editor transitions", () => {
  assert.deepEqual(deriveWorkspaceShellTransition("implementation", "connections"), {
    direction: "to-editor",
    editorView: "connections",
  });
});

test("derives editor to lifecycle transitions using the outgoing editor", () => {
  assert.deepEqual(deriveWorkspaceShellTransition("architecture", "overview"), {
    direction: "to-lifecycle",
    editorView: "architecture",
  });
});

test("does not animate between pages inside the same shell", () => {
  assert.equal(deriveWorkspaceShellTransition("overview", "requirements"), null);
  assert.equal(deriveWorkspaceShellTransition("architecture", "connections"), null);
});
