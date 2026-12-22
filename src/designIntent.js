const object = (value) => (
  value && typeof value === "object" && !Array.isArray(value) ? value : {}
);
const list = (value) => (Array.isArray(value) ? value : []);
const text = (value) => String(value ?? "").replace(/\s+/g, " ").trim();
const token = (value, fallback = "") => (
  text(value).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || fallback
);
const clone = (value) => {
  if (Array.isArray(value)) return value.map(clone);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, clone(item)]));
  }
  return value;
};
const uniqueStrings = (value) => [...new Set(list(value).map(text).filter(Boolean))];

export const DESIGN_INTENT_SCHEMA_VERSION = "1.0";

const REVISION_COLLECTIONS = [
  "explicit_requirements",
  "derived_obligations",
  "constraints",
  "prohibitions",
  "preferences",
  "assumptions",
  "unresolved_decisions",
  "architecture_decision_slots",
  "selected_decisions",
  "verification_obligations",
  "required_domain_roles",
  "source_traceability",
];

function clampConfidence(value) {
  if (value === null || value === undefined || value === "") return null;
  const numeric = Number(value);
  if (Number.isFinite(numeric)) return Math.max(0, Math.min(1, numeric));
  return text(value) || null;
}

function evidenceFields(record, migrated) {
  const evidence = Array.isArray(record.evidence)
    ? clone(record.evidence)
    : record.evidence === undefined || record.evidence === null || record.evidence === ""
      ? []
      : [clone(record.evidence)];
  const evidenceIds = uniqueStrings(record.evidence_ids || record.evidenceIds);
  return {
    evidence,
    evidence_ids: evidenceIds,
    evidence_state: migrated
      ? "migrated_unverified"
      : token(record.evidence_state || record.evidenceState, evidence.length || evidenceIds.length ? "provided_unverified" : "unverified"),
    confidence: clampConfidence(record.confidence),
    confidence_state: migrated
      ? "migrated_unverified"
      : token(record.confidence_state || record.confidenceState, "unverified"),
  };
}

function recordStatement(record) {
  return text(
    record.statement
      || record.description
      || record.requirement
      || record.title
      || record.label
      || record.text
      || record.name,
  );
}

function normalizeIntentRecord(raw, index, prefix, migrated, extra = {}) {
  const source = typeof raw === "string" ? { statement: raw } : object(raw);
  const statement = recordStatement(source) || `${prefix.replace(/_/g, " ")} ${index + 1}`;
  return {
    ...clone(source),
    id: text(source.id) || `${prefix}_${index + 1}`,
    statement,
    source_message_ids: uniqueStrings(source.source_message_ids || source.sourceMessageIds),
    source_state: migrated
      ? "migrated_unverified"
      : token(source.source_state || source.sourceState, "unverified"),
    ...evidenceFields(source, migrated),
    ...extra,
  };
}

function normalizeExplicitRequirement(raw, index, migrated) {
  const source = typeof raw === "string" ? { statement: raw } : object(raw);
  return normalizeIntentRecord(source, index, "explicit_requirement", migrated, {
    requirement_type: "explicit",
    priority: token(source.priority, "must"),
    status: token(source.status, migrated ? "requires_confirmation" : "accepted"),
  });
}

function normalizeDerivedObligation(raw, index, migrated) {
  const source = typeof raw === "string" ? { statement: raw } : object(raw);
  const parents = uniqueStrings(
    source.derived_from_requirement_ids
      || source.derivedFromRequirementIds
      || source.parent_requirement_ids
      || source.source_requirement_ids,
  );
  const status = token(source.status, migrated ? "requires_confirmation" : "assumed");
  return normalizeIntentRecord(source, index, "derived_obligation", migrated, {
    requirement_type: "derived",
    derived_from_requirement_ids: parents,
    reason: text(source.reason || source.inference_reason || source.rationale),
    status: ["accepted", "assumed", "requires_confirmation"].includes(status)
      ? status
      : "requires_confirmation",
  });
}

