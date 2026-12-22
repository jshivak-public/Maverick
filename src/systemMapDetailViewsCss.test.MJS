import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const source = fs.readFileSync(new URL("./ArchitectureLanes.jsx", import.meta.url), "utf8");
const styles = fs.readFileSync(new URL("./styles.css", import.meta.url), "utf8");

test("Interfaces uses a styled, independently scrollable contract workspace", () => {
  assert.match(source, /engineering-interface-workspace/);
  assert.match(source, /engineering-interface-list-scroll/);
  assert.match(source, /engineering-interface-focus-scroll/);
  assert.match(styles, /\.engineering-interface-workspace\s*\{/);
  assert.match(styles, /\.engineering-interface-list-scroll\s*\{[^}]*overflow-y:\s*auto/s);
  assert.match(styles, /\.engineering-interface-focus-scroll\s*\{[^}]*overflow-y:\s*auto/s);
});

test("Traceability uses the requirement to proof chain cards", () => {
  assert.match(source, /Requirement traceability/);
  assert.match(source, /engineering-trace-chain/);
  assert.match(source, /label="Design allocation"/);
  assert.match(source, /label="Implementation"/);
  assert.match(source, /label="Proof"/);
  assert.match(styles, /\.engineering-trace-card\s*\{/);
  assert.match(styles, /\.engineering-trace-chain\s*\{/);
});
