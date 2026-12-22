export function generatedPrototypeHasParts(result) {
  return Array.isArray(result?.virtual_prototype?.parts) && result.virtual_prototype.parts.length > 0;
}

export function generatedPrototypeHasStructuralErrors(result) {
  return Array.isArray(result?.validation?.errors) && result.validation.errors.length > 0;
}

/**
 * Persist an approved generated artifact only when the backend explicitly says
 * it passed the commit gate. Architecture gaps may still produce an approved
 * partial artifact, but schema/geometry errors and failed runs remain rejected.
 */
export function shouldApplyGeneratedPrototype(result) {
  if (!generatedPrototypeHasParts(result)) return false;
  if (String(result?.status || "").toLowerCase() === "failed") return false;
  if (generatedPrototypeHasStructuralErrors(result)) return false;
  return result?.can_commit === true;
}

/**
 * A reviewed candidate should still reach the viewport when the backend marks
 * it as a structurally safe preview. This prevents a completed generation from
 * dropping the user back onto the untouched generation gate. Preview-only
 * results remain explicitly labeled in workspace generation metadata.
 */
export function shouldDisplayGeneratedPrototype(result) {
  if (!generatedPrototypeHasParts(result)) return false;
  if (String(result?.status || "").toLowerCase() === "failed") return false;
  // Physical validation errors block persistence, but a backend-approved preview is still
  // renderable and should remain visible for inspection and repair.
  return result?.can_commit === true || result?.can_preview === true;
}
