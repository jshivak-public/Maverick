const PREFIX = "maverick:schematic-generation-recovery:v2:";
const DEFAULT_MAX_AGE_MS = 12 * 60 * 60 * 1000;

function storageOrNull(storage) {
  if (storage) return storage;
  try {
    return typeof window !== "undefined" ? window.localStorage : null;
  } catch {
    return null;
  }
}

function keyFor(workspaceId) {
  return `${PREFIX}${String(workspaceId || "default")}`;
}

export function writeSchematicGenerationRecovery(record = {}, storage = null) {
  const target = storageOrNull(storage);
  if (!target) return false;
  const workspaceId = String(record.workspaceId || "default");
  const now = Date.now();
  const previous = readSchematicGenerationRecovery(workspaceId, target, { maxAgeMs: Number.MAX_SAFE_INTEGER }) || {};
  const value = {
    version: 2,
    workspaceId,
    architectureRevision: Number(record.architectureRevision ?? previous.architectureRevision ?? 0),
    systemRevisionId: String(record.systemRevisionId ?? previous.systemRevisionId ?? ""),
    architectureFingerprint: String(record.architectureFingerprint ?? previous.architectureFingerprint ?? ""),
    checkpointId: String(record.checkpointId ?? previous.checkpointId ?? ""),
    requestId: String(record.requestId ?? previous.requestId ?? ""),
    userRequest: String(record.userRequest ?? previous.userRequest ?? "Create a schematic from the current architecture").slice(0, 2000),
    startedAt: Number(record.startedAt ?? previous.startedAt ?? now),
    updatedAt: now,
    status: String(record.status ?? previous.status ?? "running"),
  };
  try {
    target.setItem(keyFor(workspaceId), JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

export function readSchematicGenerationRecovery(workspaceId, storage = null, { maxAgeMs = DEFAULT_MAX_AGE_MS } = {}) {
  const target = storageOrNull(storage);
  if (!target) return null;
  try {
    const raw = target.getItem(keyFor(workspaceId));
    if (!raw) return null;
    const value = JSON.parse(raw);
    if (!value || value.version !== 2) return null;
    const updatedAt = Number(value.updatedAt || value.startedAt || 0);
    if (!updatedAt || Date.now() - updatedAt > Math.max(60_000, Number(maxAgeMs || DEFAULT_MAX_AGE_MS))) {
      target.removeItem(keyFor(workspaceId));
      return null;
    }
    return value;
  } catch {
    return null;
  }
}

export function clearSchematicGenerationRecovery(workspaceId, storage = null) {
  const target = storageOrNull(storage);
  if (!target) return false;
  try {
    target.removeItem(keyFor(workspaceId));
    return true;
  } catch {
    return false;
  }
}

export function recoveryMatchesArchitecture(record, architecture = {}) {
  if (!record?.checkpointId) return false;
  const descriptor = typeof architecture === "object" && architecture !== null
    ? architecture
    : { architectureRevision: Number(architecture || 0) };
  const expectedSystem = String(descriptor.systemRevisionId || descriptor.system_revision_id || "");
  const recordedSystem = String(record.systemRevisionId || "");
  if (expectedSystem && recordedSystem) return expectedSystem === recordedSystem;
  const expectedRevision = Number(descriptor.architectureRevision || descriptor.architecture_revision || 0);
  const recordedRevision = Number(record.architectureRevision || 0);
  return Boolean(expectedRevision && recordedRevision && expectedRevision === recordedRevision);
}
