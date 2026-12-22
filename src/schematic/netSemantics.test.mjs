import test from "node:test";
import assert from "node:assert/strict";
import { semanticNetCategory } from "./netSemantics.js";

test("semantic net classification prioritizes structured electrical metadata", () => {
  assert.equal(semanticNetCategory({ netClass: "GND", label: "Ground monitor" }), "ground");
  assert.equal(semanticNetCategory({ netClass: "RF", label: "Ground monitor link" }), "rf");
  assert.equal(semanticNetCategory({ netClass: "VBAT" }), "battery");
  assert.equal(semanticNetCategory({ netClass: "5V" }), "regulated_power");
  assert.equal(semanticNetCategory({ netClass: "UART" }), "communication");
  assert.equal(semanticNetCategory({ netClass: "ANALOG", label: "CAM_VIDEO" }), "video");
  assert.equal(semanticNetCategory({ netClass: "MOTOR_PHASE" }), "motor");
});
