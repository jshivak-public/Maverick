export const EVIDENCE_AUTHORITY_STATES = Object.freeze([
  "proposed",
  "document_supported",
  "deterministically_checked",
  "simulation_verified",
  "test_verified",
  "requires_confirmation",
  "conflicting_evidence",
]);

export const EVIDENCE_STATE_META = Object.freeze({
  proposed: { label: "Proposed", tone: "neutral", rank: 1, description: "Model-generated or manually proposed; not yet supported by external evidence." },
  document_supported: { label: "Document-supported", tone: "info", rank: 2, description: "A source document supports the claim, but the value has not been independently checked." },
  deterministically_checked: { label: "Deterministically checked", tone: "good", rank: 3, description: "A parser, calculation, or rules engine checked an exact normalized value." },
  simulation_verified: { label: "Simulation-verified", tone: "good", rank: 4, description: "A recorded simulation supports the claim for the stated model and conditions." },
  test_verified: { label: "Test-verified", tone: "good", rank: 5, description: "A physical test or measurement supports the claim for the stated hardware revision." },
  requires_confirmation: { label: "Requires confirmation", tone: "warning", rank: 0, description: "The claim is incomplete, ambiguous, or awaiting a human decision." },
  conflicting_evidence: { label: "Conflicting evidence", tone: "danger", rank: -1, description: "Two or more sources disagree; the claim must not be treated as verified." },
});

function asList(value) {
  return Array.isArray(value) ? value : [];
}

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function clamp(value, fallback = 0) {
  const numeric = Number(value);
  return Number.isFinite(numeric) ? Math.max(0, Math.min(1, numeric)) : fallback;
}

function stateFor(record) {
  const explicit = String(record.authority_state || record.evidence_state || record.state || "").toLowerCase();
  if (EVIDENCE_AUTHORITY_STATES.includes(explicit)) return explicit;
  if (asList(record.conflicts).length) return "conflicting_evidence";
  const verification = asObject(record.verification);
  const method = String(verification.method || "").toLowerCase();
  const status = String(verification.status || "").toLowerCase();
  const passed = ["passed", "verified", "complete", "confirmed", "valid"].includes(status);
  if (["failed", "conflict", "contradicted", "invalid"].includes(status)) return "conflicting_evidence";
  if (passed && (verification.test_id || /test|measurement|physical|bench|flight/.test(method))) return "test_verified";
  if (passed && (verification.simulation_id || /simulation|spice|fea|cfd|digital_twin/.test(method))) return "simulation_verified";
  if (passed && /deterministic|table_parse|unit_normalization|rule_engine|calculation|exact_match/.test(method)) return "deterministically_checked";
  const source = asObject(record.source);
  if (source.document_hash || source.attachment_id || source.url || source.title) return "document_supported";
  if (record.requires_confirmation || asList(record.unresolved_fields).length) return "requires_confirmation";
  return "proposed";
}

export function normalizeEvidenceClaim(value, index = 0) {
  const record = asObject(value);
  const state = stateFor(record);
  const confidence = asObject(record.confidence);
  const score = clamp(confidence.score ?? record.confidence_score ?? (state === "test_verified" ? 0.98 : state === "simulation_verified" ? 0.92 : state === "deterministically_checked" ? 0.86 : state === "document_supported" ? 0.68 : state === "conflicting_evidence" ? 0.15 : 0.35));
  const source = asObject(record.source);
  const verification = asObject(record.verification);
  const extraction = asObject(record.extraction);
  return {
    ...record,
    id: String(record.id || record.evidence_id || `claim_${index + 1}`),
    claim: String(record.claim || record.statement || record.description || record.summary || record.title || `Evidence claim ${index + 1}`),
    authorityState: state,
    authorityLabel: EVIDENCE_STATE_META[state].label,
    confidenceScore: score,
    confidenceLevel: String(confidence.level || (score >= 0.85 ? "high" : score >= 0.6 ? "medium" : "low")),
    confidenceBasis: String(confidence.basis || record.confidence_basis || ""),
    source,
    verification,
    extraction,
    restrictions: asList(record.restrictions),
    conflicts: asList(record.conflicts),
    subjectIds: asList(record.subject_ids || record.component_ids),
    requirementIds: asList(record.requirement_ids),
  };
}

export function summarizeEvidenceClaims(values) {
  const claims = asList(values).map(normalizeEvidenceClaim);
  const counts = Object.fromEntries(EVIDENCE_AUTHORITY_STATES.map((state) => [state, 0]));
  claims.forEach((claim) => { counts[claim.authorityState] += 1; });
  return {
    claims,
    counts,
    total: claims.length,
    unresolved: counts.proposed + counts.requires_confirmation + counts.conflicting_evidence,
    verified: counts.deterministically_checked + counts.simulation_verified + counts.test_verified,
    documentSupported: counts.document_supported,
  };
}

export function evidenceSourceLabel(claim) {
  const source = asObject(claim?.source);
  const parts = [source.title || source.document, source.page ? `page ${source.page}` : "", source.section].filter(Boolean);
  return parts.join(" · ") || "No source recorded";
}

export function evidenceRestrictionLabel(claim) {
  const restrictions = asList(claim?.restrictions);
  if (!restrictions.length) return "No explicit scope restriction";
  return restrictions.map((item) => item.label || [item.type, item.value].filter(Boolean).join(": ")).filter(Boolean).join(" · ");
}
