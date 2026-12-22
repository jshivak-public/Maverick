import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const chatPath = new URL("./MaverickChat.jsx", import.meta.url);
const previewPath = new URL("./SystemPatchPreview.jsx", import.meta.url);
const appPath = new URL("./App.jsx", import.meta.url);
const stylesPath = new URL("./styles.css", import.meta.url);

test("a proposed project change exposes an Update system action at the bottom of Chat", async () => {
  const chat = await readFile(chatPath, "utf8");
  const preview = await readFile(previewPath, "utf8");
  const styles = await readFile(stylesPath, "utf8");

  assert.match(chat, /idea-update-system-bar/);
  assert.match(chat, /Update system/);
  assert.match(chat, /onClick=\{applyPendingSystemPatch\}/);
  assert.match(preview, /Updating system…/);
  assert.match(preview, /Update system/);
  assert.match(styles, /\.idea-update-system-bar/);
});

test("the committed system update respects synchronized versus regeneration-required artifacts", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /synchronizedSchematicEnvelope/);
  assert.match(app, /schematicStatus\.startsWith\("synchronized"\) \? "synced" : "out_of_date"/);
  assert.match(app, /synchronizedPrototypeEnvelope/);
  assert.match(app, /synchronizedSoftwareEnvelope/);
});
