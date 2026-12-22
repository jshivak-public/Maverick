import assert from "node:assert/strict";
import test from "node:test";
import { assignTraceToNet, collectNetRecords, nextNetId, renameNet } from "./netEditing.js";

test("collectNetRecords merges traces sharing a stable net id", () => {
  const records = collectNetRecords([
    Object.assign([{ pinId: "a" }, { pinId: "b" }], { netId: "5V:1", label: "5V rail", netClass: "5V" }),
    Object.assign([{ pinId: "c" }, { pinId: "d" }], { netId: "5V:1", label: "5V rail", netClass: "5V" }),
  ]);
  assert.equal(records.length, 1);
  assert.equal(records[0].count, 2);
  assert.equal(records[0].label, "5V rail");
});

test("assignTraceToNet preserves point geometry while changing net metadata", () => {
  const trace = Object.assign([{ x: 1, y: 2 }, { x: 3, y: 4 }], { netId: "OLD:1", manual: true });
  const result = assignTraceToNet([trace], 0, { netId: "UART:1", label: "Console UART", netClass: "UART" });
  assert.deepEqual([...result[0]], [{ x: 1, y: 2 }, { x: 3, y: 4 }]);
  assert.equal(result[0].netId, "UART:1");
  assert.equal(result[0].label, "Console UART");
  assert.equal(result[0].manual, true);
});

test("renameNet updates every trace in the net without changing its stable id", () => {
  const first = Object.assign([{ pinId: "a" }, { pinId: "b" }], { netId: "I2C:1", label: "Old" });
  const second = Object.assign([{ pinId: "c" }, { pinId: "d" }], { netId: "I2C:1", label: "Old" });
  const other = Object.assign([{ pinId: "e" }, { pinId: "f" }], { netId: "GND:1", label: "Ground" });
  const result = renameNet([first, other], [second], "I2C:1", "Sensor bus");
  assert.equal(result.traces[0].label, "Sensor bus");
  assert.equal(result.strapTraces[0].label, "Sensor bus");
  assert.equal(result.traces[0].netId, "I2C:1");
  assert.equal(result.traces[1].label, "Ground");
});

test("nextNetId creates a collision-safe stable net id", () => {
  assert.equal(nextNetId("Sensor alert", ["SENSOR_ALERT:1", "SENSOR_ALERT:2"]), "SENSOR_ALERT:3");
});
