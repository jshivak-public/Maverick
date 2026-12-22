import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const app = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
const software = fs.readFileSync(new URL("./SoftwareWorkspace.jsx", import.meta.url), "utf8");
const prototype = fs.readFileSync(new URL("./VirtualPrototypeAssistant.jsx", import.meta.url), "utf8");
const styles = fs.readFileSync(new URL("./styles.css", import.meta.url), "utf8");

test("top engineering menu is removed from the editor canvas", () => {
  assert.doesNotMatch(app, /<UnifiedArtifactTabs/);
});

test("AI Assistant is exposed in the top-right editor chrome", () => {
  assert.match(prototype, /AI Assistant/);
  assert.match(software, /software-ai-assistant/);
  assert.match(styles, /\.assistant-toggle/);
});

test("editor Home controls return to Overview", () => {
  assert.match(app, /openUnifiedDestination\("overview"\)/);
  assert.match(software, /Back to Overview/);
});
