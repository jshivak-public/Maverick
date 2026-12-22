import test from "node:test";
import assert from "node:assert/strict";

import {
  cadFeaturesForPart,
  cadParametersForPart,
  deriveCadModel,
  normalizeCadModel,
  validateCadModel,
} from "./cadModel.js";

function prototypeFixture() {
  return {
    units: "mm",
    parts: [
      {
        id: "chassis",
        name: "Chassis",
        primitive: "box",
        dimensions: { x: 400, y: 300, z: 20 },
        transform: { position: { x: 0, y: 0, z: 0 }, rotation: { x: 0, y: 0, z: 0 } },
        source_component_ids: ["chassis_component"],
        requirement_ids: ["req_payload"],
      },
      {
        id: "wheel",
        name: "Wheel",
        primitive: "cylinder",
        parent_id: "chassis",
        transform_space: "local",
        dimensions: { x: 100, y: 35, z: 100 },
        transform: { position: { x: 150, y: 0, z: -25 }, rotation: { x: 90, y: 0, z: 0 } },
        source_component_ids: ["wheel_component"],
        requirement_ids: [],
      },
    ],
  };
}

test("CAD model derives stable parameters, bodies, features, and assembly joints", () => {
  const prototype = prototypeFixture();
  const model = deriveCadModel(prototype);
  assert.equal(model.parameters.length, 6);
  assert.deepEqual(model.parameters.slice(0, 3).map((item) => item.id), ["param_chassis_x", "param_chassis_y", "param_chassis_z"]);
  assert.equal(model.bodies.length, 2);
  assert.equal(model.features.length, 4);
  assert.equal(model.joints.length, 1);
  assert.equal(model.joints[0].child_part_id, "wheel");
  assert.equal(validateCadModel(model, prototype).valid, true);
});

test("normalization keeps architecture-linked custom features and rejects unknown bodies", () => {
  const prototype = prototypeFixture();
  const derived = deriveCadModel(prototype);
  const normalized = normalizeCadModel({
    ...derived,
    features: [
      ...derived.features,
      {
        id: "mount_hole",
        name: "Mount hole",
        type: "hole",
        body_id: "body_chassis",
        part_id: "chassis",
        parameters: { diameter_mm: 3.2 },
        source_component_ids: ["chassis_component"],
      },
      { id: "bad", type: "hole", body_id: "missing", part_id: "chassis" },
    ],
  }, prototype);
  assert.equal(normalized.features.some((item) => item.id === "mount_hole"), true);
  assert.equal(normalized.features.some((item) => item.id === "bad"), false);
  assert.equal(cadParametersForPart(normalized, "chassis").length, 3);
  assert.equal(cadFeaturesForPart(normalized, "chassis").some((item) => item.id === "mount_hole"), true);
});

test("CAD validation surfaces nonfinite and nonpositive dimension parameters", () => {
  const prototype = prototypeFixture();
  const model = deriveCadModel(prototype);
  model.parameters[0] = { ...model.parameters[0], value: -1 };
  const result = validateCadModel(model, prototype);
  assert.equal(result.valid, false);
  assert.equal(result.errors.some((item) => item.code === "CAD.NONPOSITIVE_DIMENSION"), true);
  assert.equal(result.advisories.some((item) => item.code === "CAD.NO_NATIVE_BREP_KERNEL"), true);
});
