export function elapsedSecondsSince(startedAt, now = Date.now()) {
  const start = Number(startedAt);
  const current = Number(now);
  if (!Number.isFinite(start) || start <= 0 || !Number.isFinite(current)) return 0;
  return Math.max(0, Math.floor((current - start) / 1000));
}

function eventElapsed(event, fallbackElapsed) {
  const supplied = Number(event?.elapsed);
  return Number.isFinite(supplied) && supplied > 0
    ? Math.floor(supplied)
    : Math.max(0, Math.floor(Number(fallbackElapsed) || 0));
}

/**
 * Merge streamed agent progress without leaving every stage at 00:00.
 *
 * The backend timestamp is preferred when present. Older endpoints that emit
 * zero/missing elapsed values are stamped at receipt time. Advancing to a new
 * stage also closes the previous active stage at the same elapsed timestamp.
 */
export function mergeGenerationProgress(current, incoming, startedAt, now = Date.now()) {
  if (!incoming || typeof incoming !== "object") return Array.isArray(current) ? current : [];
  const existing = Array.isArray(current) ? current : [];
  const fallbackElapsed = elapsedSecondsSince(startedAt, now);
  const normalized = {
    ...incoming,
    id: incoming.id || incoming.stage || incoming.message || `stage-${existing.length + 1}`,
    elapsed: eventElapsed(incoming, fallbackElapsed),
  };

  const next = existing
    .filter((item) => item?.id !== normalized.id)
    .map((item) => item?.status === "active"
      ? { ...item, status: "done", elapsed: Math.max(Number(item.elapsed) || 0, normalized.elapsed) }
      : item);
  next.push(normalized);
  return next;
}

export function displayedGenerationElapsed(event, index, count, overallElapsed) {
  const stored = Math.max(0, Math.floor(Number(event?.elapsed) || 0));
  const isLatestActive = index === count - 1 && event?.status === "active";
  return isLatestActive ? Math.max(stored, Math.floor(Number(overallElapsed) || 0)) : stored;
}
