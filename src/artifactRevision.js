const asObject = (value) => (value && typeof value === "object" && !Array.isArray(value) ? value : {});

export const canonicalArtifactType = (artifactType) => (
  String(artifactType || "").trim() === "software_workspace"
    ? "firmware_workspace"
    : String(artifactType || "").trim()
);

export const canonicalSystemModel = (architecture) => {
  const source = asObject(architecture);
  return asObject(source.system_model || source.systemModel);
};

const exactSystemRevision = (systemModel, sourceRevision) => {
  const records = Array.isArray(systemModel.system_revisions) ? systemModel.system_revisions : [];
  return records.find((item) => Number(item?.revision || 0) === Number(sourceRevision || 0)) || null;
};

export function buildArtifactManifest({
  architecture,
  artifactType,
  sourceRevision,
  artifactRevisionId = "",
  createdAt = new Date().toISOString(),
  metadata = {},
} = {}) {
  const canonicalType = canonicalArtifactType(artifactType);
  const source = asObject(architecture);
  const systemModel = canonicalSystemModel(source);
  const currentRevision = Number(
    systemModel.revision || source.system_revision || source.architecture_revision || sourceRevision || 1,
  ) || 1;
  const resolvedSourceRevision = Number(sourceRevision || currentRevision) || currentRevision;
  const exactRevision = exactSystemRevision(systemModel, resolvedSourceRevision);
  const sourceSystemRevisionId = String(
    metadata.systemRevisionId
      || (resolvedSourceRevision === currentRevision ? systemModel.system_revision_id : exactRevision?.system_revision_id)
      || "",
  );
  const currentSystemRevisionId = String(systemModel.system_revision_id || "");
  const isCurrent = resolvedSourceRevision === currentRevision
    && (!currentSystemRevisionId || !sourceSystemRevisionId || currentSystemRevisionId === sourceSystemRevisionId);
  const generatorVersion = String(metadata.generatorVersion || `${canonicalType}-generator/ui`);
  const promptVersion = String(metadata.promptVersion || "unversioned");
  const revisionId = String(
    artifactRevisionId
      || metadata.artifactRevisionId
      || `ui:${canonicalType}:${resolvedSourceRevision}:${Date.now()}:${Math.random().toString(36).slice(2, 8)}`,
  );
  const generationStatus = String(metadata.generationStatus || "complete");
  const validationStatus = String(metadata.validationStatus || "valid");
  const status = isCurrent ? "current" : "stale";

  return {
    project_id: String(systemModel.project_id || source.project_id || "project"),
    system_revision_id: sourceSystemRevisionId,
    artifact_revision_id: revisionId,
    artifact_type: canonicalType,
    generator_version: generatorVersion,
    model_provider: String(metadata.modelProvider || ""),
    model_deployment: String(metadata.modelDeployment || ""),
    prompt_version: promptVersion,
    input_hash: String(
      metadata.inputHash
        || `ui:${sourceSystemRevisionId || resolvedSourceRevision}:${canonicalType}:${generatorVersion}:${promptVersion}`,
    ),
    generation_status: generationStatus,
    validation_status: validationStatus,
    evidence_dependencies: Array.isArray(metadata.evidenceDependencies)
      ? [...metadata.evidenceDependencies]
      : [],
    created_at: createdAt,
    superseded_by: "",
    human_approval_status: String(metadata.humanApprovalStatus || "approved"),
    artifact: canonicalType,
    source: "system_model",
    source_revision: resolvedSourceRevision,
    status,
    is_current: isCurrent,
    stale_against_system_revision_id: isCurrent ? "" : currentSystemRevisionId,
    target_revision: currentRevision,
    updated_at: createdAt,
  };
}

const MANIFEST_FIELDS = [
  "project_id",
  "system_revision_id",
  "artifact_revision_id",
  "artifact_type",
  "generator_version",
  "model_provider",
  "model_deployment",
  "prompt_version",
  "input_hash",
  "generation_status",
  "validation_status",
  "evidence_dependencies",
  "created_at",
  "superseded_by",
  "human_approval_status",
];

export function stampGeneratedArtifact(payload, manifest) {
  const artifact = { ...asObject(payload) };
  const source = asObject(manifest);
  const embedded = Object.fromEntries(MANIFEST_FIELDS.map((field) => [field, source[field]]));
  return {
    ...artifact,
    ...embedded,
    source_revision: Number(source.source_revision || 0),
    artifact_status: String(source.status || source.generation_status || ""),
    artifact_manifest: embedded,
  };
}
