import assert from "node:assert/strict";
import test from "node:test";

import {
  buildEngineeringGraph,
  deriveEngineeringHealth,
  engineeringHeaderMetrics,
  engineeringRelationships,
  normalizeEngineeringSystemModel,
  traceabilityRows,
} from "./engineeringSystemMap.js";

function canonicalFixture() {
  return {
    schema_version: 3,
    project_id: "proj_test",
    revision: 4,
    requirements: [
      {
        id: "req_runtime",
        title: "Runtime",
        subject: "runtime",
        operator: ">=",
        value: 2,
        unit: "h",
        source: "user",
        verification_method: "test",
        function_ids: ["fn_store_energy"],
      },
    ],
    functions: [
      {
        id: "fn_store_energy",
        name: "Store electrical energy",
        requirement_ids: ["req_runtime"],
        subsystem_ids: ["sub_power"],
      },
      {
        id: "fn_control",
        name: "Execute control logic",
        subsystem_ids: ["sub_control"],
      },
    ],
    subsystems: [
      {
        id: "sub_power",
        name: "Power system",
        purpose: "Store and distribute energy.",
        component_ids: ["battery"],
        function_ids: ["fn_store_energy"],
      },
      {
        id: "sub_control",
        name: "Compute and control",
        purpose: "Coordinate product behavior.",
        component_ids: ["controller"],
        function_ids: ["fn_control"],
      },
    ],
    components: [
      {
        id: "battery",
        label: "Battery",
        role: "Primary energy store",
        domain: "electrical",
        subsystem_ids: ["sub_power"],
        function_ids: ["fn_store_energy"],
        selection_rationale: "Meets accepted energy requirement.",
      },
      {
        id: "controller",
        label: "STM32 controller",
        role: "Main controller",
        domain: "electrical",
        subsystem_ids: ["sub_control"],
        function_ids: ["fn_control"],
        selection_rationale: "Provides required peripherals.",
      },
    ],
    software_elements: [
      {
        id: "sw_firmware",
        name: "Firmware application",
        responsibility: "Execute system control logic.",
        execution_target: "controller",
        subsystem_ids: ["sub_control"],
        function_ids: ["fn_control"],
      },
    ],
    interfaces: [
      {
        id: "if_power",
        source: "battery",
        destination: "controller",
        interface_type: "electrical_power",
        rail_name: "VBAT",
        nominal_voltage: 24,
        connector: "XT30",
        status: "confirmed",
      },
    ],
    verification_items: [
      { id: "verify_runtime", requirement_ids: ["req_runtime"], evidence_ids: ["evidence_runtime"] },
    ],
    evidence: [{ id: "evidence_runtime", title: "Runtime result" }],
  };
}

test("normalizes a canonical multidisciplinary system model without a duplicate store", () => {
  const model = normalizeEngineeringSystemModel(canonicalFixture());
  assert.equal(model.projectId, "proj_test");
  assert.equal(model.requirements.length, 1);
  assert.equal(model.functions.length, 2);
  assert.equal(model.subsystems.length, 2);
  assert.equal(model.components.length, 2);
  assert.equal(model.software.length, 1);
  assert.equal(model.interfaces.length, 1);
  assert.equal(model.entityById.get("controller").label, "STM32 controller");
});

test("preserves requirement to function to subsystem traceability", () => {
  const model = normalizeEngineeringSystemModel(canonicalFixture());
  const rows = traceabilityRows(model);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].covered, true);
  assert.deepEqual(rows[0].functions.map((item) => item.id), ["fn_store_energy"]);
  assert.deepEqual(rows[0].subsystems.map((item) => item.id), ["sub_power"]);
  assert.deepEqual(rows[0].components.map((item) => item.id), ["battery"]);
  assert.equal(rows[0].verified, true);
});

test("creates explicit software responsibility for a programmable legacy project", () => {
  const legacyArchitecture = {
    components: [
      { id: "controller", label: "ESP32 controller", role: "Controls the system", domain: "electrical" },
      { id: "battery", label: "Battery", role: "Power source", domain: "electrical" },
    ],
    connections: [],
  };
  const model = normalizeEngineeringSystemModel({}, null, legacyArchitecture);
  assert.ok(model.software.length >= 1);
  assert.ok(model.software.some((item) => item.executionTarget === "controller"));
  assert.ok(model.subsystems.some((item) => item.componentIds.includes("controller")));
});

