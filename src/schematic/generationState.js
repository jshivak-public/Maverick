export const SCHEMATIC_GENERATION_STATUSES = Object.freeze([
  "draft_projection",
  "electrical_realization",
  "parts_resolving",
  "pins_resolving",
  "support_synthesis",
  "wiring_partial",
  "electrically_blocked",
  "reviewing",
  "complete_reviewable",
]);

const STATUS_SET = new Set(SCHEMATIC_GENERATION_STATUSES);

export function normalizeSchematicGenerationStatus(value, fallback = "draft_projection") {
  const status = String(value || "").trim().toLowerCase().replaceAll("-", "_").replaceAll(" ", "_");
  return STATUS_SET.has(status) ? status : fallback;
}

export function schematicStatusLabel(value) {
  const status = normalizeSchematicGenerationStatus(value);
  return {
    draft_projection: "Resolving electrical implementation",
    electrical_realization: "Resolving electrical implementation",
    parts_resolving: "Resolving primary parts",
    pins_resolving: "Resolving physical terminals",
    support_synthesis: "Synthesizing support circuits",
    wiring_partial: "Building physical netlist",
    electrically_blocked: "Running electrical checks",
    reviewing: "Reviewing schematic",
    complete_reviewable: "Complete reviewable schematic",
  }[status];
}

function metric(value) {
  const source = value && typeof value === "object" ? value : {};
  return {
    completed: Math.max(0, Number(source.completed) || 0),
    total: Math.max(0, Number(source.total) || 0),
  };
}

function componentMetric(value) {
  const source = value && typeof value === "object" ? value : {};
  return {
    ...metric(source),
    component_ids: Array.isArray(source.component_ids) ? [...new Set(source.component_ids.map(String).filter(Boolean))] : [],
  };
}

function verificationCoverage(value, fallback = {}) {
  const source = value && typeof value === "object" ? value : {};
  const verified = Array.isArray(source.component_ids)
    ? [...new Set(source.component_ids.map(String).filter(Boolean))]
    : [];
  const unverified = Array.isArray(source.unverified_component_ids)
    ? [...new Set(source.unverified_component_ids.map(String).filter(Boolean))]
    : [];
  return {
    verified: Math.max(0, Number(source.verified ?? verified.length) || 0),
    total: Math.max(0, Number(source.total ?? fallback.total) || 0),
    component_ids: verified,
    unverified_component_ids: unverified,
  };
}

export function normalizeSchematicGenerationProgress(value = {}, fallbackStatus = "draft_projection") {
  const source = value && typeof value === "object" ? value : {};
  return {
    status: normalizeSchematicGenerationStatus(source.status, fallbackStatus),
    primary_parts: metric(source.primary_parts),
    identity_ready_components: componentMetric(source.identity_ready_components),
    schematic_ready_components: componentMetric(source.schematic_ready_components),
    bom_verified_components: componentMetric(source.bom_verified_components),
    physically_hydrated_components: componentMetric(source.physically_hydrated_components),
    verification_coverage: verificationCoverage(source.verification_coverage, source.primary_parts),
    pins_verified: metric(source.pins_verified),
    support_circuits: metric(source.support_circuits),
    electrical_gates: {
      ...metric(source.electrical_gates),
      applicable: Math.max(0, Number(source.electrical_gates?.applicable ?? source.electrical_gates?.total) || 0),
      pending: Math.max(0, Number(source.electrical_gates?.pending) || 0),
      declared: Math.max(0, Number(source.electrical_gates?.declared ?? source.electrical_gates?.total) || 0),
    },
    physical_netlist_authoritative: source.physical_netlist_authoritative === true,
    automatic_realization_stalled: source.automatic_realization_stalled === true,
    blockers: Math.max(0, Number(source.blocking_roots ?? source.blockers) || 0),
    blocking_roots: Math.max(0, Number(source.blocking_roots ?? source.blockers) || 0),
    automatic_actionable_root_count: Math.max(0, Number(source.automatic_actionable_root_count ?? source.blocking_roots ?? source.blockers) || 0),
    release_blocker_count: Math.max(0, Number(source.release_blocker_count) || 0),
    verification_blocker_count: Math.max(0, Number(source.verification_blocker_count) || 0),
    release_blockers: Array.isArray(source.release_blockers) ? source.release_blockers.map((item) => ({ ...item })) : [],
    verification_blockers: Array.isArray(source.verification_blockers) ? source.verification_blockers.map((item) => ({ ...item })) : [],
    pending_dependencies: Math.max(0, Number(source.pending_dependencies) || 0),
    verification: Math.max(0, Number(source.verification_items ?? source.verification) || 0),
    verification_items: Math.max(0, Number(source.verification_items ?? source.verification) || 0),
    advisories: Math.max(0, Number(source.advisories) || 0),
    maverick_continuing_automatically: source.maverick_continuing_automatically !== false,
  };
}


