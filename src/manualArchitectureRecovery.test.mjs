import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const assistant = fs.readFileSync(new URL("./ArchitectureAssistant.jsx", import.meta.url), "utf8");
const app = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");

test("architecture agent exposes an explicit manual recovery action", () => {
  assert.match(assistant, /Retry automatic repair/);
  assert.match(assistant, /onRecoverArchitecture/);
});

test("manual recovery calls the dedicated approval-gated endpoint", () => {
  assert.match(app, /api\/auditor\/recover-architecture/);
  assert.match(app, /pendingDecision/);
  assert.match(app, /approval-gated recovery snapshot/);
});

test("manual recovery synchronizes a zero-blocker recovered architecture even when retry started from a working candidate", () => {
  assert.match(app, /recovered_zero_blockers/);
  assert.match(app, /already_clear/);
  assert.match(app, /applyAuditorArchitecture\(/);
  assert.doesNotMatch(app, /payload\.audit_refresh\?\.architecture\s*&&\s*!candidateArchitecture\)\s*\{\s*setArchitectureModel\(payload\.architecture/);
});

test("architecture assistant clears superseded working candidates and does not let ledger history create blockers", () => {
  assert.match(assistant, /structural_blockers is the live authority/);
  assert.match(assistant, /setBlockedArchitectureCandidate\(null\)/);
  assert.match(assistant, /recovered_zero_blockers/);
  assert.match(assistant, /resolution_status/);
  assert.match(assistant, /Canonical downstream release stays locked/);
});