function normalizeDecisionSlot(raw, index, migrated) {
  const source = typeof raw === "string" ? { id: raw, capability_id: raw } : object(raw);
  const id = text(source.id || source.decision_slot_id) || `decision_slot_${index + 1}`;
  return {
    ...clone(source),
    id,
    capability_id: text(source.capability_id || source.capabilityId || source.requirement_id || id),
    required: source.required !== false,
    allowed_options: uniqueStrings(source.allowed_options || source.allowedOptions || source.options),
    selection_constraints: list(source.selection_constraints || source.selectionConstraints).map(clone),
    requires_user_confirmation: source.requires_user_confirmation === true || source.requiresUserConfirmation === true,
    requirement_ids: uniqueStrings(source.requirement_ids || source.satisfies_requirement_ids),
    obligation_ids: uniqueStrings(source.obligation_ids || source.satisfies_obligation_ids),
    source_message_ids: uniqueStrings(source.source_message_ids || source.sourceMessageIds),
    ...evidenceFields(source, migrated),
  };
}

function normalizeSelectedDecision(raw, index, migrated) {
  const source = typeof raw === "string" ? { selected_option: raw } : object(raw);
  return {
    ...clone(source),
    id: text(source.id) || `selected_decision_${index + 1}`,
    decision_type: token(source.decision_type || source.type, "derived_design_decision"),
    decision_slot_id: text(source.decision_slot_id || source.decisionSlotId || source.slot_id),
    selected_option: text(source.selected_option || source.selectedOption || source.selection || source.value),
    origin: token(source.origin, migrated ? "legacy_migration" : "architecture_pattern_selection"),
    rationale: text(source.rationale || source.reason),
    satisfies_requirement_ids: uniqueStrings(source.satisfies_requirement_ids || source.requirement_ids),
    satisfies_obligation_ids: uniqueStrings(source.satisfies_obligation_ids || source.obligation_ids),
    source_message_ids: uniqueStrings(source.source_message_ids || source.sourceMessageIds),
    ...evidenceFields(source, migrated),
  };
}

function normalizeTraceability(raw, index, migrated) {
  const source = object(raw);
  const fromId = text(source.from_id || source.source_id || source.from || source.source);
  const toId = text(source.to_id || source.target_id || source.to || source.target);
  return {
    ...clone(source),
    id: text(source.id) || `trace_${index + 1}`,
    from_id: fromId,
    to_id: toId,
    relationship: token(source.relationship || source.relationship_type || source.type || source.kind, "traces_to"),
    path: uniqueStrings(source.path || source.trace_path || [fromId, toId].filter(Boolean)),
    source_message_ids: uniqueStrings(source.source_message_ids || source.sourceMessageIds),
    ...evidenceFields(source, migrated),
  };
}

function normalizeRequiredRole(raw, index, migrated) {
  const source = typeof raw === "string" ? { role: raw } : object(raw);
  const role = token(source.role || source.id || source.name, `domain_role_${index + 1}`);
  return {
    ...clone(source),
    id: text(source.id) || role,
    role,
    required: source.required !== false,
    requirement_ids: uniqueStrings(source.requirement_ids),
    obligation_ids: uniqueStrings(source.obligation_ids),
    ...evidenceFields(source, migrated),
  };
}

function unwrapRevision(value) {
  const source = object(value);
  return object(
    source.design_intent_revision
      || source.designIntentRevision
      || source.committed_design_intent_revision
      || source.revision_candidate,
  );
}

function rawRevision(value) {
  const nested = unwrapRevision(value);
  return Object.keys(nested).length ? nested : object(value);
}

function requirementIsDerived(requirement) {
  const source = object(requirement);
  const kind = token(source.requirement_type || source.inference_kind || source.source_state || source.source);
  return source.inferred === true
    || uniqueStrings(source.derived_from_requirement_ids || source.parent_requirement_ids).length > 0
    || ["derived", "implied", "inferred", "assumption", "model_inferred", "inferred_from_user"].includes(kind);
}

function splitLegacyRequirements(requirements) {
  const explicit = [];
  const derived = [];
  list(requirements).forEach((item) => (requirementIsDerived(item) ? derived : explicit).push(item));
  return { explicit, derived };
}

function revisionReferenceComplete(raw) {
  return Boolean(
    text(raw.revision_id || raw.design_intent_revision_id)
      && text(raw.content_hash || raw.design_intent_content_hash)
      && text(raw.schema_version || raw.design_intent_schema_version),
  );
}