test("normalizes typed interfaces and flags missing engineering constraints", () => {
  const fixture = canonicalFixture();
  fixture.interfaces.push({
    id: "if_bus",
    source: "controller",
    destination: "battery",
    interface_type: "digital_bus",
    status: "unconfirmed",
  });
  const model = normalizeEngineeringSystemModel(fixture);
  assert.equal(model.interfaces[0].interfaceType, "power");
  assert.equal(model.interfaces[0].nominalVoltage, 24);
  assert.ok(model.health.findings.some((item) => item.code === "ARCH.DIGITAL_INTERFACE_PROTOCOL_MISSING"));
});

test("architecture health distinguishes blocking, review, definition, and information findings", () => {
  const model = normalizeEngineeringSystemModel({
    requirements: [{ id: "req_1", title: "Unallocated requirement" }],
    functions: [{ id: "fn_1", name: "Unallocated function" }],
    subsystems: [{ id: "sub_1", name: "Unknown subsystem" }],
    components: [{ id: "controller", label: "MCU controller" }],
    interfaces: [{ id: "if_1", interface_type: "electrical_power", source: "controller" }],
    verification_items: [{ id: "verify_1" }],
  });
  const health = deriveEngineeringHealth(model);
  assert.ok(health.counts.blocking >= 1);
  assert.ok(health.counts.needs_review >= 1);
  assert.ok(health.counts.needs_definition >= 1);
  assert.ok(health.counts.information >= 1);
});

test("system and component maps are deterministic and avoid node overlap", () => {
  const model = normalizeEngineeringSystemModel(canonicalFixture());
  const subsystemGraph = buildEngineeringGraph(model, { view: "system", level: "subsystem" });
  const componentGraph = buildEngineeringGraph(model, { view: "system", level: "component" });
  const repeated = buildEngineeringGraph(model, { view: "system", level: "component" });
  assert.deepEqual(componentGraph, repeated);
  assert.ok(componentGraph.nodes.length > subsystemGraph.nodes.length);
  for (let i = 0; i < componentGraph.nodes.length; i += 1) {
    for (let j = i + 1; j < componentGraph.nodes.length; j += 1) {
      const a = componentGraph.nodes[i];
      const b = componentGraph.nodes[j];
      const overlaps = a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y;
      assert.equal(overlaps, false, `${a.id} must not overlap ${b.id}`);
    }
  }
  assert.ok(componentGraph.relationships.every((edge) => edge.path.includes(" L ")));
});

test("header metrics use meaningful labels instead of zero over zero", () => {
  const empty = normalizeEngineeringSystemModel({});
  assert.deepEqual(engineeringHeaderMetrics(empty), {
    requirements: "Not defined",
    functions: "Not defined",
    interfaces: "Not evaluated",
    issues: "None",
  });
  const model = normalizeEngineeringSystemModel(canonicalFixture());
  const metrics = engineeringHeaderMetrics(model);
  assert.equal(metrics.requirements, "1 of 1");
  assert.equal(metrics.functions, "2 of 2");
  assert.equal(metrics.interfaces, "1 of 1");
});

test("relationships contain the canonical allocation chain and typed interface", () => {
  const model = normalizeEngineeringSystemModel(canonicalFixture());
  const relationships = engineeringRelationships(model);
  assert.ok(relationships.some((item) => item.from === "req_runtime" && item.to === "fn_store_energy"));
  assert.ok(relationships.some((item) => item.from === "fn_store_energy" && item.to === "sub_power"));
  assert.ok(relationships.some((item) => item.from === "sub_power" && item.to === "battery"));
  assert.ok(relationships.some((item) => item.interfaceId === "if_power"));
});

