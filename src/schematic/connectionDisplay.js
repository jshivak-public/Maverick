import { semanticNetCategory } from "./netSemantics.js";

const text = (value) => String(value || "").trim();

export const DEFAULT_CONNECTION_DISPLAY_MODES = Object.freeze({
  power: "labels",
  buses: "labels",
});

export function normalizeConnectionDisplayModes(value = {}) {
  const normalize = (candidate) => candidate === "direct" ? "direct" : "labels";
  return {
    power: normalize(value?.power),
    buses: normalize(value?.buses),
  };
}

export function connectionDisplayGroup(item = {}) {
  const category = semanticNetCategory(item);
  if (["ground", "battery", "regulated_power"].includes(category)) return "power";

  const haystack = [
    item?.netClass,
    item?.protocol,
    item?.bus,
    item?.interface,
    item?.label,
    item?.netId,
    item?.name,
  ].map(text).join(" ").toUpperCase();
  if (
    category === "communication" ||
    /\b(?:I2C|SPI|UART|CAN|RS485|SMBUS|CRSF|SERIAL|SDA|SCL|MOSI|MISO|SCK)\b/.test(haystack)
  ) return "buses";
  return "other";
}

export function shouldShowGeneratedNetLabel(item = {}, modes = DEFAULT_CONNECTION_DISPLAY_MODES) {
  const group = connectionDisplayGroup(item);
  if (group === "other") return true;
  return normalizeConnectionDisplayModes(modes)[group] !== "direct";
}

export function shouldRenderLogicalConnection(trace = {}, modes = DEFAULT_CONNECTION_DISPLAY_MODES) {
  const group = connectionDisplayGroup(trace);
  const normalized = normalizeConnectionDisplayModes(modes);
  if (trace?.directDisplayTrace) {
    return group !== "other" && normalized[group] === "direct";
  }
  if (trace?.directDisplaySuppressed) return false;
  if (!trace?.renderAsNetLabel) return true;
  if (group === "other") return false;
  return normalized[group] === "direct";
}

export function shouldRenderNetLabelStub(trace = {}, modes = DEFAULT_CONNECTION_DISPLAY_MODES) {
  if (!trace?.netLabelTrace && !trace?.directNetLabelStub) return true;
  return shouldShowGeneratedNetLabel(trace, modes);
}
