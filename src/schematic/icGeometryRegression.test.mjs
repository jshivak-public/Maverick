import test from "node:test";
import assert from "node:assert/strict";
import { getIcGeometry } from "./geometry.js";

test("IC geometry reserves separate width for long left and right pin labels", () => {
  const geometry = getIcGeometry({
    type: "blank_ic",
    pins: [
      { number: "1", label: "UART_RX_UNVERIFIED", display_side: "left" },
      { number: "2", label: "UART_TX_UNVERIFIED", display_side: "left" },
      { number: "3", label: "DSHOT1-4_UNVERIFIED", display_side: "right" },
      { number: "4", label: "CAM_CONTROL_UNVERIFIED", display_side: "right" },
    ],
  });

  // Old geometry sized from only one longest label and allowed the two sides to
  // collide. Two-sided sizing should leave a substantial center gutter.
  assert.ok(geometry.bodyW >= 360, `expected wide IC body, got ${geometry.bodyW}`);
  assert.ok(geometry.viewW > geometry.bodyW);
});
