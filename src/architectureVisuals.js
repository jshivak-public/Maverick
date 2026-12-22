const NORMALIZED_CLASS_ALIASES = new Map([
  ["ground", "ground"],
  ["return", "ground"],
  ["positive_power", "positive_power"],
  ["power", "positive_power"],
  ["resource", "positive_power"],
  ["regulated_resource", "positive_power"],
  ["raw_power", "high_voltage_power"],
  ["high_voltage", "high_voltage_power"],
  ["mains", "high_voltage_power"],
  ["i2c", "i2c"],
  ["spi", "spi"],
  ["uart", "uart"],
  ["serial", "uart"],
  ["can", "differential"],
  ["rs485", "differential"],
  ["rs_485", "differential"],
  ["differential", "differential"],
  ["analog", "analog"],
  ["pwm", "digital_control"],
  ["control", "digital_control"],
  ["signal", "digital_control"],
  ["data", "digital_control"],
  ["digital", "digital_control"],
  ["rf", "wireless"],
  ["wireless", "wireless"],
  ["mechanical", "mechanical"],
  ["spatial", "structural"],
  ["structural", "structural"],
  ["mounting", "structural"],
  ["fluid", "fluid"],
  ["air", "fluid"],
]);

export const CONNECTION_VISUALS = Object.freeze({
  ground: {
    label: "Ground / return",
    color: "#050505",
    glow: "rgba(226, 232, 240, 0.78)",
    dash: "",
    glyph: "GND",
  },
  positive_power: {
    label: "Positive power",
    color: "#ef4444",
    glow: "rgba(239, 68, 68, 0.28)",
    dash: "",
    glyph: "+V",
  },
  high_voltage_power: {
    label: "Raw / high-voltage power",
    color: "#991b1b",
    glow: "rgba(248, 113, 113, 0.3)",
    dash: "12 5",
    glyph: "HV",
  },
  i2c: {
    label: "I2C",
    color: "#3b82f6",
    glow: "rgba(59, 130, 246, 0.24)",
    dash: "",
    glyph: "I2C",
  },
  spi: {
    label: "SPI",
    color: "#22c55e",
    glow: "rgba(34, 197, 94, 0.24)",
    dash: "",
    glyph: "SPI",
  },
  uart: {
    label: "UART / serial",
    color: "#06b6d4",
    glow: "rgba(6, 182, 212, 0.24)",
    dash: "",
    glyph: "TX",
  },
  differential: {
    label: "CAN / RS-485",
    color: "#a855f7",
    glow: "rgba(168, 85, 247, 0.25)",
    dash: "",
    glyph: "±",
  },
  analog: {
    label: "Analog signal",
    color: "#eab308",
    glow: "rgba(234, 179, 8, 0.24)",
    dash: "",
    glyph: "A",
  },
  digital_control: {
    label: "Digital / control / PWM",
    color: "#f97316",
    glow: "rgba(249, 115, 22, 0.24)",
    dash: "",
    glyph: "D",
  },
  wireless: {
    label: "RF / wireless",
    color: "#ec4899",
    glow: "rgba(236, 72, 153, 0.24)",
    dash: "4 7",
    glyph: "RF",
  },
  mechanical: {
    label: "Mechanical",
    color: "#94a3b8",
    glow: "rgba(148, 163, 184, 0.18)",
    dash: "10 8",
    glyph: "M",
  },
  structural: {
    label: "Structural / mounting",
    color: "#64748b",
    glow: "rgba(100, 116, 139, 0.16)",
    dash: "2 7",
    glyph: "S",
  },
  fluid: {
    label: "Fluid / air",
    color: "#14b8a6",
    glow: "rgba(20, 184, 166, 0.22)",
    dash: "9 5",
    glyph: "F",
  },
  unknown: {
    label: "Unknown / unverified",
    color: "#94a3b8",
    glow: "rgba(148, 163, 184, 0.2)",
    dash: "3 7",
    glyph: "?",
  },
});

function normalizedToken(value) {
  return String(value || "")
    .trim()
    .toLowerCase()
    .replace(/[\s/.-]+/g, "_")
    .replace(/_+/g, "_");
}

