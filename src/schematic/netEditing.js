const text = (value) => String(value ?? "").trim();

export const EDITABLE_NET_CLASSES = [
  "SIGNAL",
  "CONTROL",
  "UART",
  "I2C",
  "SPI",
  "ANALOG",
  "VIDEO",
  "RF",
  "MOTOR_PHASE",
  "POWER",
  "VBAT",
  "12V",
  "9V",
  "5V",
  "3V3",
  "GND",
];

function tracePatch(trace, patch) {
  if (Array.isArray(trace)) {
    const next = trace.map((point) => ({ ...point }));
    Object.assign(next, trace, patch);
    return next;
  }
  return { ...(trace || {}), ...patch };
}

export function collectNetRecords(traces = [], strapTraces = []) {
  const records = new Map();
  [...traces, ...strapTraces].forEach((trace) => {
    const netId = text(trace?.netId) || "UNASSIGNED";
    const current = records.get(netId) || {
      netId,
      label: text(trace?.label || trace?.netLabel) || netId,
      netClass: text(trace?.netClass) || "SIGNAL",
      protocol: text(trace?.protocol || trace?.bus || trace?.interface),
      netRole: text(trace?.netRole || trace?.role),
      count: 0,
    };
    current.count += 1;
    if (!current.label || current.label === current.netId) {
      current.label = text(trace?.label || trace?.netLabel) || current.netId;
    }
    if (!current.netClass || current.netClass === "SIGNAL") {
      current.netClass = text(trace?.netClass) || current.netClass || "SIGNAL";
    }
    records.set(netId, current);
  });
  return [...records.values()].sort((a, b) => a.netId.localeCompare(b.netId));
}

export function nextNetId(label, existingNetIds = [], netClass = "SIGNAL") {
  const base = text(label || netClass || "NET")
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "") || "NET";
  const existing = new Set(existingNetIds.map((value) => text(value).toUpperCase()));
  let index = 1;
  let candidate = `${base}:${index}`;
  while (existing.has(candidate.toUpperCase())) {
    index += 1;
    candidate = `${base}:${index}`;
  }
  return candidate;
}

export function assignTraceToNet(collection = [], traceIndex, net = {}) {
  if (!Number.isInteger(traceIndex) || traceIndex < 0 || traceIndex >= collection.length) return collection;
  const netId = text(net.netId);
  if (!netId) return collection;
  return collection.map((trace, index) => index === traceIndex
    ? tracePatch(trace, {
        netId,
        label: text(net.label) || netId,
        netClass: text(net.netClass) || text(trace?.netClass) || "SIGNAL",
        ...(text(net.protocol) ? { protocol: text(net.protocol) } : {}),
        ...(text(net.netRole) ? { netRole: text(net.netRole) } : {}),
      })
    : trace);
}

export function renameNet(traces = [], strapTraces = [], netId, label) {
  const targetId = text(netId);
  const nextLabel = text(label);
  if (!targetId || !nextLabel) return { traces, strapTraces };
  const update = (collection) => collection.map((trace) => (
    text(trace?.netId) === targetId
      ? tracePatch(trace, { label: nextLabel, netLabel: nextLabel })
      : trace
  ));
  return { traces: update(traces), strapTraces: update(strapTraces) };
}
