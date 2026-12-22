import test from "node:test";
import assert from "node:assert/strict";
import { resolvePrototypeCategory, resolvePrototypeVisualModel } from "./prototypeVisualProfiles.js";

test("drone primitives and component profiles dispatch to dedicated twins", () => {
  assert.equal(resolvePrototypeVisualModel({ primitive: "drone_frame", name: "AOS 5 V5 frame" }), "drone_frame");
  assert.equal(resolvePrototypeVisualModel({ primitive: "ring", name: "5-inch propeller" }), "tri_blade_propeller");
  assert.equal(resolvePrototypeVisualModel({ name: "EMAX ECO II 2306 brushless motor" }), "brushless_motor");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "fpv_4in1_esc" } }), "four_in_one_esc");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "speedybee_f405_v4" } }), "flight_controller");
});

test("propellers never fall through to generic boxes", () => {
  const variants = [
    { name: "CW and CCW propeller set", category: "actuator" },
    { id: "prototype_propeller_4", primitive: "ring" },
    { metadata: { visual_profile: "fpv_tri_blade_propeller" } },
  ];
  variants.forEach((part) => assert.equal(resolvePrototypeVisualModel(part), "tri_blade_propeller"));
});

test("resolves rover support and safety structures to dedicated visual models", () => {
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "service_deck" } }), "service_deck");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "motor_bracket" } }), "motor_bracket");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "sensor_rail" } }), "sensor_rail");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "emergency_stop" } }), "emergency_stop");
});

test("resolves stable rover component profiles without turning hubs into extra tires", () => {
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "rover_chassis" } }), "chassis");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "drive_wheel" } }), "wheel");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "wheel_hub" } }), "wheel_hub");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "geared_drive_motor" } }), "geared_motor");
  assert.equal(resolvePrototypeVisualModel({ metadata: { visual_profile: "forward_sensor" } }), "sensor");
});

test("exact-part camera and electronics identities resolve to recognizable twins", () => {
  assert.equal(resolvePrototypeVisualModel({ name: "Raspberry Pi Camera Module 3", metadata: { exact_part: "Raspberry Pi Camera Module 3" } }), "raspberry_pi_camera_module_3");
  assert.equal(resolvePrototypeVisualModel({ name: "Raspberry Pi 4 Model B 2GB" }), "raspberry_pi_4_model_b");
  assert.equal(resolvePrototypeVisualModel({ name: "STMicroelectronics NUCLEO-F405RG" }), "nucleo_f405rg");
  assert.equal(resolvePrototypeVisualModel({ name: "Pololu VL53L1X Time-of-Flight Distance Sensor Carrier" }), "vl53l1x_carrier");
  assert.equal(resolvePrototypeVisualModel({ name: "Cytron MDDS30 dual motor driver" }), "cytron_mdds30");
});

test("unknown cameras use a camera module twin rather than a generic board", () => {
  assert.equal(resolvePrototypeVisualModel({ name: "Fiducial CSI camera", category: "sensor" }), "camera_module");
  assert.equal(resolvePrototypeVisualModel({ name: "Industrial vision camera", primitive: "board" }), "camera_module");
});


test("exports the category resolver used by virtualPrototype.js", () => {
  assert.equal(resolvePrototypeCategory({ category: "traction_load", name: "Left-front driven wheel" }), "wheel");
  assert.equal(resolvePrototypeCategory({ category: "actuator", name: "24 V encoder gearmotor" }), "motor");
  assert.equal(resolvePrototypeCategory({ category: "power", metadata: { visual_profile: "Albright_SW80_24" } }), "connector");
  assert.equal(resolvePrototypeCategory({ category: "payload_support", name: "Payload deck" }), "structure");
});


test("model-authored FPV support parts use dedicated non-electronic twins", () => {
  assert.equal(resolvePrototypeVisualModel({ name: "Front battery retention strap", category: "derived_retention", primitive: "ring" }), "battery_strap");
  assert.equal(resolvePrototypeVisualModel({ name: "ELRS diversity antenna 1", metadata: { visual_profile: "2_4ghz_t_antenna" } }), "elrs_antenna");
  assert.equal(resolvePrototypeVisualModel({ name: "Rear TPU SMA antenna mount", metadata: { visual_profile: "source_one_rear_tpu_sma_mount" } }), "antenna_mount");
});
