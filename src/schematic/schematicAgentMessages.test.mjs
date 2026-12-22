import assert from "node:assert/strict";
import test from "node:test";

import { formatSchematicAgentClarification, shouldGenerateSchematicFromArchitecture } from "./schematicAgentMessages.js";

test("clarification preserves exact backend reason and targeted questions", () => {
  const message = formatSchematicAgentClarification({
    program: {
      command_type: "clarification_required",
      message: "The L298N motor-supply pin could not be resolved.",
      questions: [
        { id: "driver", question: "Which exact L298N pin is 12V, VS, or Vmotor?" },
        { id: "rail", question: "Which protected 12V trace feeds that pin?" },
      ],
    },
    plannedMessage: "The L298N motor-supply pin could not be resolved.",
    userRequest: "Add an INA219.",
  });
  assert.match(message, /L298N motor-supply pin/);
  assert.match(message, /Which exact L298N pin/);
  assert.match(message, /Which protected 12V trace/);
});

test("clarification never echoes the user request as the answer", () => {
  const request = "Add an INA219 between the battery and driver.";
  const message = formatSchematicAgentClarification({
    program: { command_type: "clarification_required", questions: [{ question: "Select the driver supply pin." }] },
    plannedMessage: request,
    userRequest: request,
  });
  assert.notEqual(message, request);
  assert.match(message, /Select the driver supply pin/);
});


test("empty schematic repair requests regenerate from the approved architecture", () => {
  const architecture = {
    components: [{ id: "flight_controller" }, { id: "esc" }],
    connections: [{ id: "fc_esc", from: "flight_controller", to: "esc" }],
  };
  assert.equal(shouldGenerateSchematicFromArchitecture({
    userRequest: "fix it and output something",
    schematicState: { schematicParts: [], traces: [] },
    architecture,
  }), true);
  assert.equal(shouldGenerateSchematicFromArchitecture({
    userRequest: "fix it and output something",
    schematicState: { schematicParts: [{ id: "esc" }], traces: [] },
    architecture,
  }), false);
});

test("empty schematic informational questions do not silently regenerate", () => {
  assert.equal(shouldGenerateSchematicFromArchitecture({
    userRequest: "What is DShot?",
    schematicState: {},
    architecture: { components: [{ id: "fc" }], connections: [] },
  }), false);
});