function isCanonicalServerRevision(raw) {
  return revisionReferenceComplete(raw)
    && text(raw.schema_version || raw.design_intent_schema_version) === DESIGN_INTENT_SCHEMA_VERSION
    && /^[a-f0-9]{64}$/i.test(text(raw.content_hash || raw.design_intent_content_hash))
    && Boolean(raw.coverage_report && typeof raw.coverage_report === "object")
    && REVISION_COLLECTIONS.every((field) => Array.isArray(raw[field]));
}

function canonicalInlineRevision(value) {
  const raw = rawRevision(value);
  const payload = {
    revision_id: raw.revision_id,
    project_id: raw.project_id,
    source_message_ids: raw.source_message_ids,
    ...Object.fromEntries(REVISION_COLLECTIONS.map((field) => [field, raw[field]])),
    schema_version: raw.schema_version,
    content_hash: raw.content_hash,
    coverage_report: raw.coverage_report,
  };
  return clone(Object.fromEntries(
    Object.entries(payload).filter(([, item]) => item !== undefined),
  ));
}

/** Normalize a committed server revision without inventing missing authority fields. */
export function normalizeDesignIntentRevision(value, options = {}) {
  const raw = rawRevision(value);
  const migrated = options.migrated === true
    || raw.migration?.source === "legacy_requirements"
    || token(raw.commit_status || raw.status).startsWith("migration_");
  const legacyRequirements = list(raw.requirements).length
    ? raw.requirements
    : list(raw.planning_contract?.requirements).length
      ? raw.planning_contract.requirements
      : raw.system_model?.requirements;
  const split = splitLegacyRequirements(legacyRequirements);
  const explicitRaw = list(raw.explicit_requirements).length ? raw.explicit_requirements : split.explicit;
  const derivedRaw = list(raw.derived_obligations).length ? raw.derived_obligations : split.derived;
  const schemaVersion = text(raw.schema_version || raw.design_intent_schema_version || options.schemaVersion);
  const revisionId = text(raw.revision_id || raw.design_intent_revision_id || options.revisionId);
  const contentHash = text(raw.content_hash || raw.design_intent_content_hash || options.contentHash);
  const explicitStatus = token(raw.commit_status || raw.revision_status || raw.status);
  const draftStatus = ["draft", "candidate", "proposed", "migration_candidate", "uncommitted"].includes(explicitStatus);
  const committed = raw.committed === true
    || raw.immutable === true
    || ["committed", "accepted", "current"].includes(explicitStatus)
    || (!migrated && revisionReferenceComplete({ revision_id: revisionId, content_hash: contentHash, schema_version: schemaVersion }) && !draftStatus);

  // A content-addressed server revision is already canonical. Do not run its
  // nested records through the legacy/UI projection normalizers: those add
  // convenience fields such as evidence_state and confidence=null, which can
  // change the server's canonical hash when the revision is sent inline on the
  // next request. Preserve the exact authority payload and add only transient
  // top-level UI flags.
  if (!migrated && isCanonicalServerRevision(raw)) {
    return {
      ...clone(raw),
      commit_status: committed ? "committed" : explicitStatus || "candidate",
      committed,
      immutable: committed && raw.immutable !== false,
    };
  }

  return {
    ...clone(raw),
    revision_id: revisionId,
    project_id: text(raw.project_id || options.projectId),
    source_message_ids: uniqueStrings(raw.source_message_ids || raw.sourceMessageIds || options.sourceMessageIds),
    explicit_requirements: explicitRaw.map((item, index) => normalizeExplicitRequirement(item, index, migrated)),
    derived_obligations: derivedRaw.map((item, index) => normalizeDerivedObligation(item, index, migrated)),
    constraints: list(raw.constraints).map((item, index) => normalizeIntentRecord(item, index, "constraint", migrated)),
    prohibitions: list(raw.prohibitions).map((item, index) => normalizeIntentRecord(item, index, "prohibition", migrated)),
    preferences: list(raw.preferences).map((item, index) => normalizeIntentRecord(item, index, "preference", migrated)),
    assumptions: list(raw.assumptions).map((item, index) => normalizeIntentRecord(item, index, "assumption", migrated)),
    unresolved_decisions: list(raw.unresolved_decisions || raw.open_decisions).map((item, index) => normalizeIntentRecord(item, index, "unresolved_decision", migrated)),
    architecture_decision_slots: list(raw.architecture_decision_slots || raw.decision_slots).map((item, index) => normalizeDecisionSlot(item, index, migrated)),
    selected_decisions: list(raw.selected_decisions || raw.architecture_decisions || raw.selected_architecture_decisions).map((item, index) => normalizeSelectedDecision(item, index, migrated)),
    verification_obligations: list(raw.verification_obligations || raw.verification_items).map((item, index) => normalizeIntentRecord(item, index, "verification_obligation", migrated)),
    required_domain_roles: list(raw.required_domain_roles || raw.domain_roles).map((item, index) => normalizeRequiredRole(item, index, migrated)),
    source_traceability: list(raw.source_traceability || raw.traceability).map((item, index) => normalizeTraceability(item, index, migrated)),
    schema_version: schemaVersion,
    content_hash: contentHash,
    commit_status: migrated ? "migration_candidate" : committed ? "committed" : explicitStatus || "candidate",
    committed,
    immutable: committed && raw.immutable !== false,
  };
}

