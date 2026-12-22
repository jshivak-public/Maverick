import { summarizeEvidenceClaims } from "./evidenceModel.js";

function asList(value) {
  return Array.isArray(value) ? value : [];
}

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}


function firstString(...values) {
  for (const value of values) {
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return "";
}

function sentenceCase(value) {
  const text = String(value || "").replace(/\s+/g, " ").trim().replace(/[.;,:-]+$/, "");
  if (!text) return "";
  const bounded = text.length > 190 ? `${text.slice(0, 187).replace(/\s+\S*$/, "").trimEnd()}…` : text;
  return `${bounded.charAt(0).toUpperCase()}${bounded.slice(1)}${/[.!?…]$/.test(bounded) ? "" : "."}`;
}

function conciseProjectTitle(rawTitle, architecture = {}) {
  const explicit = firstString(
    architecture.product_name,
    architecture.productName,
    architecture.project_name,
    architecture.projectName,
    architecture.system_name,
    architecture.systemName,
    architecture.short_title,
    architecture.shortTitle,
  );
  if (explicit && explicit.length <= 72) return explicit;

  const title = String(rawTitle || architecture.title || "").replace(/\s+/g, " ").trim();
  if (!title) return "Untitled hardware project";
  if (title.length <= 72 && !/^user requested\b/i.test(title)) return title;

  const requested = title.match(/^user requested\s+([^;,]+)[;,]/i)?.[1]?.trim();
  const implementation = title.match(/implemented as (?:an?|the)\s+(.+)$/i)?.[1]?.trim() || "";
  const size = implementation.match(/\b\d+(?:\.\d+)?-inch\b/i)?.[0];
  const fpv = /\bfpv\b/i.test(implementation);
  const drone = /\b(drone|quadcopter|multirotor|ripper)\b/i.test(`${requested || ""} ${implementation}`);
  if (drone && (size || fpv)) {
    return [size, fpv ? "FPV" : "", "Drone"].filter(Boolean).join(" ");
  }
  if (requested) return requested.replace(/\b\w/g, (character) => character.toUpperCase()).slice(0, 72);

  const compact = title.split(/[;:]/)[0].trim();
  if (compact.length <= 72) return compact;
  return `${compact.slice(0, 69).trimEnd()}…`;
}

function projectDescription(rawDescription, rawTitle, architecture = {}) {
  const explicit = firstString(
    rawDescription,
    architecture.product_description,
    architecture.productDescription,
    architecture.project_summary,
    architecture.projectSummary,
    architecture.summary,
    architecture.description,
    architecture.intent_summary,
    architecture.intentSummary,
  );
  if (explicit && explicit !== rawTitle) return sentenceCase(explicit);

  const title = String(rawTitle || architecture.title || "").replace(/\s+/g, " ").trim();
  const implementation = title.match(/implemented as (?:an?|the)\s+(.+)$/i)?.[1]?.trim();
  if (implementation) {
    const cleaned = implementation
      .replace(/\bopen-field ripper\b/i, "drone optimized for open-field flight")
      .replace(/\bripper\b/i, "drone");
    return sentenceCase(cleaned);
  }
  return "Project description not defined.";
}

function humanize(value) {
  return String(value || "")
    .replaceAll("_", " ")
    .replace(/\b\w/g, (character) => character.toUpperCase());
}

function requirementText(requirement, index) {
  if (typeof requirement === "string") return requirement.trim();
  return String(
    requirement?.statement ||
      requirement?.requirement_statement ||
      requirement?.text ||
      requirement?.description ||
      requirement?.title ||
      requirement?.name ||
      `Requirement ${index + 1}`,
  ).trim();
}

function normalizeRequirement(requirement, index) {
  const source = asObject(requirement);
  const status = String(source.status || source.state || "accepted").toLowerCase();
  return {
    ...source,
    id: String(source.id || source.requirement_id || `requirement_${index + 1}`),
    text: requirementText(requirement, index),
    status,
    priority: String(source.priority || "").toLowerCase(),
    verificationMethod: String(source.verification_method || source.verificationMethod || ""),
    source: String(source.source || source.source_classification || ""),
    sourceState: String(source.source_state || source.sourceState || source.provenance || ""),
    inferred: Boolean(source.inferred || String(source.inference_kind || "").toLowerCase() === "implied"),
    inferenceReason: String(source.inference_reason || source.inferenceReason || ""),
    confidence: Number(source.confidence || 0),
    acceptanceCriteria: source.acceptance_criteria || source.acceptanceCriteria || null,
    revisionIntroduced: source.revision_introduced || source.revisionIntroduced || null,
  };
}

const CURRENT_ARTIFACT_STATUSES = new Set(["current", "synced", "verified", "accepted", "complete", "updated", "implemented", "applied", "recalculated", "regenerated", "accepted_unchanged", "unaffected"]);
const PREVIEW_ARTIFACT_STATUSES = new Set(["preview", "partial", "draft", "requires_review", "review_required", "blocked", "failed", "invalidated", "substitution_required", "unchanged_requires_acceptance", "unaffected_requires_acceptance"]);
const RECONCILABLE_PENDING_ARTIFACT_STATUSES = new Set(["not_generated", "stale", "out_of_date", "requires_review", "requires_regeneration", "invalidated", "substitution_required", "unchanged_requires_acceptance", "unaffected_requires_acceptance"]);

const ARTIFACT_MANIFEST_KEYS = {
  architecture: "electrical_architecture",
  schematic: "schematic",
  virtual_prototype: "virtual_prototype",
  software_workspace: "firmware_workspace",
};

function canonicalSystemModel(architecture) {
  return asObject(architecture?.system_model || architecture?.systemModel);
}

function artifactManifest(architecture, key) {
  const model = canonicalSystemModel(architecture);
  const manifests = asObject(model.artifact_manifests);
  return asObject(manifests[ARTIFACT_MANIFEST_KEYS[key] || key]);
}

function artifactStatus(architecture, key, fallback, evidence = {}) {
  const raw = asObject(asObject(architecture?.artifact_statuses)[key]);
  const manifest = artifactManifest(architecture, key);
  const hasCanonicalManifest = Object.keys(manifest).length > 0;
  const exists = Boolean(evidence.exists);
  const currentRevision = Number(evidence.currentRevision || canonicalSystemModel(architecture).revision || 0) || 0;
  const artifactRevision = Number(
    hasCanonicalManifest
      ? (manifest.source_revision || 0)
      : (evidence.sourceRevision
        || raw.source_revision
        || raw.sourceRevision
        || fallback.sourceRevision
        || 0),
  ) || 0;
  const reviewStatus = String(evidence.reviewStatus || manifest.validation_status || "").trim().toLowerCase();
  const persistedStatus = String(manifest.status || manifest.generation_status || raw.status || fallback.status || "not_generated").trim().toLowerCase();
  let status = persistedStatus;
  let reason = String(manifest.reason || raw.reason || raw.summary || fallback.reason || "");

  // Persisted queue markers can lag behind a newly committed artifact because
  // the physical artifact and the architecture snapshot are saved by separate
  // React state updates. When the artifact itself says it was committed against
  // the current revision, it is the stronger source of truth.
  if (exists && !hasCanonicalManifest && RECONCILABLE_PENDING_ARTIFACT_STATUSES.has(status)) {
    if (PREVIEW_ARTIFACT_STATUSES.has(reviewStatus) || evidence.previewOnly === true) {
      status = "requires_review";
      reason = reason || "A preview exists, but it has not been committed as the current artifact.";
    } else if (artifactRevision && currentRevision && artifactRevision < currentRevision) {
      status = "stale";
      reason = `Artifact revision ${artifactRevision} predates architecture revision ${currentRevision}.`;
    } else if (
      CURRENT_ARTIFACT_STATUSES.has(reviewStatus)
      || (status === "not_generated" && !reviewStatus)
    ) {
      status = "current";
      reason = fallback.reason || `Artifact is synchronized to architecture revision ${currentRevision || artifactRevision || 1}.`;
    }
  }

  // Do not report an artifact as current when its own revision metadata proves it
  // belongs to an older architecture revision. Explicit stale/review statuses are
  // otherwise preserved exactly as recorded by the change workflow.
  if (
    exists
    && CURRENT_ARTIFACT_STATUSES.has(status)
    && artifactRevision
    && currentRevision
    && artifactRevision < currentRevision
  ) {
    status = "stale";
    reason = `Artifact revision ${artifactRevision} predates architecture revision ${currentRevision}.`;
  }

  if (!exists && CURRENT_ARTIFACT_STATUSES.has(status) && key !== "architecture") {
    status = "not_generated";
    reason = fallback.reason || "Generate after the architecture is accepted.";
  }

  return {
    status,
    reason,
    sourceRevision: artifactRevision,
    systemRevisionId: String(manifest.system_revision_id || ""),
    artifactRevisionId: String(manifest.artifact_revision_id || ""),
  };
}

function artifactRevision(value) {
  const source = asObject(value);
  return Number(
    source.source_architecture_revision
      || source.architecture_source_revision
      || source.source_revision
      || source.sourceRevision
      || source.architectureRevision
      || source.metadata?.source_architecture_revision
      || source.metadata?.architecture_source_revision
      || 0,
  ) || 0;
}

function artifactReviewStatus(value) {
  const source = asObject(value);
  return String(
    source.review_status
      || source.reviewStatus
      || source.status
      || source.generation_status
      || source.generationStatus
      || "",
  ).trim().toLowerCase();
}

function issueCount(validationSummary) {
  const summary = asObject(validationSummary);
  const counts = asObject(summary.counts);
  const direct = Number(
    counts.structural_blockers ??
      counts.blockers ??
      summary.blocker_count ??
      summary.blockers,
  );
  if (Number.isFinite(direct)) return Math.max(0, direct);
  return asList(summary.issues).filter((issue) =>
    ["blocker", "blocking", "structural_blockers", "error"].includes(
      String(issue?.severity || "").toLowerCase(),
    ),
  ).length;
}

function hasArchitecture(architecture) {
  const canonical = canonicalSystemModel(architecture);
  return Boolean(
    architecture &&
      typeof architecture === "object" &&
      (asList(canonical.components).length ||
        asList(canonical.requirements).length ||
        asList(canonical.interfaces).length ||
        asList(architecture.components).length ||
        asList(architecture.requirements).length ||
        asList(architecture.interfaces).length ||
        architecture.title),
  );
}

export function projectHasMechanicalArtifact(value) {
  const source = asObject(value);
  const nested = [
    source,
    asObject(source.virtualPrototype),
    asObject(source.virtual_prototype),
    asObject(source.prototype),
    asObject(source.model),
    asObject(source.model?.virtual_prototype),
  ];
  return nested.some((candidate) => {
    if (asList(candidate.parts).length) return true;
    if (Number(candidate?.completeness?.rendered_part_count || 0) > 0) return true;
    const cad = asObject(candidate.cad_model || candidate.cadModel);
    return Boolean(
      asList(cad.features).length
      || asList(cad.operations).length
      || asList(cad.parameters).length
      || asList(cad.parts).length
      || asList(cad.nodes).length
    );
  });
}

export function shouldTreatAsProjectChange(text, mode = "auto") {
  if (mode === "change") return true;
  if (mode === "ask") return false;
  const value = String(text || "").trim().toLowerCase();
  if (!value) return false;
  return /\b(change|replace|swap|substitute|increase|decrease|reduce|remove|delete|add|modify|update|revise|fix|resolve|repair|implement|apply|connect|wire|complete|require|must|shall|needs? to|make it|instead of|no longer)\b/.test(value);
}

export function buildProjectChangeRequest(text, attachments = []) {
  const request = String(text || "").trim();
  const evidence = asList(attachments)
    .filter((attachment) => attachment?.attachment_id)
    .map((attachment) => {
      const filename = attachment.filename || "Uploaded PDF";
      const summary = String(attachment.summary || attachment.evidence_record?.summary || "Uploaded project evidence").trim();
      return `- ${filename}: ${summary.slice(0, 1800)}`;
    });
  if (!evidence.length) return request;
  return [
    request,
    "",
    "BEGIN_MAVERICK_UPLOADED_PROJECT_EVIDENCE",
    ...evidence,
    "END_MAVERICK_UPLOADED_PROJECT_EVIDENCE",
  ].join("\n");
}

export function summarizeProjectWorkspace({
  architecture = null,
  revision = 1,
  schematic = null,
  virtualPrototype = null,
  softwareWorkspace = null,
  schematicSyncStatus = "not_generated",
  validationSummary = null,
  title = "",
  description = "",
  updatedAt = 0,
} = {}) {
  const linked = hasArchitecture(architecture);
  const canonical = canonicalSystemModel(architecture);
  const requirements = asList(canonical.requirements?.length ? canonical.requirements : architecture?.requirements).map(normalizeRequirement);
  const acceptedRequirements = requirements.filter((item) => ["accepted", "implemented", "verified"].includes(item.status));
  const proposedRequirements = requirements.filter((item) => ["draft", "proposed", "conflicted", "needs_review"].includes(item.status));
  const blockers = issueCount(validationSummary);
  const sourceRevision = Number(canonical.revision || architecture?.system_revision || architecture?.architecture_revision || revision || 1) || 1;
  const changePropagationGraph = asObject(architecture?.change_propagation_graph || canonical.change_propagation_graph);
  const evidence = summarizeEvidenceClaims(canonical.evidence?.length ? canonical.evidence : architecture?.evidence);

  const schematicExists = Boolean(
    schematic &&
      typeof schematic === "object" &&
      (asList(schematic.schematicParts).length || asList(schematic.parts).length || asList(schematic.traces).length),
  );
  const prototypeArtifact = virtualPrototype
    || architecture?.virtualPrototype
    || architecture?.virtual_prototype
    || architecture?.model?.virtual_prototype
    || null;
  const prototypeExists = projectHasMechanicalArtifact(prototypeArtifact);
  const softwareArtifact = softwareWorkspace || null;
  const softwareExists = Boolean(
    softwareWorkspace &&
      typeof softwareWorkspace === "object" &&
      (Object.keys(asObject(softwareWorkspace.files)).length || asList(softwareWorkspace.bindings).length),
  );

  const artifacts = [
    {
      id: "architecture",
      label: "Architecture",
      section: "architecture",
      exists: linked,
      ...artifactStatus(architecture, "architecture", {
        status: linked ? "current" : "not_generated",
        reason: linked ? `Authoritative system revision ${sourceRevision}.` : "No accepted architecture yet.",
        sourceRevision,
      }, {
        exists: linked,
        currentRevision: sourceRevision,
        sourceRevision,
        reviewStatus: linked ? "current" : "",
      }),
    },
    {
      id: "schematic",
      label: "Schematic",
      section: "connections",
      exists: schematicExists,
      ...artifactStatus(architecture, "schematic", {
        status: schematicSyncStatus === "out_of_date" ? "stale" : schematicExists ? "current" : "not_generated",
        reason: schematicSyncStatus === "out_of_date"
          ? "Architecture changed; review a bounded schematic patch."
          : schematicExists
            ? "Editable schematic is linked to this project."
            : "Generate after the architecture is accepted.",
      }, {
        exists: schematicExists,
        currentRevision: sourceRevision,
        sourceRevision: artifactRevision(schematic),
        reviewStatus: schematicSyncStatus === "out_of_date" ? "stale" : artifactReviewStatus(schematic),
      }),
    },
    {
      id: "virtual_prototype",
      label: "Virtual Prototype",
      section: "virtual_prototype",
      exists: prototypeExists,
      ...artifactStatus(architecture, "virtual_prototype", {
        status: prototypeExists ? "current" : "not_generated",
        reason: prototypeExists ? "Assembly projection is available." : "Generate after the architecture is accepted.",
      }, {
        exists: prototypeExists,
        currentRevision: sourceRevision,
        sourceRevision: artifactRevision(prototypeArtifact),
        reviewStatus: artifactReviewStatus(prototypeArtifact),
        previewOnly: prototypeArtifact?.preview_only === true || prototypeArtifact?.previewOnly === true,
      }),
    },
    {
      id: "software_workspace",
      label: "Firmware",
      section: "software_workspace",
      exists: softwareExists,
      ...artifactStatus(architecture, "software_workspace", {
        status: softwareExists ? "current" : "not_generated",
        reason: softwareExists ? "Firmware workspace is linked to this project." : "Generate after the architecture is accepted.",
      }, {
        exists: softwareExists,
        currentRevision: sourceRevision,
        sourceRevision: artifactRevision(softwareArtifact),
        reviewStatus: artifactReviewStatus(softwareArtifact),
      }),
    },
  ];

  const attentionStatuses = new Set([
    "stale", "requires_review", "requires_regeneration", "blocked", "failed", "out_of_date",
    "invalidated", "substitution_required", "unchanged_requires_acceptance", "unaffected_requires_acceptance",
  ]);
  const attentionArtifacts = artifacts.filter((artifact) => attentionStatuses.has(artifact.status));
  const currentArtifacts = artifacts.filter((artifact) => ["current", "synced", "verified", "accepted", "complete", "updated"].includes(artifact.status));

  return {
    linked,
    title: conciseProjectTitle(title || architecture?.title, architecture || {}),
    description: projectDescription(description, title || architecture?.title, architecture || {}),
    updatedAt: Number(updatedAt || architecture?.updated_at || architecture?.updatedAt || 0) || 0,
    revision: sourceRevision,
    requirements,
    acceptedRequirementCount: acceptedRequirements.length,
    proposedRequirementCount: proposedRequirements.length,
    blockers,
    evidenceClaims: evidence.claims,
    evidenceSummary: evidence,
    artifacts,
    attentionArtifacts,
    currentArtifactCount: currentArtifacts.length,
    changePropagationGraph,
    propagationGraph: changePropagationGraph,
    propagationSummary: asObject(changePropagationGraph.summary),
    health: blockers > 0 ? "blocked" : attentionArtifacts.length ? "attention" : linked ? "healthy" : "unlinked",
  };
}

export function projectArtifactStatusLabel(status) {
  const normalized = String(status || "not_generated").toLowerCase();
  const labels = {
    current: "Current",
    synced: "Current",
    accepted: "Accepted",
    verified: "Verified",
    complete: "Complete",
    updated: "Current",
    stale: "Update available",
    out_of_date: "Update available",
    requires_review: "Review required",
    requires_regeneration: "Regenerate",
    unchanged_requires_acceptance: "Accept unchanged",
    unaffected_requires_acceptance: "Confirm unaffected",
    accepted_unchanged: "Accepted unchanged",
    unaffected: "Unaffected",
    recalculated: "Recalculated",
    regenerated: "Regenerated",
    applied: "Updated",
    invalidated: "Invalidated",
    substitution_required: "Substitution required",
    unresolved: "Unresolved",
    blocked: "Blocked",
    failed: "Failed",
    not_generated: "Not generated",
  };
  return labels[normalized] || humanize(normalized);
}
