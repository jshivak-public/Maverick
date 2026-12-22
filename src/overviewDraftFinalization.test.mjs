import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const workspace = fs.readFileSync(new URL("./UnifiedProjectWorkspace.jsx", import.meta.url), "utf8");
const app = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
const styles = fs.readFileSync(new URL("./styles.css", import.meta.url), "utf8");

test("draft or reconstructed projects continue in chat before implementation", () => {
  assert.match(app, /const needsChatFinalization = Boolean\(activeWorkspaceId && !architectureFinalized\)/);
  assert.match(workspace, /Finish the project definition in chat/);
  assert.match(workspace, /target: "chat"/);
  assert.match(workspace, /Continue in chat/);
  assert.match(workspace, /needsChatFinalization/);
  assert.match(workspace, /Finalize the system architecture in chat/);
});

test("overview title is directly clickable and uses the existing rename flow", () => {
  assert.match(workspace, /className="unified-project-title-button"/);
  assert.match(workspace, /onProjectAction\?\.\("rename"\)/);
  assert.match(workspace, /aria-label=\{`Rename project \$\{summary\.title\}`\}/);
  assert.match(styles, /\.unified-project-title-button/);
});