function stableValue(value) {
  if (Array.isArray(value)) return value.map(stableValue);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.keys(value).sort().map((key) => [key, stableValue(value[key])]),
    );
  }
  return value;
}

function canonicalPayload(normalized, includeIdentity) {
  const payload = {
    revision_id: includeIdentity ? normalized.revision_id : undefined,
    project_id: normalized.project_id,
    source_message_ids: normalized.source_message_ids,
    ...Object.fromEntries(REVISION_COLLECTIONS.map((field) => [field, normalized[field]])),
    schema_version: normalized.schema_version,
  };
  return stableValue(Object.fromEntries(Object.entries(payload).filter(([, item]) => item !== undefined)));
}

/** Return the deterministic, transient-field-free revision payload used for comparison/export. */
export function stableDesignIntentPayload(value, { includeIdentity = true } = {}) {
  return canonicalPayload(normalizeDesignIntentRevision(value), includeIdentity);
}

export function stableDesignIntentString(value, options = {}) {
  return JSON.stringify(stableDesignIntentPayload(value, options));
}

function fnv1a32(value) {
  let hash = 0x811c9dc5;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}

function legacyRequirementsFrom(value) {
  if (Array.isArray(value)) return value;
  const source = object(value);
  return list(source.requirements).length
    ? source.requirements
    : list(source.derivedRequirements).length
      ? source.derivedRequirements
      : list(source.planning_contract?.requirements).length
        ? source.planning_contract.requirements
        : list(source.system_model?.requirements);
}

/** Build a deterministic, explicitly uncommitted candidate from legacy requirement records. */
export function migrateLegacyDesignIntent(value, options = {}) {
  const source = Array.isArray(value) ? {} : object(value);
  const requirements = legacyRequirementsFrom(value);
  const split = splitLegacyRequirements(requirements);
  const projectId = text(options.projectId || source.project_id || source.system_model?.project_id || "legacy_project");
  const candidate = normalizeDesignIntentRevision({
    project_id: projectId,
    source_message_ids: options.sourceMessageIds || source.source_message_ids || source.sourceMessageIds || [],
    explicit_requirements: split.explicit,
    derived_obligations: split.derived,
    constraints: source.constraints || [],
    prohibitions: source.prohibitions || [],
    preferences: source.preferences || [],
    assumptions: source.assumptions || [],
    unresolved_decisions: source.unresolved_decisions || source.open_decisions || [],
    architecture_decision_slots: source.architecture_decision_slots || source.decision_slots || [],
    selected_decisions: source.selected_decisions || source.architecture_decisions || [],
    verification_obligations: source.verification_obligations || source.verification_items || [],
    required_domain_roles: source.required_domain_roles || source.domain_roles || [],
    source_traceability: source.source_traceability || source.traceability || [],
    schema_version: text(options.schemaVersion || source.design_intent_schema_version || DESIGN_INTENT_SCHEMA_VERSION),
    commit_status: "migration_candidate",
    migration: {
      source: "legacy_requirements",
      evidence_state: "migrated_unverified",
      original_schema_version: source.schema_version ?? null,
    },
  }, { migrated: true, projectId });
  const digest = fnv1a32(JSON.stringify(canonicalPayload(candidate, false)));
  return {
    ...candidate,
    revision_id: text(options.revisionId) || `legacy:${token(projectId, "project")}:${digest}`,
    content_hash: text(options.contentHash) || `legacy-fnv1a32:${digest}`,
    committed: false,
    immutable: false,
    commit_status: "migration_candidate",
  };
}