test("subsystem overview collapses the function chain and distributes subsystems across a compact bank", () => {
  const subsystems = Array.from({ length: 11 }, (_, index) => ({
    id: `sub_${index + 1}`,
    name: `Subsystem ${index + 1}`,
    purpose: `Own capability ${index + 1}`,
    domain: index % 2 ? "electrical" : "mechanical",
  }));
  const functions = subsystems.map((subsystem, index) => ({
    id: `fn_${index + 1}`,
    name: `Function ${index + 1}`,
    requirement_ids: ["req_system"],
    subsystem_ids: [subsystem.id],
  }));
  const model = normalizeEngineeringSystemModel({
    requirements: [{ id: "req_system", title: "Deliver the system capability" }],
    functions,
    subsystems,
  });
  const graph = buildEngineeringGraph(model, { view: "system", level: "subsystem" });
  assert.equal(graph.nodes.some((node) => node.entityType === "function"), false);
  assert.equal(graph.nodes.filter((node) => node.entityType === "subsystem").length, 11);
  assert.ok(new Set(graph.nodes.filter((node) => node.entityType === "subsystem").map((node) => node.x)).size >= 3);
  assert.ok(graph.bounds.height < 800);
  assert.equal(graph.relationships.filter((edge) => edge.from === "req_system").length, 11);
  assert.ok(graph.relationships.every((edge) => edge.path.includes(" L ")));
});

test("filters component projection records and preserves more than twelve real subsystem cards", () => {
  const pollutedSubsystems = Array.from({ length: 20 }, (_, index) => ({
    id: `component_projection_${index}`,
    kind: "component",
    label: `Component projection ${index}`,
    purpose: "Not a logical subsystem",
  }));
  pollutedSubsystems.push(
    { id: "mechanics", kind: "subsystem", label: "Mechanics", domain: "mechanical", purpose: "Carry and protect the rover." },
    { id: "navigation", kind: "subsystem", label: "Navigation", domain: "software", purpose: "Track the predefined route." },
    ...Array.from({ length: 13 }, (_, index) => ({
      id: `real_subsystem_${index}`,
      kind: "subsystem",
      label: `Real subsystem ${index}`,
      domain: "electrical",
      purpose: `Own real capability ${index}.`,
    })),
  );
  const model = normalizeEngineeringSystemModel({
    subsystems: pollutedSubsystems,
    components: [
      { id: "chassis", label: "Rover chassis", layer: "mechanical", role: "Carry payload", subsystem_ids: ["mechanics"] },
      { id: "controller", label: "STM32 controller", layer: "compute", role: "Control motors", subsystem_ids: ["navigation"] },
    ],
  });
  assert.ok(model.subsystems.some((item) => item.id === "mechanics"));
  assert.ok(model.subsystems.some((item) => item.id === "navigation"));
  assert.equal(model.subsystems.some((item) => item.id.startsWith("component_projection_")), false);
  assert.equal(model.subsystems.length, 15);
});


test("legacy rover conversion derives multiple actionable mechanical and software responsibility cards", () => {
  const architecture = {
    components: [
      { id: "chassis", label: "Rover chassis and payload deck", layer: "mechanical", role: "Carry and retain the payload" },
      { id: "battery", label: "Removable battery", layer: "power", role: "Provide energy" },
      { id: "controller", label: "STM32 real-time controller", layer: "compute", role: "Control four encoder motors and safety state" },
      { id: "companion", label: "Companion vision computer", layer: "compute", role: "Run fiducial route localization and Wi-Fi telemetry" },
      { id: "camera", label: "Fiducial camera", layer: "sensor", role: "Observe route markers" },
      { id: "lidar", label: "Obstacle LiDAR", layer: "sensor", role: "Detect obstacles" },
      { id: "motor", label: "Encoder gearmotor and wheel", layer: "actuator", role: "Drive the rover" },
      { id: "estop", label: "Emergency stop watchdog", layer: "safety", role: "Stop motion on faults" },
    ],
    connections: [],
  };
  const model = normalizeEngineeringSystemModel({}, null, architecture);
  const mechanical = model.subsystems.filter((item) => item.domain === "mechanical");
  const software = model.subsystems.filter((item) => item.domain === "software");
  assert.ok(mechanical.length >= 3);
  assert.ok(software.length >= 3);
  assert.ok(model.software.length >= 3);
  assert.equal(software.some((item) => /^implement programmable behavior/i.test(item.purpose)), false);
  assert.ok(model.software.every((item) => item.responsibility.length > 80));
});
