import test from "node:test";
import assert from "node:assert/strict";
import { classifyRepairScope } from "./repairScope.js";
const state = { schematicParts: [{ id: "cable", pins: [{ number: "POSITIVE" }] }, { id: "monitor", pins: [{ number: "POWER" }] }], traces: [{ netId: "POWER:1" }] };
test("existing connect_pins action is a schematic patch", () => { assert.equal(classifyRepairScope({ resolution_actions: [{ type: "connect_pins", fromPinId: "cable-pin-POSITIVE", toPinId: "monitor-pin-POWER", netId: "POWER:1" }] }, state).scope, "schematic_patch"); });
test("missing endpoint requires a bounded architecture patch", () => { assert.equal(classifyRepairScope({ resolution_actions: [{ type: "connect_pins", fromPinId: "cable-pin-POSITIVE", toPinId: "missing-pin-POWER", netId: "POWER:1" }] }, state).scope, "architecture_patch"); });
test("verification findings do not change structural repair scope", () => { assert.equal(classifyRepairScope({ pin_patches: [{ partId: "monitor", pinId: "monitor-pin-POWER", canonical_pin_id: "monitor-pin-POSITIVE" }], verification_issues: [{ code: "EVIDENCE.SUPPLY_COMPATIBILITY_UNVERIFIED" }] }, state).scope, "schematic_patch"); });
