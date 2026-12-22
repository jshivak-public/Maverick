import {
  GRID_SIZE,
  SENSOR_PIN_SPACING,
  PART_VERTICAL_NUDGE,
} from "./constants.js";

export function getSensorMetrics(component) {
  const pins = component.pins || [];

  const bodyX = 56;
  const bodyY = 48;
  const pinSpacing = SENSOR_PIN_SPACING;
  const bodyH = pinSpacing * (pins.length + 2);
  const pinStartY = bodyY + 24;
  const leftPinX1 = bodyX - 24;
  const leftPinX2 = bodyX;
  const viewW = 360;
  const viewH = bodyY + bodyH + 40;

  const longestLabel = Math.max(
    ...pins.map((p) => (p.label || "").length),
    8
  );

  const bodyW = Math.max(
    160,
    longestLabel * 10 + 80
  );

  return {
    pins,
    bodyX,
    bodyY,
    bodyW,
    bodyH,
    pinSpacing,
    pinStartY,
    leftPinX1,
    leftPinX2,
    viewW,
    viewH,
  };
}

export function getIcGeometry(part) {
  const sourcePins = part.pins?.length
    ? part.pins
    : Array.from({ length: part.pinCount || 8 }).map((_, index) => ({
        number: index + 1,
        label: `P${index + 1}`,
      }));

  const explicitLeft = sourcePins.filter((pin) => String(pin?.display_side || "").toLowerCase() === "left");
  const explicitRight = sourcePins.filter((pin) => String(pin?.display_side || "").toLowerCase() === "right");
  const unassigned = sourcePins.filter((pin) => {
    const side = String(pin?.display_side || "").toLowerCase();
    return side !== "left" && side !== "right";
  });

  // Preserve legacy behavior for ordinary symbols, while honoring converter-provided
  // pin sides so generated schematics face inputs left and outputs right.
  const leftPins = [...explicitLeft];
  const rightPins = [...explicitRight];
  unassigned.forEach((pin) => {
    if (leftPins.length <= rightPins.length) leftPins.push(pin);
    else rightPins.push(pin);
  });
  const pins = [...leftPins, ...rightPins];
  const leftCount = leftPins.length;
  const rightCount = rightPins.length;
  const rows = Math.max(leftCount, rightCount, 4);

  const spacing = GRID_SIZE * 2;
  const labelLength = (pin) => String(pin?.label || pin?.name || pin?.number || "").length;
  const longestLabel = Math.max(4, ...pins.map(labelLength));
  const longestLeftLabel = Math.max(0, ...leftPins.map(labelLength));
  const longestRightLabel = Math.max(0, ...rightPins.map(labelLength));
  const catalogWidth = part?.pinCatalogComplete || part?.pin_catalog_complete
    ? GRID_SIZE * 14
    : GRID_SIZE * 10;

  // Pin labels are rendered *inside* the IC body from opposite edges. Sizing from
  // only the single longest label allows two long labels on the same row to collide
  // in the middle (for example UART_RX_UNVERIFIED opposite DSHOT1-4). Reserve space
  // for the widest label on each side plus a visible center gutter. The upper bound
  // protects layout from pathological evidence strings without clipping normal names.
  const estimatedLabelWidth = (longestLeftLabel + longestRightLabel) * 7.5;
  const twoSidedLabelWidth = estimatedLabelWidth + GRID_SIZE * 6;
  const singleLabelWidth = longestLabel * 7.5 + GRID_SIZE * 4;
  const bodyW = Math.max(
    catalogWidth,
    Math.min(GRID_SIZE * 42, Math.max(twoSidedLabelWidth, singleLabelWidth)),
  );
  const pinLead = GRID_SIZE * 2;

  const firstPinY = -((rows - 1) * spacing) / 2;
  const lastPinY = firstPinY + (rows - 1) * spacing;

  const bodyX = 0;
  const bodyY = firstPinY - GRID_SIZE;
  const bodyH = lastPinY - firstPinY + GRID_SIZE * 2;

  const leftPinOuterX = -pinLead;
  const leftPinInnerX = bodyX;

  const rightPinInnerX = bodyX + bodyW;
  const rightPinOuterX = rightPinInnerX + pinLead;

  const labelX = bodyX + bodyW / 2;
  const refY = bodyY - GRID_SIZE * 2;
  const nameY = bodyY - GRID_SIZE;

  const minX = leftPinOuterX - GRID_SIZE;
  const maxX = rightPinOuterX + GRID_SIZE;
  const minY = refY - GRID_SIZE;
  const maxY = bodyY + bodyH + GRID_SIZE;

  return {
    pins,
    leftCount,
    rightCount,
    rows,
    spacing,
    bodyW,
    bodyX,
    bodyY,
    bodyH,
    leftPinOuterX,
    leftPinInnerX,
    rightPinInnerX,
    rightPinOuterX,
    firstPinY,
    labelX,
    refY,
    nameY,
    minX,
    minY,
    viewW: maxX - minX,
    viewH: maxY - minY,
  };
}

export function getPlacedPartY(part) {
  return part.y + PART_VERTICAL_NUDGE;
}