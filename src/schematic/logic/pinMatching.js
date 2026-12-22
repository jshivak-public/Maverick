export const normalizePin = (value) =>
  String(value || "")
    .toUpperCase()
    .replace(/²/g, "2")
    .replace(/[^\w+]/g, "");

export const wirePurposeIncludes = (wire, words) => {
  const text = normalizePin(
    [
      wire.purpose,
      wire.sensor_pin,
      wire.target_pin,
      wire.reason_from_datasheet,
    ]
      .filter(Boolean)
      .join(" ")
  );

  return words.some((word) => text.includes(normalizePin(word)));
};

export const findTargetPinId = (wire) => {
  if (wire.target_pin_id) return wire.target_pin_id;

  const target = normalizePin(wire.target_pin || wire.to || "");

  if (target.includes("A4")) return "nano-right-23";
  if (target.includes("A5")) return "nano-right-24";
  if (target.includes("GND")) return "nano-right-29";
  if (target.includes("3V3") || target.includes("3V")) return "nano-right-17";
  if (target.includes("5V")) return "nano-right-27";
  if (target.includes("D2")) return "nano-left-5";
  if (target.includes("D10")) return "nano-left-13";
  if (target.includes("D11")) return "nano-left-14";
  if (target.includes("D12")) return "nano-left-15";
  if (target.includes("D13")) return "nano-right-16";

  return null;
};

export const findSensorPinId = (wire, getPinTargets, uploadedComponentId) => {
  if (wire.sensor_pin_id) return wire.sensor_pin_id;

  const pinNumber = String(wire.sensor_pin_number || "").trim();

  if (pinNumber) {
    const byNumber = getPinTargets().find(
      (pin) =>
        pin.component === uploadedComponentId &&
        String(pin.number) === pinNumber
    );

    if (byNumber) return byNumber.id;
  }

  const wanted = normalizePin(
    wire.sensor_pin ||
      wire.sensor_pin_name ||
      wire.from ||
      ""
  );

  if (!wanted) return null;

  return (
    getPinTargets().find((pin) => {
      if (pin.component !== uploadedComponentId) return false;

      const label = normalizePin(pin.label);
      const fn = normalizePin(pin.function || "");

      if (label === wanted) return true;
      if (fn === wanted) return true;

      if (wanted === "SDA") return label === "SDA" || label === "SDASDI";
      if (wanted === "SDI") return label === "SDI" || label === "SDASDI";
      if (wanted === "SCL") return label === "SCL" || label === "SCLSCLK";
      if (wanted === "SCLK") return label === "SCLK" || label === "SCLSCLK";

      if (wanted === "VDD" || wanted === "VCC" || wanted === "VIN") {
        return label === "VDD" || label === "VCC" || label === "VIN";
      }

      if (wanted === "GND" || wanted === "GROUND") {
        return label === "GND" || label === "GROUND";
      }

      if (wanted === "INT" || wanted === "IRQ") {
        return label === "INT" || label === "IRQ";
      }

      return false;
    })?.id || null
  );
};

export const findPartSensorPinId = (part, wire, getPinTargets) => {
  if (!part) return null;

  const allPins = getPinTargets().filter((pin) => pin.component === part.id);

  if (wire.sensor_pin_id) {
    const direct = allPins.find((pin) => pin.id === wire.sensor_pin_id);
    if (direct) return direct.id;
  }

  const pinNumber = String(wire.sensor_pin_number || "").trim();

  if (pinNumber) {
    const byNumber = allPins.find((pin) => String(pin.number) === pinNumber);
    if (byNumber) return byNumber.id;
  }

  const wanted = normalizePin(
    wire.sensor_pin ||
      wire.sensor_pin_name ||
      wire.from ||
      ""
  );

  if (!wanted) return null;

  return (
    allPins.find((pin) => {
      const label = normalizePin(pin.label);
      const fn = normalizePin(pin.function || "");

      if (label === wanted) return true;
      if (fn === wanted) return true;

      if (wanted === "SDA") return label === "SDA" || label === "SDASDI" || label === "SDI";
      if (wanted === "SDI") return label === "SDI" || label === "SDASDI" || label === "SDA";
      if (wanted === "SCL") return label === "SCL" || label === "SCLSCLK" || label === "SCLK";
      if (wanted === "SCLK") return label === "SCLK" || label === "SCLSCLK" || label === "SCL";

      if (wanted === "VDD" || wanted === "VCC" || wanted === "VIN") {
        return label === "VDD" || label === "VCC" || label === "VIN";
      }

      if (wanted === "GND" || wanted === "GROUND") {
        return label === "GND" || label === "GROUND" || label === "DGND" || label === "AGND";
      }

      if (wanted === "INT" || wanted === "IRQ") {
        return label === "INT" || label === "IRQ";
      }

      return false;
    })?.id || null
  );
};