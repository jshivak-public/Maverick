import assert from "node:assert/strict";
import test from "node:test";

import { buildArtifactManifest, stampGeneratedArtifact } from "./artifactRevision.js";

const architecture = {
  architecture_revision: 14,
  system_model: {
    project_id: "proj_demo",
    revision: 14,
    system_revision_id: "proj_demo:system_revision:14:bbbb",
    system_revisions: [
      { revision: 12, system_revision_id: "proj_demo:system_revision:12:aaaa" },
      { revision: 14, system_revision_id: "proj_demo:system_revision:14:bbbb" },
    ],
  },
};

test("artifact manifest preserves the exact system revision it was generated from", () => {
  const manifest = buildArtifactManifest({
    architecture,
    artifactType: "schematic",
    sourceRevision: 12,
    artifactRevisionId: "schematic-a1",
    createdAt: "2026-07-30T12:00:00Z",
    metadata: { generatorVersion: "schematic/v2", promptVersion: "prompt/v3" },
  });

  assert.equal(manifest.system_revision_id, "proj_demo:system_revision:12:aaaa");
  assert.equal(manifest.source_revision, 12);
  assert.equal(manifest.status, "stale");
  assert.equal(manifest.stale_against_system_revision_id, "proj_demo:system_revision:14:bbbb");
});

test("generated artifact embeds every required lineage field", () => {
  const manifest = buildArtifactManifest({
    architecture,
    artifactType: "software_workspace",
    sourceRevision: 14,
    artifactRevisionId: "firmware-a2",
    metadata: { modelProvider: "azure_openai", modelDeployment: "terra" },
  });
  const artifact = stampGeneratedArtifact({ files: [] }, manifest);

  for (const field of [
    "project_id", "system_revision_id", "artifact_revision_id", "artifact_type",
    "generator_version", "model_provider", "model_deployment", "prompt_version",
    "input_hash", "generation_status", "validation_status", "evidence_dependencies",
    "created_at", "superseded_by", "human_approval_status",
  ]) {
    assert.ok(Object.hasOwn(artifact, field), field);
    assert.ok(Object.hasOwn(artifact.artifact_manifest, field), `embedded ${field}`);
  }
  assert.equal(artifact.artifact_type, "firmware_workspace");
  assert.equal(artifact.artifact_status, "current");
});
