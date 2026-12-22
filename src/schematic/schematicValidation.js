import { apiFetch } from "../apiConfig.js";
import { compactSchematicStateForApi } from "./architectureToSchematic.js";
const asArray = (value) => (Array.isArray(value) ? value : []);

function normalizeIssue(issue, source) {
  const severity = String(issue?.severity || "verification");
  const subjectId = String(issue?.subjectId || issue?.subject_id || issue?.id || "schematic");
  const subjectType = String(issue?.subjectType || issue?.subject_type || "schematic");
  const message = String(issue?.message || "Review this schematic item.");
  const code = String(issue?.code || issue?.rule_id || issue?.id || "SCHEMATIC.REVIEW");
  return {
    ...issue,
    id: String(issue?.id || `${source}:${code}:${subjectId}`),
    code,
    severity,
    subjectId,
    subjectType,
    subjectLabel: String(issue?.subjectLabel || issue?.subject_label || subjectId || "Schematic"),
    message,
    source,
    dedupeKey: String(issue?.dedupeKey || `${source}:${code}:${subjectId}:${message}`),
  };
}

export function mergeSchematicValidationSummaries(architectureSummary, conversionSummary) {
  if (!architectureSummary && !conversionSummary) return null;
  const issues = [];
  const seen = new Set();
  [
    ...asArray(architectureSummary?.issues).map((issue) => normalizeIssue(issue, "architecture")),
    ...asArray(conversionSummary?.issues).map((issue) => normalizeIssue(issue, "schematic")),
  ].forEach((issue) => {
    if (seen.has(issue.dedupeKey)) return;
    seen.add(issue.dedupeKey);
    issues.push(issue);
  });

  const counts = {
    structural_blockers: issues.filter((issue) => issue.severity === "structural_blockers").length,
    verification: issues.filter((issue) => issue.severity === "verification").length,
    build_checks: issues.filter((issue) => issue.severity === "build_checks").length,
    advisory: issues.filter((issue) => issue.severity === "advisory").length,
    information: issues.filter((issue) => issue.severity === "information").length,
  };
  const status = counts.structural_blockers
    ? "needs_structural_fix"
    : counts.verification || counts.build_checks
      ? "needs_verification"
      : "structurally_complete";
  const description = counts.structural_blockers
    ? "Resolve the architecture or schematic topology blockers before treating this drawing as buildable."
    : conversionSummary?.description ||
      architectureSummary?.description ||
      "The schematic topology is structurally complete.";

  return {
    ...(architectureSummary || {}),
    status,
    description,
    counts,
    issues,
    priorities: issues.slice(0, 6),
    hiddenIssueCount: Math.max(0, issues.length - 6),
    conversionStats: conversionSummary?.stats || null,
    conversionSchemaVersion: conversionSummary?.schema_version || null,
  };
}

export function schematicValidationUnavailable(error) {
  const message = String(error?.message || error || "The validation service is unavailable.");
  return {
    status: "validation_unavailable",
    description: "The schematic remains editable, but its post-conversion validation could not be refreshed.",
    counts: { structural_blockers: 0, verification: 1, advisory: 0, information: 0 },
    issues: [
      {
        id: "SCHEMATIC.VALIDATION_UNAVAILABLE",
        code: "SCHEMATIC.VALIDATION_UNAVAILABLE",
        severity: "verification",
        subjectId: "schematic",
        subjectType: "schematic",
        subjectLabel: "Schematic validation",
        message,
        dedupeKey: `SCHEMATIC.VALIDATION_UNAVAILABLE:${message}`,
      },
    ],
  };
}

export async function requestSchematicValidation(url, schematicState, signal, requestId = "") {
  const compactState = compactSchematicStateForApi(schematicState || {});
  const response = await apiFetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    signal,
    body: JSON.stringify({
      request_id: requestId || `schematic_${Date.now()}`,
      log_wiring: true,
      schematic_state: compactState,
      source_graph: compactState?.sourceGraph || null,
    }),
  });
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    throw new Error(data?.error || data?.message || `Schematic validation failed (HTTP ${response.status}).`);
  }
  return data;
}