export const migrateLegacyRequirements = migrateLegacyDesignIntent;

/** Extract only the immutable reference fields accepted by architecture generation. */
export function extractDesignIntentReference(value) {
  const source = object(value);
  const nested = object(
    source.design_intent_reference
      || source.designIntentReference
      || source.design_intent_revision_reference,
  );
  const revision = rawRevision(source);
  return {
    design_intent_revision_id: text(
      nested.design_intent_revision_id
        || nested.revision_id
        || source.design_intent_revision_id
        || revision.revision_id,
    ),
    design_intent_content_hash: text(
      nested.design_intent_content_hash
        || nested.content_hash
        || source.design_intent_content_hash
        || revision.content_hash,
    ),
    design_intent_schema_version: text(
      nested.design_intent_schema_version
        || nested.schema_version
        || source.design_intent_schema_version
        || revision.schema_version,
    ),
  };
}

export const designIntentRevisionReference = extractDesignIntentReference;

export function hasCompleteDesignIntentReference(value) {
  const reference = extractDesignIntentReference(value);
  return Boolean(
    reference.design_intent_revision_id
      && reference.design_intent_content_hash
      && reference.design_intent_schema_version,
  );
}

export const isCompleteDesignIntentReference = hasCompleteDesignIntentReference;

function referenceError(code, field, message, expected = "", actual = "") {
  return { code, field, message, expected, actual };
}

/** Strictly validate completeness, freshness, hash, schema, and committed authority. */
export function validateDesignIntentReference(value, currentRevision = null, { requireCommitted = true } = {}) {
  const actual = extractDesignIntentReference(value);
  const expected = currentRevision ? extractDesignIntentReference(currentRevision) : null;
  const errors = [];
  const required = [
    ["design_intent_revision_id", "DESIGN_INTENT_REVISION_ID_MISSING"],
    ["design_intent_content_hash", "DESIGN_INTENT_CONTENT_HASH_MISSING"],
    ["design_intent_schema_version", "DESIGN_INTENT_SCHEMA_VERSION_MISSING"],
  ];
  required.forEach(([field, code]) => {
    if (!actual[field]) errors.push(referenceError(code, field, `${field} is required.`));
  });

  if (expected && hasCompleteDesignIntentReference(expected) && hasCompleteDesignIntentReference(actual)) {
    if (actual.design_intent_revision_id !== expected.design_intent_revision_id) {
      errors.push(referenceError(
        "DESIGN_INTENT_REVISION_STALE",
        "design_intent_revision_id",
        "The architecture request references a stale design-intent revision.",
        expected.design_intent_revision_id,
        actual.design_intent_revision_id,
      ));
    }
    if (actual.design_intent_content_hash !== expected.design_intent_content_hash) {
      errors.push(referenceError(
        "DESIGN_INTENT_CONTENT_HASH_MISMATCH",
        "design_intent_content_hash",
        "The design-intent content hash does not match the committed revision.",
        expected.design_intent_content_hash,
        actual.design_intent_content_hash,
      ));
    }
    if (actual.design_intent_schema_version !== expected.design_intent_schema_version) {
      errors.push(referenceError(
        "DESIGN_INTENT_SCHEMA_VERSION_MISMATCH",
        "design_intent_schema_version",
        "The design-intent schema version does not match the committed revision.",
        expected.design_intent_schema_version,
        actual.design_intent_schema_version,
      ));
    }
  }

  if (currentRevision && requireCommitted) {
    const normalized = normalizeDesignIntentRevision(currentRevision);
    if (!normalized.committed || !normalized.immutable) {
      errors.push(referenceError(
        "DESIGN_INTENT_REVISION_UNCOMMITTED",
        "design_intent_revision_id",
        "Architecture generation requires an immutable committed design-intent revision.",
      ));
    }
  }

  return {
    ok: errors.length === 0,
    complete: hasCompleteDesignIntentReference(actual),
    stale: errors.some((item) => item.code === "DESIGN_INTENT_REVISION_STALE"),
    mismatched: errors.some((item) => item.code.includes("MISMATCH")),
    reference: actual,
    expected_reference: expected,
    errors,
  };
}

