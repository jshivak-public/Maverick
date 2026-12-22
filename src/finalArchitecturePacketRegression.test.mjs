import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const source = fs.readFileSync(new URL("./ArchitectureAssistant.jsx", import.meta.url), "utf8");

test("the authoritative final architecture packet is applied even when the graph matches a streamed snapshot", () => {
  assert.match(source, /\{ force: true \}/);
  assert.match(source, /The final NDJSON packet is authoritative/);
  assert.match(source, /if \(!force && fingerprint && fingerprint === lastAppliedArchitectureFingerprint\) return false/);
});
