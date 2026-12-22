const text = (value) => String(value || "").trim();

export const SCHEMATIC_NET_CATEGORIES = [
  { id: "ground", label: "Ground", cssClass: "nano-net-ground" },
  { id: "battery", label: "Battery / high current", cssClass: "nano-net-battery" },
  { id: "regulated_power", label: "Regulated power", cssClass: "nano-net-regulated-power" },
  { id: "digital_control", label: "Digital / control", cssClass: "nano-net-digital-control" },
  { id: "communication", label: "Communication bus", cssClass: "nano-net-communication" },
  { id: "analog", label: "Analog", cssClass: "nano-net-analog" },
  { id: "motor", label: "Motor / high-current output", cssClass: "nano-net-motor" },
  { id: "video", label: "Video", cssClass: "nano-net-video" },
  { id: "rf", label: "RF / antenna", cssClass: "nano-net-rf" },
  { id: "unknown", label: "Unclassified", cssClass: "nano-net-unknown" },
];

const CATEGORY_BY_ID = new Map(SCHEMATIC_NET_CATEGORIES.map((entry) => [entry.id, entry]));

export function semanticNetCategory(trace = {}) {
  const netClass = text(trace.netClass).toUpperCase();
  const protocol = text(trace.protocol || trace.bus || trace.interface).toUpperCase();
  const role = text(trace.netRole || trace.role || trace.kind || trace.wireKind || trace.wire_kind).toUpperCase();
  const label = text(trace.label).toUpperCase();
  const normalizedLabel = label.replace(/[_\-]+/g, " ");
  const structured = `${netClass} ${protocol} ${role}`;
  const fallback = `${structured} ${label}`;

  if (trace.wirelessLink || trace.nonConductiveRelationship || trace.nonConductive) return "rf";
  if (netClass === "GND" || /\b(?:GROUND|RETURN|VSS|0V)\b/.test(structured)) return "ground";
  if (netClass === "MOTOR_PHASE" || /\b(?:MOTOR|PHASE|BLDC|ESC_OUTPUT)\b/.test(structured)) return "motor";
  if (/\b(?:VIDEO|CVBS)\b/.test(structured) || /\b(?:VIDEO|CVBS)\b/.test(normalizedLabel)) return "video";
  if (netClass === "RF" || /\b(?:RF|ANTENNA|MMCX|SMA|U_FL|ELRS)\b/.test(structured)) return "rf";
  if (/^(?:VBAT|VBUS)$/.test(netClass) || /\b(?:BATTERY|HIGH_CURRENT|RAW_POWER)\b/.test(structured)) return "battery";
  if (/^(?:POWER|VCC|VDD|VIN|VOUT|3V3|1V8|\d+(?:_\d+)?V)$/.test(netClass)) return "regulated_power";
  if (/\b(?:I2C|SPI|UART|CAN|USB|SMBUS|CRSF|SERIAL)\b/.test(structured)) return "communication";
  if (/\b(?:ANALOG|AUDIO|ADC|DAC)\b/.test(structured)) return "analog";
  if (/\b(?:CONTROL|DIGITAL|PWM|DSHOT|GPIO|SIGNAL)\b/.test(structured)) return "digital_control";

  // Names are only a final fallback. Structured net metadata above remains authoritative.
  if (/\b(?:VBAT|BAT\+|BATTERY)\b/.test(fallback)) return "battery";
  if (/\b(?:5V|9V|12V|3V3|VCC|VDD)\b/.test(fallback)) return "regulated_power";
  if (/\b(?:UART|I2C|SPI|CAN|CRSF)\b/.test(fallback)) return "communication";
  return "unknown";
}

export function semanticNetDescriptor(trace = {}) {
  const category = semanticNetCategory(trace);
  return CATEGORY_BY_ID.get(category) || CATEGORY_BY_ID.get("unknown");
}