export function assertDesignIntentReference(value, currentRevision = null, options = {}) {
  const validation = validateDesignIntentReference(value, currentRevision, options);
  if (validation.ok) return validation.reference;
  const first = validation.errors[0];
  const error = new Error(first?.message || "Invalid design-intent revision reference.");
  error.code = first?.code || "DESIGN_INTENT_REFERENCE_INVALID";
  error.validation = validation;
  throw error;
}

/** Attach the exact committed reference without mutating the caller's request object. */
export function attachDesignIntentReference(request, revision, options = {}) {
  const reference = extractDesignIntentReference(revision);
  assertDesignIntentReference(reference, revision, { requireCommitted: options.requireCommitted !== false });
  const sourceRequest = object(request);
  const inlineRevision = sourceRequest.design_intent_revision
    ? canonicalInlineRevision(sourceRequest.design_intent_revision)
    : null;
  return {
    ...sourceRequest,
    ...(inlineRevision ? { design_intent_revision: inlineRevision } : {}),
    ...reference,
    design_intent_reference: { ...reference },
  };
}


/**
 * Commit design intent and, for pre-revision projects, explicitly ask the user
 * whether the listed legacy requirements should become authoritative.
 *
 * The backend intentionally refuses to auto-promote legacy records. This helper
 * closes the frontend loop by retrying exactly once with the ids the backend
 * returned after an explicit confirmation.
 */
export async function postDesignIntentExtractionWithLegacyReview({
  url,
  payload,
  signal,
  fetcher,
  confirmReview,
}) {
  if (typeof fetcher !== "function") throw new Error("A design-intent fetcher is required.");
  const confirmLegacy = typeof confirmReview === "function"
    ? confirmReview
    : (message) => (typeof globalThis?.confirm === "function" ? globalThis.confirm(message) : false);
  let requestPayload = { ...object(payload) };

  for (let attempt = 0; attempt < 2; attempt += 1) {
    const response = await fetcher(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(requestPayload),
      signal,
    });
    const responsePayload = await response.json().catch(() => ({}));
    const pendingIds = uniqueStrings(responsePayload?.pending_existing_requirement_ids);
    const pendingRecords = list(responsePayload?.pending_existing_requirements).filter((item) => item && typeof item === "object");
    const reviewRequired = response.status === 422
      && responsePayload?.error_code === "legacy_design_intent_review_required"
      && pendingIds.length > 0;

    if (!reviewRequired) return { response, payload: responsePayload };

    const statementById = new Map(pendingRecords.map((item) => [text(item.id), text(item.statement)]));
    const previewLines = pendingIds.slice(0, 6).map((id) => `• ${statementById.get(id) || id}`);
    if (pendingIds.length > previewLines.length) previewLines.push(`• …and ${pendingIds.length - previewLines.length} more`);
    const accepted = confirmLegacy(
      `This project has ${pendingIds.length} requirement${pendingIds.length === 1 ? "" : "s"} from before the new design-intent revision system:\n\n${previewLines.join("\n")}\n\nChoose OK only after reviewing these requirements and accepting them as the current baseline. Choose Cancel to leave the project unchanged.`,
      pendingIds,
      pendingRecords,
    );
    if (!accepted) {
      const error = new Error("Legacy project requirements were not accepted, so Maverick did not create a new authoritative design-intent revision.");
      error.code = "LEGACY_DESIGN_INTENT_REVIEW_DECLINED";
      error.pendingRequirementIds = pendingIds;
      throw error;
    }
    requestPayload = {
      ...requestPayload,
      accepted_existing_requirement_ids: pendingIds,
    };
  }

  throw new Error("Maverick could not complete the legacy requirement review.");
}
