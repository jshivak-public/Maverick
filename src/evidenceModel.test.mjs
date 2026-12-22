import assert from "node:assert/strict";
import test from "node:test";
import { normalizeEvidenceClaim, summarizeEvidenceClaims } from "./evidenceModel.js";

test("document support remains distinct from deterministic verification", () => {
  const claim = normalizeEvidenceClaim({
    id: "receiver_5v",
    claim: "Receiver supply supports 5 V input",
    source: { title: "Datasheet", document_hash: "abc", page: 3 },
    extraction: { method: "model_extracted" },
  });
  assert.equal(claim.authorityState, "document_supported");
});

test("exact normalized table values are deterministically checked", () => {
  const claim = normalizeEvidenceClaim({
    claim: "Receiver supply supports 5 V input",
    source: { title: "Datasheet", document_hash: "abc", page: 3 },
    verification: { method: "table_parse", status: "passed", normalized_value: 5, unit: "V" },
  });
  assert.equal(claim.authorityState, "deterministically_checked");
});

test("conflicts remain visible and unresolved", () => {
  const summary = summarizeEvidenceClaims([
    { id: "a", claim: "A" },
    { id: "b", claim: "B", conflicts: [{ description: "Source disagrees" }] },
    { id: "c", claim: "C", source: { document_hash: "c" }, verification: { method: "physical_test", status: "passed", test_id: "t1" } },
  ]);
  assert.equal(summary.counts.proposed, 1);
  assert.equal(summary.counts.conflicting_evidence, 1);
  assert.equal(summary.counts.test_verified, 1);
  assert.equal(summary.unresolved, 2);
});