export function normalizeSchematicRootBlockers(value) {
  const items = Array.isArray(value) ? value : [];
  const seen = new Set();
  return items.filter((item) => {
    if (!item || typeof item !== "object") return false;
    const classification = token(item.classification || item.severity);
    const legacyBlocking = !item.classification && (item.blocking === true || ["blocker", "error", "structural_blocker", "structural_blockers"].includes(classification));
    const isRoot = classification === "blocker"
      ? item.is_root_cause_representative !== false
      : legacyBlocking;
    if (!isRoot) return false;
    const key = [
      item.root_cause_id || item.id || item.code || item.rule_id || "blocker",
      item.subject_id || item.part_id || item.net_id || "",
      item.dependency_root_id || "",
    ].join("|").toLowerCase();
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}


export function normalizeSchematicReleaseBlockers(value) {
  const items = Array.isArray(value) ? value : [];
  const seen = new Set();
  return items.filter((item) => {
    if (!item || typeof item !== "object") return false;
    const classification = token(item.classification || item.severity);
    const releaseBlocking = item.artifact_release_blocking === true
      || classification === "blocker"
      || item.verification_required === true;
    if (!releaseBlocking || item.is_root_cause_representative === false) return false;
    const key = [
      item.root_cause_id || item.id || item.code || item.rule_id || "release-blocker",
      item.subject_id || item.part_id || item.net_id || "",
      item.dependency_root_id || "",
    ].join("|").toLowerCase();
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function normalizeSchematicVerificationBlockers(value) {
  return normalizeSchematicReleaseBlockers(value).filter((item) => {
    const classification = token(item.classification || item.severity);
    return item.verification_required === true
      || ["verification", "verification_required", "warning"].includes(classification)
      || ["waiting_for_external_evidence", "verification_blocked"].includes(token(item.state));
  });
}

function progressMetricText(metricValue) {
  const value = metricValue && typeof metricValue === "object" ? metricValue : {};
  const completed = Math.max(0, Number(value.completed) || 0);
  const total = Math.max(0, Number(value.total) || 0);
  return total > 0 ? `${completed} / ${total}` : `${completed}`;
}

export function schematicRealizationPresentation(generationState = {}) {
  const status = normalizeSchematicGenerationStatus(
    generationState?.status || generationState?.progress?.status,
    "draft_projection",
  );
  const progress = normalizeSchematicGenerationProgress(generationState?.progress || {}, status);
  const working = generationState?.working === true;
  const stalled = working
    && progress.automatic_realization_stalled === true
    && status !== "complete_reviewable";
  const physicalNetlistAuthoritative = progress.physical_netlist_authoritative === true;
  const logicalDraft = working && !physicalNetlistAuthoritative;
  const primaryIncomplete = progress.primary_parts.total > 0
    && progress.primary_parts.completed < progress.primary_parts.total;
  const pinsWaitingOnParts = logicalDraft
    && primaryIncomplete
    && progress.pins_verified.completed === 0;
  const gatesPending = progress.electrical_gates.pending > 0
    || (!physicalNetlistAuthoritative && progress.electrical_gates.completed === 0);
  const rootBlockers = normalizeSchematicRootBlockers(generationState?.rootBlockers || []);
  const releaseBlockers = normalizeSchematicReleaseBlockers(
    generationState?.releaseBlockers || generationState?.release_blockers || progress.release_blockers || rootBlockers,
  );
  const verificationBlockers = normalizeSchematicVerificationBlockers(
    generationState?.verificationBlockers || generationState?.verification_blockers || progress.verification_blockers || releaseBlockers,
  );
  const viewMode = generationState?.artifactViewMode === "verified" ? "verified" : "working";
  const verifiedProjection = working && viewMode === "verified";
  const coverage = progress.verification_coverage;

  return {
    status,
    progress,
    working,
    stalled,
    physicalNetlistAuthoritative,
    logicalDraft,
    stageLabel: stalled ? "Automatic realization stalled" : schematicStatusLabel(status),
    viewMode,
    verifiedProjection,
    artifactLabel: !working && status === "complete_reviewable"
      ? "Canonical schematic"
      : verifiedProjection
        ? "Verified projection"
        : logicalDraft
          ? "Logical schematic draft"
          : "Working implementation candidate",
    artifactDetail: !working && status === "complete_reviewable"
      ? "Released physical-pin wiring passed Maverick's deterministic schematic gates."
      : verifiedProjection
        ? "Only implementation details with authoritative proof and verified physical-terminal readiness are treated as verified; blocked roles remain visible but masked."
        : logicalDraft
          ? "Connections shown represent design intent and are not yet verified physical-pin wiring."
          : "Best complete implementation candidate from currently available evidence. Unverified decisions remain visible and cannot be promoted to canonical release.",
    primaryPartsText: progressMetricText(progress.primary_parts),
    physicalTerminalsText: pinsWaitingOnParts ? "waiting on part evidence" : progressMetricText(progress.pins_verified),
    supportCircuitsText: progressMetricText(progress.support_circuits),
    electricalGatesText: gatesPending && progress.electrical_gates.total === 0
      ? "pending"
      : progressMetricText(progress.electrical_gates),
    blockingRoots: progress.blocking_roots,
    pendingDependencies: progress.pending_dependencies,
    verificationItems: progress.verification_items,
    advisories: progress.advisories,
    rootBlockers,
    releaseBlockers,
    verificationBlockers,
    releaseBlockerCount: Math.max(progress.release_blocker_count, releaseBlockers.length),
    verificationBlockerCount: Math.max(progress.verification_blocker_count, verificationBlockers.length),
    automaticActionableRootCount: progress.automatic_actionable_root_count,
    verificationCoverage: coverage,
    verificationCoverageText: coverage.total > 0 ? `${coverage.verified} / ${coverage.total}` : `${coverage.verified}`,
    continuationText: stalled
      ? "Automatic electrical realization did not converge."
      : progress.maverick_continuing_automatically !== false
        ? "Maverick is continuing automatically..."
        : "Automatic electrical realization is not currently advancing.",
  };
}

export function verifiedSchematicComponentIds(progressValue = {}) {
  const progress = normalizeSchematicGenerationProgress(progressValue || {});
  if (progress.verification_coverage.component_ids.length) {
    return new Set(progress.verification_coverage.component_ids);
  }
  const bom = new Set(progress.bom_verified_components.component_ids);
  const physical = new Set(progress.physically_hydrated_components.component_ids);
  return new Set([...bom].filter((componentId) => physical.has(componentId)));
}

export function projectSchematicPartForVerification(partValue, progressValue = {}) {
  const part = partValue && typeof partValue === "object" ? partValue : {};
  const verifiedIds = verifiedSchematicComponentIds(progressValue);
  const sourceIds = [
    ...(Array.isArray(part.sourceComponentIds) ? part.sourceComponentIds : []),
    ...(Array.isArray(part.source_component_ids) ? part.source_component_ids : []),
    part.sourceComponentId,
    part.source_component_id,
  ].filter((value) => value !== undefined && value !== null && String(value).trim()).map(String);
  const verificationStatus = token(part.verification_status || part.verificationStatus);
  const directlyVerified = ["document_supported", "deterministically_verified", "user_verified", "verified", "complete"].includes(verificationStatus);
  const verified = sourceIds.length
    ? sourceIds.every((componentId) => verifiedIds.has(componentId))
    : directlyVerified;
  if (verified) return { part: { ...part }, verified: true, masked: false, sourceComponentIds: sourceIds };
  const roleLabel = String(part.architectureType || part.topologyRole || part.ref || "Required component").trim();
  return {
    part: {
      ...part,
      label: `${roleLabel} — verification blocked`,
      name: `${roleLabel} — verification blocked`,
      verificationProjectionMasked: true,
    },
    verified: false,
    masked: true,
    sourceComponentIds: sourceIds,
  };
}

export function schematicReviewPresentation({
  generationState = {},
  schematicBlockerCount = 0,
  schematicVerificationCount = 0,
  safeAutomaticRepairCount = 0,
} = {}) {
  return {
    realization: schematicRealizationPresentation(generationState),
    candidate: {
      structuralErcBlockers: Math.max(0, Number(schematicBlockerCount) || 0),
      verificationItems: Math.max(0, Number(schematicVerificationCount) || 0),
      safeAutomaticRepairs: Math.max(0, Number(safeAutomaticRepairCount) || 0),
    },
  };
}


function stableValue(value) {
  if (Array.isArray(value)) return value.map(stableValue);
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(Object.keys(value).sort().map((key) => [key, stableValue(value[key])]));
}

function stableHash(value) {
  const text = JSON.stringify(stableValue(value));
  let hash = 2166136261;
  for (let index = 0; index < text.length; index += 1) {
    hash ^= text.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return `fnv1a32:${(hash >>> 0).toString(16).padStart(8, "0")}`;
}

function token(value) {
  return String(value || "").trim().toLowerCase().replaceAll("-", "_").replaceAll(" ", "_");
}

function electricalDesignFromState(state = {}) {
  return state?.canonicalArchitectureSource?.electrical_design
    || state?.canonicalArchitectureSource?.system_model?.electrical_design
    || {};
}

function renderedConnectivityForHash(state = {}) {
  return (Array.isArray(state?.traces) ? state.traces : [])
    .filter((trace) => trace && !trace.visualOnly && !trace.nonConductiveRelationship && !trace.wirelessLink)
    .map((trace) => ({
      net_id: String(trace?.netId || ""),
      endpoint_pin_ids: (Array.isArray(trace?.points) ? trace.points : [])
        .map((point) => String(point?.pinId || ""))
        .filter(Boolean)
        .sort(),
    }))
    .sort((a, b) => `${a.net_id}:${a.endpoint_pin_ids.join(",")}`.localeCompare(`${b.net_id}:${b.endpoint_pin_ids.join(",")}`));
}

export function buildSchematicGenerationReceipt(state = {}, generation = {}) {
  const design = electricalDesignFromState(state);
  const base = generation?.generation_receipt && typeof generation.generation_receipt === "object"
    ? generation.generation_receipt
    : {};
  const roles = (Array.isArray(design?.implementation_roles) ? design.implementation_roles : [])
    .filter((role) => role?.included_in_electrical_realization !== false && token(role?.implementation_class) !== "mechanical_only");
  const selected = (Array.isArray(design?.selected_parts) ? design.selected_parts : [])
    .filter((part) => String(part?.manufacturer || "").trim() && String(part?.mpn || "").trim());
  const selectedIds = new Set(selected.map((part) => String(part?.component_id || "")).filter(Boolean));
  const terminals = Array.isArray(design?.physical_terminals) ? design.physical_terminals : [];
  const verified = new Set(["document_supported", "deterministically_verified", "user_verified"]);
  const verifiedPinCount = terminals.filter((terminal) =>
    verified.has(token(terminal?.status)) && String(terminal?.physical_pin_number || terminal?.pad_number || "").trim()).length;
  const terminalSummary = design?.terminal_resolution_summary && typeof design.terminal_resolution_summary === "object"
    ? design.terminal_resolution_summary : {};
  const unresolvedPins = new Set([
    ...(Array.isArray(terminalSummary?.unresolved_endpoint_ids) ? terminalSummary.unresolved_endpoint_ids : []),
    ...(Array.isArray(terminalSummary?.decision_endpoint_ids) ? terminalSummary.decision_endpoint_ids : []),
  ].map(String).filter(Boolean));
  const support = design?.support_synthesis_summary && typeof design.support_synthesis_summary === "object"
    ? design.support_synthesis_summary : {};
  const findings = Array.isArray(design?.findings) ? design.findings : [];
  const findingClass = (finding) => token(finding?.classification || finding?.severity);
  const isLegacyBlocker = (finding) => !finding?.classification
    && (["blocker", "error", "structural_blocker", "structural_blockers"].includes(token(finding?.severity)) || finding?.blocking === true);
  const blockers = findings.filter((finding) => (
    (findingClass(finding) === "blocker" && finding?.is_root_cause_representative === true)
    || isLegacyBlocker(finding)
  ));
  const pendingDependencies = findings.filter((finding) => findingClass(finding) === "pending_dependency");
  const verification = findings.filter((finding) => ["verification", "verification_required", "warning"].includes(findingClass(finding)));
  const advisories = findings.filter((finding) => findingClass(finding) === "advisory");
  const canonicalNetlist = Array.isArray(state?.canonicalSemanticNetlist) ? state.canonicalSemanticNetlist : [];
  return {
    ...base,
    architecture_revision_id: String(base?.architecture_revision_id || design?.architecture_revision_id || state?.architectureSourceRevision || ""),
    electrical_revision_id: String(base?.electrical_revision_id || design?.electrical_design_revision_id || ""),
    selected_part_count: Number.isFinite(Number(base?.selected_part_count)) ? Number(base.selected_part_count) : selected.length,
    unresolved_part_count: Number.isFinite(Number(base?.unresolved_part_count)) ? Number(base.unresolved_part_count) : Math.max(0, roles.length - selectedIds.size),
    verified_pin_count: Number.isFinite(Number(base?.verified_pin_count)) ? Number(base.verified_pin_count) : verifiedPinCount,
    unresolved_pin_count: Number.isFinite(Number(base?.unresolved_pin_count)) ? Number(base.unresolved_pin_count) : unresolvedPins.size,
    support_obligations: base?.support_obligations || {
      required: Number(support?.required_support_component_count || 0),
      unresolved: new Set([
        ...(Array.isArray(support?.unresolved_component_ids) ? support.unresolved_component_ids : []),
        ...(Array.isArray(support?.provisional_component_ids) ? support.provisional_component_ids : []),
      ].map(String).filter(Boolean)).size,
    },
    calculation_summary: base?.calculation_summary || design?.electrical_analysis_summary || {},
    // Electrical Realization exposes causal roots separately from downstream
    // checks that are waiting on those prerequisites. Legacy receipts continue
    // to work, but dependency-aware revisions never inflate blocker totals.
    deterministic_blockers: blockers,
    pending_dependencies: pendingDependencies,
    verification_items: verification,
    advisories,
    review_status: String(generation?.review_status || base?.review_status || "approved"),
    netlist_hash: String(base?.netlist_hash || stableHash(canonicalNetlist)),
    render_hash: stableHash(renderedConnectivityForHash(state)),
    release_status: String(generation?.release_status || "released"),
  };
}

export function isCanonicalSchematicState(state) {
  if (!state || typeof state !== "object") return false;
  return state.schematicCanonical === true
    && state.workingSchematicCandidate !== true
    && normalizeSchematicGenerationStatus(state.schematicGenerationStatus, "complete_reviewable") === "complete_reviewable";
}

function canonicalStateWithReceipt(state) {
  if (!state || typeof state !== "object") return state;
  if (state.generationReceipt && typeof state.generationReceipt === "object") return state;
  return {
    ...state,
    generationReceipt: buildSchematicGenerationReceipt(state, {
      review_status: "legacy_release",
      release_status: "released",
    }),
  };
}

export function canonicalSchematicStateFromConnections(connections) {
  if (!connections || typeof connections !== "object") return null;
  if (isCanonicalSchematicState(connections.canonicalState)) return canonicalStateWithReceipt(connections.canonicalState);
  const state = connections.state;
  if (!state || typeof state !== "object") return null;
  if (isCanonicalSchematicState(state)) return canonicalStateWithReceipt(state);
  // Backward compatibility for schematics committed before progressive candidate
  // metadata existed. Explicit working-candidate markers always win.
  if (state.workingSchematicCandidate === true || state.schematicCanonical === false) return null;
  const hasContent = Boolean(
    state.generatedFromArchitecture
      || (Array.isArray(state.schematicParts) && state.schematicParts.length)
      || (Array.isArray(state.traces) && state.traces.length),
  );
  if (!hasContent) return null;
  // A persisted schematic that predates explicit candidate/canonical markers was
  // already the released workspace artifact. Normalize that prior release once
  // on hydration so a new failed candidate cannot erase or bypass it.
  const normalized = {
    ...state,
    workingSchematicCandidate: false,
    schematicCanonical: true,
    schematicGenerationStatus: "complete_reviewable",
    schematicGenerationProgress: {
      ...normalizeSchematicGenerationProgress(state.schematicGenerationProgress || {}, "complete_reviewable"),
      status: "complete_reviewable",
      maverick_continuing_automatically: false,
    },
  };
  return canonicalStateWithReceipt(normalized);
}

export function stampWorkingSchematicCandidate(state, generation = {}) {
  const status = normalizeSchematicGenerationStatus(generation.status || generation.progress?.status, "draft_projection");
  return {
    ...(state || {}),
    workingSchematicCandidate: true,
    schematicCanonical: false,
    schematicGenerationStatus: status,
    schematicGenerationProgress: normalizeSchematicGenerationProgress(generation.progress, status),
    generationReceipt: generation?.generation_receipt ? { ...generation.generation_receipt, release_status: "working_candidate" } : state?.generationReceipt,
    candidateUpdatedAt: Date.now(),
    candidateMessage: String(generation.message || ""),
  };
}

export function stampCanonicalSchematic(state, generation = {}) {
  const progress = normalizeSchematicGenerationProgress(generation.progress, "complete_reviewable");
  const next = {
    ...(state || {}),
    workingSchematicCandidate: false,
    schematicCanonical: true,
    schematicGenerationStatus: "complete_reviewable",
    schematicGenerationProgress: { ...progress, status: "complete_reviewable", maverick_continuing_automatically: false },
    canonicalReleasedAt: Date.now(),
    candidateMessage: String(generation.message || ""),
  };
  return { ...next, generationReceipt: buildSchematicGenerationReceipt(next, generation) };
}

export function downstreamCanonicalSchematic(visibleState, canonicalState) {
  if (isCanonicalSchematicState(canonicalState)) return canonicalState;
  if (isCanonicalSchematicState(visibleState)) return visibleState;
  return null;
}
