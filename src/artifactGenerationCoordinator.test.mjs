import test from "node:test";
import assert from "node:assert/strict";
import {
  artifactGenerationCoordinatorState,
  runArtifactGenerationExclusive,
} from "./artifactGenerationCoordinator.js";

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test("serializes artifact generation and preserves request order", async () => {
  const events = [];
  const first = runArtifactGenerationExclusive({ kind: "schematic" }, async () => {
    events.push("schematic:start");
    await delay(20);
    events.push("schematic:end");
    return "schematic";
  });
  const second = runArtifactGenerationExclusive({ kind: "virtual_prototype" }, async () => {
    events.push("prototype:start");
    events.push("prototype:end");
    return "prototype";
  });
  assert.equal(artifactGenerationCoordinatorState().activeKind, "schematic");
  assert.deepEqual(await Promise.all([first, second]), ["schematic", "prototype"]);
  assert.deepEqual(events, ["schematic:start", "schematic:end", "prototype:start", "prototype:end"]);
});

test("cancels a queued artifact without disturbing the active job", async () => {
  const controller = new AbortController();
  const first = runArtifactGenerationExclusive({ kind: "schematic" }, async () => {
    await delay(20);
    return "done";
  });
  const second = runArtifactGenerationExclusive({ kind: "virtual_prototype", signal: controller.signal }, async () => "unexpected");
  controller.abort();
  await assert.rejects(second, (error) => error?.name === "AbortError");
  assert.equal(await first, "done");
});
