import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const config = fs.readFileSync(new URL("../vite.config.js", import.meta.url), "utf8");
const dockerfile = fs.readFileSync(new URL("../Dockerfile", import.meta.url), "utf8");
const backend = fs.readFileSync(new URL("../backend/main.py", import.meta.url), "utf8");

test("production entry, CSS, and lazy chunks use rolling-deploy-safe names", () => {
  assert.match(config, /entryFileNames:\s*["']assets\/app\.js["']/);
  assert.match(config, /chunkFileNames:\s*["']assets\/\[name\]\.js["']/);
  assert.match(config, /cssCodeSplit:\s*false/);
  assert.match(config, /assets\/app\.css/);
  assert.match(dockerfile, /COPY vite\.config\.js \.\//);
});

test("frontend delivery recovers stale hashes and never serves HTML as an asset", () => {
  assert.match(backend, /_stable_asset_alias/);
  assert.match(backend, /X-Maverick-Asset-Recovery/);
  assert.match(backend, /Response\(status=404, mimetype=["']text\/plain["']\)/);
  assert.match(backend, /no-store, max-age=0, must-revalidate/);
  assert.doesNotMatch(backend, /max-age=31536000, immutable/);
});
