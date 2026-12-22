import assert from "node:assert/strict";
import test from "node:test";

import { buildArchitectureSchematicPrompt } from "./schematicPrompt.js";

test("architecture schematic prompt excludes airframes and standalone Remote ID from electrical roles", () => {
  const prompt = buildArchitectureSchematicPrompt({
    architecture: {
      title: "4S FPV quad",
      components: [
        { id: "battery", label: "4S LiPo flight battery", type: "Power Source", layer: "power" },
        { id: "fc", label: "F7 flight controller", type: "Controller", layer: "compute" },
        { id: "camera", label: "Analog FPV camera", type: "Sensor", layer: "sensor" },
        { id: "esc", label: "50A 4-in-1 ESC", type: "Driver", layer: "actuator" },
        { id: "buzzer", label: "Self-powered recovery buzzer", type: "Actuator", layer: "actuator" },
        {
          id: "remote_id",
          label: "Remote ID beacon",
          type: "Communication",
          layer: "communication",
          role: "Self-powered internal battery",
        },
        {
          id: "airframe",
          label: "5-inch carbon airframe",
          type: "Mechanical Structure",
          layer: "mechanical",
          role: "Supports motors, electronics, battery, and camera",
        },
        { id: "props", label: "CW propellers", type: "Mechanical Load", layer: "mechanical" },
      ],
    },
  });

  assert.match(prompt, /through 4S LiPo flight battery/);
  assert.match(prompt, /control subsystem containing F7 flight controller/);
  assert.match(prompt, /sensor and input interfaces for Analog FPV camera/);
  assert.match(prompt, /load paths for 50A 4-in-1 ESC, Self-powered recovery buzzer/);
  assert.doesNotMatch(prompt, /through[^.]*Remote ID beacon/);
  assert.doesNotMatch(prompt, /through[^.]*airframe/);
  assert.doesNotMatch(prompt, /interfaces for[^.]*airframe/);
  assert.doesNotMatch(prompt, /load paths for[^.]*propellers/);
});
