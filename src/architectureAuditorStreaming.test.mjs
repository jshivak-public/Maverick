import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";

const appSource = readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
const assistantSource = readFileSync(new URL("./ArchitectureAssistant.jsx", import.meta.url), "utf8");
const stylesSource = readFileSync(new URL("./styles.css", import.meta.url), "utf8");

test("bulk architecture repair requests an NDJSON stream and merges server progress events", () => {
  assert.match(appSource, /Accept:\s*"application\/x-ndjson"/);
  assert.match(appSource, /stream:\s*true/);
  assert.match(appSource, /readNdjsonResponse\(response,\s*\(event\)/);
  assert.match(appSource, /mergeReviewProgressEvent\(current, event\)/);
});

test("Maverick Agent renders live auditor stages with counts and explicit no-change results", () => {
  assert.match(assistantSource, /architecture-agent-review-progress-list/);
  assert.match(assistantSource, /resolved_count/);
  assert.match(assistantSource, /blocker_count/);
  assert.match(assistantSource, /Retry automatic repair/);
  assert.match(stylesSource, /Architecture Agent live auditor\/fixer progress/);
  assert.match(stylesSource, /architecture-agent-review-result\.is-warning/);
});