function searchableEdgeText(edge) {
  return [
    edge?.connection_class,
    edge?.electrical_class,
    edge?.signal_class,
    edge?.edge_color_token,
    edge?.visual_role,
    edge?.protocol,
    edge?.wire_kind,
    edge?.kind,
    edge?.primary_kind,
    edge?.net_id,
    edge?.bus_id,
    edge?.net_name,
    edge?.wire_label,
    edge?.short_label,
    edge?.label,
    edge?.interface,
    edge?.description,
    edge?.wire,
    edge?.from_interface_id,
    edge?.to_interface_id,
    edge?.from_interface,
    edge?.to_interface,
    edge?.from_pin,
    edge?.to_pin,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

function specificGroundEvidenceText(edge) {
  return [
    edge?.net_id,
    edge?.netId,
    edge?.net_name,
    edge?.netName,
    edge?.wire_label,
    edge?.wireLabel,
    edge?.from_pin,
    edge?.fromPin,
    edge?.to_pin,
    edge?.toPin,
    edge?.source_pin,
    edge?.sourcePin,
    edge?.target_pin,
    edge?.targetPin,
    edge?.from_interface_id,
    edge?.fromInterfaceId,
    edge?.to_interface_id,
    edge?.toInterfaceId,
    edge?.from_interface,
    edge?.fromInterface,
    edge?.to_interface,
    edge?.toInterface,
    edge?.source_port?.pin,
    edge?.target_port?.pin,
    edge?.source_port?.interface_id,
    edge?.target_port?.interface_id,
    edge?.source_port?.interface_name,
    edge?.target_port?.interface_name,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

function hasSpecificGroundEvidence(edge) {
  return /\b(gnd|ground|0v|vss|power return|supply return)\b/.test(
    specificGroundEvidenceText(edge)
  );
}

/** Return the stable visual/electrical class used by layout and rendering. */
export function classifyConnection(edge = {}) {
  // Exact conductor, terminal, interface, and net evidence must beat a stale
  // generic connection_class such as "digital_control". The backend may carry
  // both a generic class and precise labels like GND, VBAT, UART, RF, or shaft.
  if (hasSpecificGroundEvidence(edge)) return "ground";

  const text = searchableEdgeText(edge).replace(/[_/.-]+/g, " ");

  // Physical/mechanical relationships are never electrical signal wires.
  if (/\b(structural|mount(?:ing)?|frame attachment|standoff|screw|bracket)\b/.test(text)) {
    return "structural";
  }
  if (/\b(mechanical|shaft|prop(?:eller)? hub|rotary|belt|gear|linkage|coupling)\b/.test(text)) {
    return "mechanical";
  }

  // Named buses and transports beat generic data/control classifications.
  if (/\b(rf|wireless|antenna|air link|radiated|elrs|expresslrs|bluetooth|wi-?fi|2\.4\s*ghz)\b/.test(text)) {
    return "wireless";
  }
  if (/\bi2c\b|\bsda\b|\bscl\b/.test(text)) return "i2c";
  if (/\bspi\b|\bmosi\b|\bmiso\b|\bsck\b|\bchip select\b|\bcs\b/.test(text)) return "spi";
  if (/\buart\b|\bserial\b|\btxd?\b|\brxd?\b|\bcrsf\b|\btelemetry\b/.test(text)) return "uart";
  if (/\bcan(?:h|l)?\b|\brs[ -]?485\b|\bdifferential\b/.test(text)) return "differential";
  if (/\banalog\b|\badc\b|\bdac\b|\baudio\b/.test(text)) return "analog";

  // Positive rails and ESC motor phases are electrical power. This check runs
  // before digital/control so a generic backend class cannot turn them orange.
  if (/\b(mains|high[ -]?voltage|raw power|hv)\b/.test(text)) return "high_voltage_power";
  if (
    /\b(vcc|vdd|vin|vbat|vbatt|bat\+|battery positive|positive power|power rail|supply rail|regulated rail|bec output|xt30 positive|xt60 positive)\b/.test(text) ||
    /\b\d+(?:\.\d+)?\s*v\b/.test(text) ||
    /\b(motor phase|three[ -]?phase|phase [abc]|esc motor output|motor power)\b/.test(text)
  ) {
    return "positive_power";
  }

  if (/\bfluid\b|\bair path\b|\bpneumatic\b|\bhydraulic\b/.test(text)) return "fluid";
  if (/\bpwm\b|\bdshot\b|\bcontrol\b|\bdigital\b|\bgpio\b|\bsignal\b|\bdata\b/.test(text)) {
    return "digital_control";
  }

  // Only use explicit normalized classes after checking stronger endpoint and
  // protocol evidence. This is intentionally the fallback, not the first rule.
  const explicit = [
    edge.connection_class,
    edge.semantic_connection_class,
    edge.electrical_class,
    edge.signal_class,
    edge.protocol,
    edge.edge_color_token,
    edge.visual_role,
    edge.wire_kind,
    edge.kind,
    edge.primary_kind,
  ]
    .map(normalizedToken)
    .filter(Boolean);

  for (const token of explicit) {
    if (NORMALIZED_CLASS_ALIASES.has(token)) return NORMALIZED_CLASS_ALIASES.get(token);
  }

  return "unknown";
}

export function connectionVisual(edgeOrClass) {
  const connectionClass =
    typeof edgeOrClass === "string" ? normalizedToken(edgeOrClass) : classifyConnection(edgeOrClass);
  return CONNECTION_VISUALS[connectionClass] || CONNECTION_VISUALS.unknown;
}

export function connectionClassLabel(edgeOrClass) {
  return connectionVisual(edgeOrClass).label;
}
