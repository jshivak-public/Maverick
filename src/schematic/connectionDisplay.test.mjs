import test from "node:test";
import assert from "node:assert/strict";
import {
  connectionDisplayGroup,
  normalizeConnectionDisplayModes,
  shouldRenderLogicalConnection,
  shouldRenderNetLabelStub,
  shouldShowGeneratedNetLabel,
} from "./connectionDisplay.js";

test("connection display modes independently control power rails and buses", () => {
  const power = { netClass: "GND", renderAsNetLabel: true };
  const bus = { netClass: "I2C", label: "I2C bus", renderAsNetLabel: true };
  assert.equal(connectionDisplayGroup(power), "power");
  assert.equal(connectionDisplayGroup(bus), "buses");

  const modes = normalizeConnectionDisplayModes({ power: "direct", buses: "labels" });
  assert.equal(shouldRenderLogicalConnection(power, modes), true);
  assert.equal(shouldShowGeneratedNetLabel(power, modes), false);
  assert.equal(shouldRenderLogicalConnection(bus, modes), false);
  assert.equal(shouldRenderNetLabelStub({ ...bus, netLabelTrace: true }, modes), true);
});

test("all-direct mode hides generated probes and restores canonical long traces", () => {
  const modes = { power: "direct", buses: "direct" };
  for (const trace of [
    { netClass: "5V", renderAsNetLabel: true },
    { netClass: "UART", label: "UART_LINK", renderAsNetLabel: true },
  ]) {
    assert.equal(shouldRenderLogicalConnection(trace, modes), true);
    assert.equal(shouldRenderNetLabelStub({ ...trace, netLabelTrace: true }, modes), false);
  }
});

test("direct projection traces replace rather than merely hide generated labels", () => {
  const direct = { netClass: "5V", directDisplayTrace: true, renderAsNetLabel: true };
  const suppressedLogical = { netClass: "5V", directDisplaySuppressed: true, renderAsNetLabel: true };
  assert.equal(shouldRenderLogicalConnection(direct, { power: "labels", buses: "labels" }), false);
  assert.equal(shouldRenderLogicalConnection(direct, { power: "direct", buses: "labels" }), true);
  assert.equal(shouldRenderLogicalConnection(suppressedLogical, { power: "direct", buses: "direct" }), false);
});
