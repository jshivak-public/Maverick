import assert from "node:assert/strict";
import test from "node:test";

import {
  aiSchematicPlanToState,
  generatedPartPinTargets,
} from "./architectureToSchematic.js";
import { validateRenderedRoute } from "./routeIntegrity.js";

const pin = (number, label, aliases = []) => ({ number, label, name: label, function: label, aliases });

const plan = {
  title: "Quantity and safety route regression",
  parts: [
    {
      id: "controller",
      label: "Controller",
      symbol_type: "blank_ic",
      source_component_ids: ["controller"],
      pins: [pin("GND", "GND"), pin("PB6", "PB6"), pin("ESTOP", "ESTOP")],
    },
    {
      id: "sensor_1",
      label: "ToF 1",
      symbol_type: "blank_ic",
      source_component_ids: ["sensor_1"],
      // Quantity projection can temporarily retain an original numeric pin and
      // a same-label extension. The renderer must still map SCL by identity.
      pins: [pin("1", "VIN"), pin("2", "GND"), pin("4", "SCL"), pin("SCL", "SCL", ["scl_x4"])],
    },
    {
      id: "estop",
      label: "Dual-NC emergency stop",
      symbol_type: "blank_ic",
      source_component_ids: ["estop"],
      pins: [pin("1", "NC1_A"), pin("2", "NC1_B"), pin("3", "NC2_COM"), pin("4", "NC2_NO")],
    },
    {
      id: "watchdog",
      label: "Independent watchdog",
      symbol_type: "blank_ic",
      source_component_ids: ["watchdog"],
      pins: [pin("SAFE_COM", "SAFE_COM")],
    },
  ],
  nets: [
    {
      id: "i2c_scl",
      label: "I2C_SCL",
      net_class: "DATA",
      endpoints: [
        { part_id: "controller", pin: "PB6", pin_number: "PB6" },
        { part_id: "sensor_1", pin: "SCL", pin_number: "4" },
      ],
    },
    {
      id: "estop_status",
      label: "ESTOP_STATUS",
      net_class: "SIGNAL",
      endpoints: [
        { part_id: "estop", pin: "NC2_NO", pin_number: "4" },
        { part_id: "controller", pin: "ESTOP", pin_number: "ESTOP" },
      ],
    },
    {
      id: "estop_reference",
      label: "GND_COMMON",
      net_class: "GND",
      endpoints: [
        { part_id: "controller", pin: "GND", pin_number: "GND" },
        { part_id: "estop", pin: "NC2_COM", pin_number: "3" },
      ],
    },
    {
      id: "estop_series",
      label: "ESTOP_NC_SERIES",
      net_class: "POWER",
      endpoints: [
        { part_id: "estop", pin: "NC1_B", pin_number: "2" },
        { part_id: "watchdog", pin: "SAFE_COM", pin_number: "SAFE_COM" },
      ],
    },
  ],
};

const architecture = {
  title: plan.title,
  components: plan.parts.map((part) => ({ id: part.id, label: part.label, pins: part.pins.map((item) => item.label) })),
  connections: [],
  materials: [],
};

test("quantity-expanded labels and multi-contact safety pins render with valid anchors", () => {
  const state = aiSchematicPlanToState(plan, architecture);
  assert.deepEqual(state.conversionIssues, []);
  assert.deepEqual(state.renderedSemanticIssues, []);

  const pinTargets = state.schematicParts.flatMap(generatedPartPinTargets);
  const pinTargetById = new Map(pinTargets.map((target) => [String(target.id), target]));
  const issues = [];
  state.traces.forEach((trace) => {
    const rendered = (trace.points || []).map((point) => (
      point.pinId ? { ...point, ...(pinTargetById.get(String(point.pinId)) || { x: Number.NaN, y: Number.NaN }) } : point
    ));
    issues.push(...validateRenderedRoute(trace, rendered, pinTargetById).issues);
  });
  assert.deepEqual(issues, []);
});
