import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const app = readFileSync(new URL("../App.jsx", import.meta.url), "utf8");

test("schematic workspace exposes PCB readiness as a first-class non-routing gate", () => {
  assert.match(app, /PCBReadinessPanel/);
  assert.match(app, /id: "pcb_readiness", label: "PCB Readiness"/);
  assert.match(app, /buildPcbReadinessReport/);
  assert.match(app, /action: "resolve_pcb_readiness"/);
  assert.match(app, /onApproveBoardOutline/);
});
