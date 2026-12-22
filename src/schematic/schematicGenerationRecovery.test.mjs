import assert from "node:assert/strict";
import test from "node:test";
import {
  clearSchematicGenerationRecovery,
  readSchematicGenerationRecovery,
  recoveryMatchesArchitecture,
  writeSchematicGenerationRecovery,
} from "./schematicGenerationRecovery.js";

function fakeStorage() {
  const values = new Map();
  return {
    setItem: (key, value) => values.set(key, value),
    getItem: (key) => values.get(key) ?? null,
    removeItem: (key) => values.delete(key),
  };
}

test("interrupted schematic generation resumes only from a server checkpoint bound to the same system revision", () => {
  const storage = fakeStorage();
  assert.equal(writeSchematicGenerationRecovery({
    workspaceId: "ws-1",
    architectureRevision: 7,
    systemRevisionId: "project:system_revision:7:abc",
    architectureFingerprint: "archfp:abc",
    checkpointId: "realization:ws-1:abc",
    requestId: "req-1",
    userRequest: "Create the schematic",
  }, storage), true);
  const record = readSchematicGenerationRecovery("ws-1", storage);
  assert.equal(record.requestId, "req-1");
  assert.equal(record.checkpointId, "realization:ws-1:abc");
  assert.equal(recoveryMatchesArchitecture(record, {
    architectureRevision: 7,
    systemRevisionId: "project:system_revision:7:abc",
  }), true);
  assert.equal(recoveryMatchesArchitecture(record, {
    architectureRevision: 7,
    systemRevisionId: "project:system_revision:7:different",
  }), false);
  assert.equal(clearSchematicGenerationRecovery("ws-1", storage), true);
  assert.equal(readSchematicGenerationRecovery("ws-1", storage), null);
});

test("revision-only recovery without a server checkpoint is never resumable", () => {
  assert.equal(recoveryMatchesArchitecture({
    architectureRevision: 7,
    checkpointId: "",
  }, { architectureRevision: 7 }), false);
});
