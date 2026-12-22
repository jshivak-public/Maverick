import test from "node:test";
import assert from "node:assert/strict";
import {
  aiSchematicPlanToState,
  architectureGraphToSchematicState,
  applySchematicSupportRequirements,
  canonicalNetClass,
  deriveSchematicDomains,
  generatedPartPinTargets,
  hydrateSchematicTrace,
  reflowSchematicState,
  schematicDomainFramesFromParts,
  schematicExternalStateRevision,
  schematicLayoutDiagnostics,
  schematicValidationFingerprint,
  stripGeneratedNetLabels,
  upgradeGeneratedSchematicLayout,
  serializeSchematicState,
  serializeSchematicTrace,
} from "./architectureToSchematic.js";

test("converts typed architecture nodes and edges into editable schematic parts and trace records", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "battery", label: "Battery", type: "Power Source", pins: ["+", "-"] },
      { id: "controller", label: "Controller", type: "Controller", pins: ["VIN", "GND", "TX"] },
    ],
    [
      { id: "pwr", from: "battery", to: "controller", from_pin: "+", to_pin: "VIN", label: "VBAT", kind: "resource" },
      { id: "gnd", from: "battery", to: "controller", from_pin: "-", to_pin: "GND", label: "GND", kind: "resource" },
    ],
    { title: "Test system" },
  );

  assert.equal(state.schematicParts.filter((part) => !part.visualOnly).length, 2);
  assert.equal(state.traces.filter((trace) => !trace.visualOnly).length, 2);
  assert.equal(state.generatedFromArchitecture, true);
  assert.ok(state.traces.every((trace) => trace.points[0].pinId && trace.points[1].pinId));
  assert.ok(state.traces.filter((trace) => !trace.visualOnly).every((trace) => trace.netId && trace.sourceArchitectureEdgeId));
});

test("omits mechanical-only nodes and edges while retaining electrical devices", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "frame", label: "Frame", type: "Mechanical Structure", layer: "mechanical" },
      { id: "mcu", label: "MCU", type: "Controller", pins: ["5V", "GND"] },
      { id: "source", label: "Source", type: "Power Source", pins: ["+", "-"] },
    ],
    [
      { id: "mount", from: "frame", to: "mcu", kind: "mechanical" },
      { id: "power", from: "source", to: "mcu", from_pin: "+", to_pin: "5V", label: "5V" },
    ],
  );
  assert.equal(state.schematicParts.filter((part) => !part.visualOnly).length, 2);
  assert.equal(state.traces.filter((trace) => !trace.visualOnly).length, 1);
  assert.ok(!state.schematicParts.some((part) => part.architectureNodeId === "frame"));
});

test("expands explicit paired conductor bundles without inventing arbitrary pin mappings", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "driver", label: "Driver", type: "Driver", pins: ["L+", "L-"] },
      { id: "load", label: "Load", type: "Actuator", pins: ["LEFT+", "LEFT-"] },
    ],
    [{ id: "pair", from: "driver", to: "load", from_pin: "L+, L-", to_pin: "LEFT+, LEFT-", label: "LEFT_OUTPUT" }],
  );
  const logicalTraces = state.traces.filter((trace) => !trace.visualOnly);
  assert.equal(logicalTraces.length, 2);
  assert.deepEqual(
    logicalTraces.map((trace) => trace.sourceConductorIndex).sort((a, b) => a - b),
    [0, 1],
  );
  assert.equal(state.conversionIssues.length, 0);
});

test("flags mismatched conductor bundles for verification instead of silently pairing them", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "a", label: "A", type: "Controller", pins: ["A", "B"] },
      { id: "b", label: "B", type: "Display", pins: ["IN"] },
    ],
    [{ id: "bundle", from: "a", to: "b", from_pin: "A, B", to_pin: "IN", label: "BUNDLE" }],
  );
  assert.ok(state.conversionIssues.some((issue) => issue.code === "CONVERSION.AMBIGUOUS_CONDUCTOR_BUNDLE"));
});

test("topology placement moves sources left and loads right and keeps positions compact", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "source", label: "Source", type: "Power Source", pins: ["OUT"] },
      { id: "reg", label: "Regulator", type: "Regulator", pins: ["IN", "OUT"] },
      { id: "load", label: "Load", type: "Actuator", pins: ["IN"] },
    ],
    [
      { id: "a", from: "source", to: "reg", from_pin: "OUT", to_pin: "IN" },
      { id: "b", from: "reg", to: "load", from_pin: "OUT", to_pin: "IN" },
    ],
  );
  const byNode = Object.fromEntries(state.schematicParts.map((part) => [part.architectureNodeId, part]));
  assert.ok(byNode.source.x < byNode.reg.x);
  assert.ok(byNode.reg.x < byNode.load.x);
  assert.ok(Math.max(...state.schematicParts.map((part) => Math.abs(part.x))) < 1200);
});

test("trace metadata survives serialization and hydration", () => {
  const trace = hydrateSchematicTrace({
    points: [{ pinId: "a" }, { pinId: "b" }],
    netId: "GND:1",
    sourceArchitectureEdgeId: "edge-1",
    routeLane: 2,
  });
  assert.equal(trace.netId, "GND:1");
  const serialized = serializeSchematicTrace(trace);
  assert.equal(serialized.netId, "GND:1");
  assert.deepEqual(serialized.points, [{ pinId: "a" }, { pinId: "b" }]);
  assert.match(serialized.id, /^trace_/);
  assert.equal(serialized.routeId, `route_${serialized.id}`);
  assert.deepEqual(serialized.endpointAnchorIds, ["a", "b"]);
  const state = serializeSchematicState({ traces: [trace], strapTraces: [] });
  assert.equal(JSON.parse(JSON.stringify(state)).traces[0].sourceArchitectureEdgeId, "edge-1");
});


test("adds inferred support parts and conductor traces idempotently", () => {
  const state = {
    schematicParts: [
      {
        id: "arch_controller",
        type: "blank_ic",
        label: "Controller",
        pins: [
          { number: "1", label: "3V3" },
          { number: "2", label: "GND" },
          { number: "3", label: "SDA" },
        ],
        x: 120,
        y: 80,
      },
    ],
    traces: [],
  };
  const requirements = [
    {
      id: "SUPPORT.DECOUPLING:arch_controller:3v3",
      kind: "decoupling",
      label: "100 nF",
      targetPartId: "arch_controller",
      positivePinId: "arch_controller-pin-1",
      returnPinId: "arch_controller-pin-2",
      positiveNetId: "3V3",
      returnNetId: "GND",
    },
    {
      id: "SUPPORT.PULLUP:sda",
      kind: "pullup",
      label: "4.7 kOhm",
      targetPartId: "arch_controller",
      signalPinId: "arch_controller-pin-3",
      supplyPinId: "arch_controller-pin-1",
      signalNetId: "SDA",
      supplyNetId: "3V3",
    },
  ];

  const first = applySchematicSupportRequirements(state, requirements);
  assert.equal(first.addedCount, 2);
  assert.equal(first.state.schematicParts.length, 3);
  assert.equal(first.state.traces.length, 4);
  assert.deepEqual(
    new Set(first.state.schematicParts.filter((part) => part.generatedSupport).map((part) => part.type)),
    new Set(["capacitor", "resistor"]),
  );
  assert.ok(first.state.traces.every((trace) => trace.supportRequirementId && trace.netId));
  assert.notEqual(schematicExternalStateRevision(first.state), schematicExternalStateRevision(state));

  const second = applySchematicSupportRequirements(first.state, requirements);
  assert.equal(second.addedCount, 0);
  assert.equal(second.state.schematicParts.length, 3);
  assert.equal(second.state.traces.length, 4);
});


test("splits natural-language positive and negative pairs into separate conductors", () => {
  const state = architectureGraphToSchematicState(
    [
      {
        id: "battery",
        label: "Internal battery",
        type: "Power Source",
        pins: ["internal positive", "internal negative"],
      },
      {
        id: "monitor",
        label: "Monitor",
        type: "Display",
        pins: ["internal positive", "internal negative"],
      },
    ],
    [{
      id: "battery_pair",
      from: "battery",
      to: "monitor",
      from_pin: "internal positive and negative",
      to_pin: "internal positive and negative",
      label: "Internal battery contacts",
      kind: "resource",
    }],
  );
  const logical = state.traces.filter((trace) => !trace.visualOnly);
  assert.equal(logical.length, 2);
  assert.deepEqual(
    new Set(logical.map((trace) => trace.netClass)),
    new Set(["GND", "POWER"]),
  );
  assert.ok(logical.some((trace) => /positive/i.test(trace.fromPinLabel)));
  assert.ok(logical.some((trace) => /negative/i.test(trace.fromPinLabel)));
});

test("does not merge unrelated signal wires just because they use the same wire description", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "fc", label: "Controller", type: "Controller", pins: ["CAM", "VTX", "BUZ"] },
      { id: "camera", label: "Camera", type: "Sensor", pins: ["VIDEO"] },
      { id: "vtx", label: "VTX", type: "Communication", pins: ["VIDEO_IN"] },
      { id: "buzzer", label: "Buzzer", type: "Actuator", pins: ["SIG"] },
    ],
    [
      { id: "camera_video", from: "camera", to: "fc", from_pin: "VIDEO", to_pin: "CAM", wire: "30AWG signal wire" },
      { id: "vtx_video", from: "fc", to: "vtx", from_pin: "VTX", to_pin: "VIDEO_IN", wire: "30AWG signal wire" },
      { id: "buzzer_signal", from: "fc", to: "buzzer", from_pin: "BUZ", to_pin: "SIG", wire: "30AWG signal wire" },
    ],
  );
  const logical = state.traces.filter((trace) => !trace.visualOnly);
  assert.equal(new Set(logical.map((trace) => trace.netId)).size, 3);
});

test("expands a repeated component into physical instances when its incident edges are unambiguous", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "esc", label: "ESC", type: "Driver", pins: ["M1", "M2", "M3", "M4"] },
      { id: "motors", label: "Motor", type: "Actuator", quantity: 4, pins: ["phase A/B/C"] },
    ],
    [
      { id: "esc_to_motor_1", from: "esc", to: "motors", from_pin: "M1", to_pin: "phase A/B/C" },
      { id: "esc_to_motor_2", from: "esc", to: "motors", from_pin: "M2", to_pin: "phase A/B/C" },
      { id: "esc_to_motor_3", from: "esc", to: "motors", from_pin: "M3", to_pin: "phase A/B/C" },
      { id: "esc_to_motor_4", from: "esc", to: "motors", from_pin: "M4", to_pin: "phase A/B/C" },
    ],
  );
  const motorParts = state.schematicParts.filter(
    (part) => !part.visualOnly && part.architectureNodeId === "motors",
  );
  assert.equal(motorParts.length, 4);
  assert.deepEqual(
    motorParts.map((part) => part.architectureInstanceIndex).sort((a, b) => a - b),
    [1, 2, 3, 4],
  );
});

test("adds conventional ground and power net labels without deleting logical connectivity", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "source", label: "5V source", type: "Power Source", pins: ["5V", "GND"] },
      { id: "a", label: "A", type: "Controller", pins: ["5V", "GND"] },
      { id: "b", label: "B", type: "Sensor", pins: ["5V", "GND"] },
    ],
    [
      { id: "p1", from: "source", to: "a", from_pin: "5V", to_pin: "5V", label: "5V" },
      { id: "p2", from: "source", to: "b", from_pin: "5V", to_pin: "5V", label: "5V" },
      { id: "g1", from: "source", to: "a", from_pin: "GND", to_pin: "GND", label: "GND" },
      { id: "g2", from: "source", to: "b", from_pin: "GND", to_pin: "GND", label: "GND" },
    ],
  );
  const markers = state.schematicParts.filter((part) => part.visualOnly && part.generatedNetLabel);
  const markerTraces = state.traces.filter((trace) => trace.visualOnly && trace.netLabelTrace);
  const logicalTraces = state.traces.filter((trace) => !trace.visualOnly);

  assert.ok(markers.some((part) => part.type === "gnd"));
  assert.ok(markers.some((part) => part.type === "vcc"));
  assert.equal(logicalTraces.length, 4);
  assert.ok(logicalTraces.some((trace) => trace.renderAsNetLabel));
  assert.ok(markerTraces.every((trace) => trace.directNetLabelStub === true));
  assert.ok(logicalTraces.filter((trace) => trace.renderAsNetLabel).every((trace) =>
    trace.visualLabelEndpointCount === new Set(trace.points.map((point) => point.pinId)).size
  ));
  markers.forEach((marker) => {
    const markerPinId = `${marker.id}-pin-1`;
    const attached = markerTraces.filter((trace) =>
      trace.points.some((point) => point.pinId === markerPinId) &&
      trace.points.some((point) => point.pinId === marker.targetPinId)
    );
    assert.equal(attached.length, 1);
    assert.equal(marker.anchorResolved, true);
  });
});

test("uses distinct visible names for electrically isolated ground and supply nets", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "source_a", label: "Source A", type: "Power Source", pins: ["VCC", "GND"] },
      { id: "load_a", label: "Load A", type: "Sensor", pins: ["VCC", "GND"] },
      { id: "source_b", label: "Source B", type: "Power Source", pins: ["VCC", "GND"] },
      { id: "load_b", label: "Load B", type: "Sensor", pins: ["VCC", "GND"] },
    ],
    [
      { id: "pa", from: "source_a", to: "load_a", from_pin: "VCC", to_pin: "VCC", label: "VCC" },
      { id: "ga", from: "source_a", to: "load_a", from_pin: "GND", to_pin: "GND", label: "GND" },
      { id: "pb", from: "source_b", to: "load_b", from_pin: "VCC", to_pin: "VCC", label: "VCC" },
      { id: "gb", from: "source_b", to: "load_b", from_pin: "GND", to_pin: "GND", label: "GND" },
    ],
  );
  const markers = state.schematicParts.filter((part) => part.visualOnly && part.generatedNetLabel);
  const labelsByNet = new Map();
  markers.forEach((marker) => {
    if (!labelsByNet.has(marker.netId)) labelsByNet.set(marker.netId, new Set());
    labelsByNet.get(marker.netId).add(marker.label);
  });

  assert.ok([...labelsByNet.values()].every((labels) => labels.size === 1));
  const groundLabels = new Set(markers.filter((part) => part.type === "gnd").map((part) => part.label));
  const supplyLabels = new Set(markers.filter((part) => part.type === "vcc").map((part) => part.label));
  assert.deepEqual([...groundLabels].sort(), ["GND_1", "GND_2"]);
  assert.deepEqual([...supplyLabels].sort(), ["VCC_1", "VCC_2"]);
});

test("validation fingerprint ignores viewport-only changes", () => {
  const base = architectureGraphToSchematicState(
    [
      { id: "source", label: "Source", type: "Power Source", pins: ["OUT"] },
      { id: "load", label: "Load", type: "Actuator", pins: ["IN"] },
    ],
    [{ id: "edge", from: "source", to: "load", from_pin: "OUT", to_pin: "IN" }],
  );
  assert.equal(
    schematicValidationFingerprint(base),
    schematicValidationFingerprint({
      ...base,
      zoom: 0.25,
      offset: { x: 5000, y: -2000 },
    }),
  );
});

test("expands shared-prefix slash bundles into individual conductors", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "esc", label: "ESC", type: "Driver", pins: ["M1 phase pads"] },
      { id: "motor", label: "Motor", type: "Actuator", pins: ["phase A", "phase B", "phase C"] },
    ],
    [{
      id: "motor_phases",
      from: "esc",
      to: "motor",
      from_pin: "M1 phase pads",
      to_pin: "phase A/B/C",
      label: "Motor phases",
      wire_kind: "power",
    }],
  );
  const logical = state.traces.filter((trace) => !trace.visualOnly);
  assert.equal(logical.length, 3);
  assert.deepEqual(
    logical.map((trace) => trace.toPinLabel).sort(),
    ["phase A", "phase B", "phase C"],
  );
  assert.ok(state.conversionIssues.some((issue) => issue.code === "CONVERSION.BUNDLE_PIN_ORDER_VERIFY"));
});

test("separates independent physical domains while keeping wireless links logical", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "battery", label: "Battery", type: "Power Source", pins: ["+", "-"] },
      { id: "controller", label: "Controller", type: "Controller", pins: ["VIN", "GND", "ANT"] },
      { id: "handheld", label: "Handheld radio", type: "Communication", pins: ["BAT+", "BAT-", "ANT"] },
      { id: "cells", label: "Radio cells", type: "Power Source", pins: ["+", "-"] },
    ],
    [
      { id: "p1", from: "battery", to: "controller", from_pin: "+", to_pin: "VIN", label: "VBAT" },
      { id: "g1", from: "battery", to: "controller", from_pin: "-", to_pin: "GND", label: "GND" },
      { id: "p2", from: "cells", to: "handheld", from_pin: "+", to_pin: "BAT+", label: "VBAT" },
      { id: "g2", from: "cells", to: "handheld", from_pin: "-", to_pin: "BAT-", label: "GND" },
      { id: "rf", from: "handheld", to: "controller", from_pin: "ANT", to_pin: "ANT", label: "wireless RF link", wire_kind: "data" },
    ],
  );
  const byNode = Object.fromEntries(
    state.schematicParts.filter((part) => !part.visualOnly).map((part) => [part.architectureNodeId, part]),
  );
  const firstDomainCenter = {
    x: (byNode.battery.x + byNode.controller.x) / 2,
    y: (byNode.battery.y + byNode.controller.y) / 2,
  };
  const secondDomainCenter = {
    x: (byNode.cells.x + byNode.handheld.x) / 2,
    y: (byNode.cells.y + byNode.handheld.y) / 2,
  };
  assert.ok(
    Math.abs(firstDomainCenter.x - secondDomainCenter.x) > 200 ||
    Math.abs(firstDomainCenter.y - secondDomainCenter.y) > 200,
  );
  assert.notEqual(byNode.battery.schematicDomainId, byNode.cells.schematicDomainId);
  assert.equal(byNode.handheld.schematicDomainLabel, "Pilot radio");
  const frames = schematicDomainFramesFromParts(state.schematicParts, state.schematicDomains);
  assert.equal(frames.length, 2);
  assert.ok(frames.some((frame) => frame.label === "Pilot radio"));
  assert.equal(state.traces.find((trace) => trace.sourceArchitectureEdgeId === "rf")?.wirelessLink, true);
});


test("collapses functional blocks on one integrated purchased part into one physical symbol", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "controller", label: "Controller", type: "Controller", part_id: "aio", role: "Main controller on an all-in-one board", pins: ["BAT+", "GND", "CMD"] },
      { id: "receiver", label: "Receiver", type: "Communication", part_id: "aio", role: "Integrated onboard receiver", pins: ["Internal link"] },
      { id: "driver", label: "Driver", type: "Driver", part_id: "aio", role: "Integrated motor driver", pins: ["Internal command", "M1A/B/C"] },
      { id: "battery", label: "Battery", type: "Power Source", pins: ["+", "-"] },
      { id: "motor", label: "Motor", type: "Actuator", pins: ["A", "B", "C"] },
    ],
    [
      { id: "p", from: "battery", to: "controller", from_pin: "+", to_pin: "BAT+", label: "VBAT" },
      { id: "g", from: "battery", to: "controller", from_pin: "-", to_pin: "GND", label: "GND" },
      { id: "internal_rx", from: "receiver", to: "controller", from_pin: "Internal link", to_pin: "Internal receiver", interface: "internal same-PCB link", internal: true },
      { id: "internal_driver", from: "controller", to: "driver", from_pin: "CMD", to_pin: "Internal command", interface: "internal same-PCB link", internal: true },
      { id: "motor_edge", from: "driver", to: "motor", from_pin: "M1A/B/C", to_pin: "A/B/C", label: "motor phases" },
    ],
    {
      materials: [{ id: "aio", quantity: 1, exact_part: "Exact integrated control board" }],
    },
  );
  const physical = state.schematicParts.filter((part) => !part.visualOnly);
  const composite = physical.find((part) => part.physicalComposite);
  assert.ok(composite);
  assert.equal(composite.label, "Exact integrated control board");
  assert.deepEqual(new Set(composite.architectureNodeIds), new Set(["controller", "receiver", "driver"]));
  assert.equal(physical.filter((part) => ["controller", "receiver", "driver"].includes(part.architectureNodeId)).length, 0);
  assert.ok(!state.traces.some((trace) => ["internal_rx", "internal_driver"].includes(trace.sourceArchitectureEdgeId)));
});

test("expands one aggregate four-channel motor relationship into four symbols and twelve independent phase nets", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "esc", label: "Integrated ESC", type: "Driver", pins: ["M1A/B/C", "M2A/B/C", "M3A/B/C", "M4A/B/C"] },
      { id: "motors", label: "Motor", type: "Actuator", quantity: 4, pins: ["Motor 1 A/B/C", "Motor 2 A/B/C", "Motor 3 A/B/C", "Motor 4 A/B/C"] },
    ],
    [{
      id: "all_motors",
      from: "esc",
      to: "motors",
      from_pin: "M1-M4 A/B/C",
      to_pin: "A/B/C",
      description: "Four ESC channels drive four motors through three phase leads each.",
      wire_kind: "power",
    }],
  );
  const motorParts = state.schematicParts.filter((part) => !part.visualOnly && part.architectureNodeId === "motors");
  const phaseTraces = state.traces.filter((trace) => !trace.visualOnly && trace.sourceArchitectureEdgeId.startsWith("all_motors"));
  assert.equal(motorParts.length, 4);
  assert.equal(phaseTraces.length, 12);
  assert.equal(new Set(phaseTraces.map((trace) => trace.netId)).size, 12);
  assert.ok(motorParts.every((part) => part.pins.length === 3));
});

test("expands semicolon-delimited four-motor phase groups into physical motor pins", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "esc", label: "55A 4-in-1 ESC", type: "Driver", pins: ["M1A/B/C;M2A/B/C;M3A/B/C;M4A/B/C"] },
      { id: "motor_set", label: "Four 2207 motors", type: "Actuator", quantity: 4, pins: ["A/B/C;motor_2_A/B/C;motor_3_A/B/C;motor_4_A/B/C"] },
    ],
    [{
      id: "esc_to_motors",
      from: "esc",
      to: "motor_set",
      from_pin: "M1A/B/C;M2A/B/C;M3A/B/C;M4A/B/C",
      to_pin: "A/B/C;motor_2_A/B/C;motor_3_A/B/C;motor_4_A/B/C",
      label: "Four physical three-phase motor outputs",
      wire_kind: "power",
    }],
  );
  const motorParts = state.schematicParts.filter((part) => !part.visualOnly && part.architectureNodeId === "motor_set");
  const phaseTraces = state.traces.filter((trace) => !trace.visualOnly && trace.sourceArchitectureEdgeId.startsWith("esc_to_motors"));
  assert.equal(motorParts.length, 4);
  assert.ok(motorParts.every((part) => part.pins.map((pin) => pin.label).sort().join(",") === "A,B,C"));
  assert.equal(phaseTraces.length, 12);
  assert.equal(new Set(phaseTraces.map((trace) => trace.netId)).size, 12);
});

test("compact schematic layout has no component collisions and remains within a cohesive canvas", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "battery", label: "Battery", type: "Power Source", pins: ["+", "-"] },
      { id: "controller", label: "Controller", type: "Controller", pins: ["VIN", "GND", "M1A", "M1B", "M1C", "M2A", "M2B", "M2C", "M3A", "M3B", "M3C", "M4A", "M4B", "M4C"] },
      { id: "motors", label: "Motor", type: "Actuator", quantity: 4, pins: ["A/B/C"] },
      { id: "radio", label: "Pilot radio", type: "Communication", pins: ["2.4GHz antenna"] },
    ],
    [
      { id: "p", from: "battery", to: "controller", from_pin: "+", to_pin: "VIN", label: "VBAT" },
      { id: "g", from: "battery", to: "controller", from_pin: "-", to_pin: "GND", label: "GND" },
      { id: "motors", from: "controller", to: "motors", from_pin: "M1-M4 A/B/C", to_pin: "A/B/C", description: "Four outputs drive four motors" },
      { id: "rf", from: "radio", to: "controller", from_pin: "2.4GHz antenna", to_pin: "2.4GHz antenna", label: "wireless RF link" },
    ],
  );
  const diagnostics = schematicLayoutDiagnostics(state);
  assert.deepEqual(diagnostics.overlaps, []);
  assert.ok(diagnostics.width < 1800);
  assert.ok(diagnostics.height < 1100);
});


test("legacy generated layouts are reflowed once only when they are clearly colliding or oversized", () => {
  const legacy = {
    schemaVersion: 6,
    generatedFromArchitecture: true,
    schematicParts: [
      { id: "a", type: "blank_ic", label: "A", architectureNodeId: "a", pins: [{ number: "1", label: "OUT" }], x: 0, y: 0 },
      { id: "b", type: "blank_ic", label: "B", architectureNodeId: "b", pins: [{ number: "1", label: "IN" }], x: 0, y: 0 },
    ],
    traces: [{ points: [{ pinId: "a-pin-1" }, { pinId: "b-pin-1" }], netId: "SIGNAL:1", netClass: "SIGNAL" }],
  };
  const upgraded = upgradeGeneratedSchematicLayout(legacy);
  assert.equal(upgraded.layoutEngineVersion, 5);
  assert.equal(upgraded.schemaVersion, 9);
  assert.deepEqual(schematicLayoutDiagnostics(upgraded).overlaps, []);

  const stable = upgradeGeneratedSchematicLayout(upgraded);
  assert.equal(stable, upgraded);
});


test("labels compact battery rails as VBAT/VCC while keeping motor phases off power symbols", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "battery", label: "1S battery", type: "Power Source", pins: ["BT2.0 +", "BT2.0 -"] },
      {
        id: "aio",
        label: "Integrated controller and ESC",
        type: "Controller",
        part_id: "aio-board",
        pins: ["BT+", "GND", "M1 A", "M1 B", "M1 C"],
      },
      { id: "motor", label: "Motor", type: "Actuator", part_id: "motor", pins: ["A", "B", "C"] },
    ],
    [
      { id: "positive", from: "battery", to: "aio", from_pin: "BT2.0 +", to_pin: "BT+", label: "VBAT_1S", wire_kind: "power" },
      { id: "ground", from: "battery", to: "aio", from_pin: "BT2.0 -", to_pin: "GND", label: "GND_COMMON", wire_kind: "power" },
      { id: "phase_a", from: "aio", to: "motor", from_pin: "M1 A", to_pin: "A", label: "M1_PHASE_A", wire_kind: "power" },
      { id: "phase_b", from: "aio", to: "motor", from_pin: "M1 B", to_pin: "B", label: "M1_PHASE_B", wire_kind: "power" },
      { id: "phase_c", from: "aio", to: "motor", from_pin: "M1 C", to_pin: "C", label: "M1_PHASE_C", wire_kind: "power" },
    ],
    { materials: [{ id: "aio-board", exact_part: "Integrated board" }, { id: "motor", exact_part: "Motor" }] },
  );

  const logical = state.traces.filter((trace) => !trace.visualOnly);
  const positive = logical.find((trace) => trace.sourceArchitectureEdgeId === "positive");
  const phases = logical.filter((trace) => trace.sourceArchitectureEdgeId.startsWith("phase_"));
  const railMarkers = state.schematicParts.filter((part) => part.visualOnly && part.type === "vcc");

  assert.equal(positive.netClass, "VBAT");
  assert.ok(railMarkers.some((part) => part.label === "VBAT_1S"));
  assert.ok(phases.every((trace) => trace.netClass === "MOTOR_PHASE"));
  assert.ok(phases.every((trace) => !trace.renderAsNetLabel));
  assert.deepEqual(phases.map((trace) => trace.routeLane).sort((a, b) => a - b), [0, 1, 2]);
});

test("separate repeated BOM instances stay grouped beside their shared electrical hub", () => {
  const motors = [1, 2, 3, 4].map((index) => ({
    id: `motor_${index}`,
    label: `Motor ${index}`,
    type: "Actuator",
    part_id: "motor-part",
    pins: ["A", "B", "C"],
  }));
  const state = architectureGraphToSchematicState(
    [
      { id: "hub", label: "Controller/driver", type: "Controller", pins: [
        "M1 A", "M1 B", "M1 C", "M2 A", "M2 B", "M2 C",
        "M3 A", "M3 B", "M3 C", "M4 A", "M4 B", "M4 C",
      ] },
      ...motors,
    ],
    motors.flatMap((motor, index) => ["A", "B", "C"].map((phase) => ({
      id: `m${index + 1}_${phase.toLowerCase()}`,
      from: "hub",
      to: motor.id,
      from_pin: `M${index + 1} ${phase}`,
      to_pin: phase,
      label: `M${index + 1}_PHASE_${phase}`,
      wire_kind: "power",
    }))),
    { materials: [{ id: "motor-part", quantity: 4, exact_part: "Matched motor" }] },
  );

  const motorParts = state.schematicParts.filter((part) => !part.visualOnly && part.physicalPartId === "motor-part");
  const hub = state.schematicParts.find((part) => !part.visualOnly && part.architectureNodeId === "hub");
  assert.equal(motorParts.length, 4);
  assert.equal(new Set(motorParts.map((part) => part.x)).size, 1);
  assert.ok(motorParts.every((part) => Math.abs(part.x - hub.x) < 700));
  assert.deepEqual(schematicLayoutDiagnostics(state).overlaps, []);
});

test("generated support components are placed near their target without colliding with primary parts", () => {
  const base = architectureGraphToSchematicState(
    [
      { id: "battery", label: "Battery", type: "Power Source", pins: ["+", "-"] },
      { id: "controller", label: "Controller", type: "Controller", pins: ["VCC", "GND"] },
      { id: "neighbor", label: "Neighbor", type: "Sensor", pins: ["VCC", "GND"] },
    ],
    [
      { id: "p1", from: "battery", to: "controller", from_pin: "+", to_pin: "VCC", label: "5V" },
      { id: "g1", from: "battery", to: "controller", from_pin: "-", to_pin: "GND", label: "GND" },
      { id: "p2", from: "controller", to: "neighbor", from_pin: "VCC", to_pin: "VCC", label: "5V" },
      { id: "g2", from: "controller", to: "neighbor", from_pin: "GND", to_pin: "GND", label: "GND" },
    ],
  );
  const controller = base.schematicParts.find((part) => part.architectureNodeId === "controller");
  const positiveTrace = base.traces.find((trace) => trace.sourceArchitectureEdgeId === "p1");
  const groundTrace = base.traces.find((trace) => trace.sourceArchitectureEdgeId === "g1");
  const positivePinId = positiveTrace.points.find((point) => point.pinId.startsWith(controller.id))?.pinId;
  const returnPinId = groundTrace.points.find((point) => point.pinId.startsWith(controller.id))?.pinId;
  const result = applySchematicSupportRequirements(base, [{
    id: "SUPPORT.DECOUPLING:controller:5v",
    kind: "decoupling",
    label: "100 nF",
    targetPartId: controller.id,
    positivePinId,
    returnPinId,
    positiveNetId: positiveTrace.netId,
    returnNetId: groundTrace.netId,
  }]);

  assert.equal(result.addedCount, 1);
  assert.deepEqual(schematicLayoutDiagnostics(result.state).overlaps, []);
  const capacitor = result.state.schematicParts.find((part) => part.generatedSupport);
  assert.ok(Math.abs(capacitor.x - controller.x) < 700);
  assert.ok(Math.abs(capacitor.y - controller.y) < 700);
});


test("layout v4 migration reclassifies stale generic power traces before adding rail symbols", () => {
  const legacy = {
    schemaVersion: 7,
    layoutEngineVersion: 2,
    generatedFromArchitecture: true,
    schematicParts: [
      {
        id: "battery",
        type: "blank_ic",
        architectureNodeId: "battery",
        label: "Battery",
        pins: [
          { number: "1", label: "BT2.0 +" },
          { number: "2", label: "BT2.0 -" },
        ],
        x: -300,
        y: 0,
      },
      {
        id: "controller",
        type: "blank_ic",
        architectureNodeId: "controller",
        label: "Controller/ESC",
        pins: [
          { number: "1", label: "BT+" },
          { number: "2", label: "GND" },
          { number: "3", label: "M1 A" },
        ],
        x: 0,
        y: 0,
      },
      {
        id: "motor",
        type: "blank_ic",
        architectureNodeId: "motor",
        label: "Motor",
        pins: [{ number: "1", label: "A" }],
        x: 300,
        y: 0,
      },
    ],
    traces: [
      {
        points: [{ pinId: "battery-pin-1" }, { pinId: "controller-pin-1" }],
        netId: "POWER:1",
        netClass: "POWER",
        fromPinLabel: "BT2.0 +",
        toPinLabel: "BT+",
        label: "BT2.0 red conductor",
      },
      {
        points: [{ pinId: "battery-pin-2" }, { pinId: "controller-pin-2" }],
        netId: "GND:1",
        netClass: "GND",
        fromPinLabel: "BT2.0 -",
        toPinLabel: "GND",
        label: "GND_COMMON",
      },
      {
        points: [{ pinId: "controller-pin-3" }, { pinId: "motor-pin-1" }],
        netId: "POWER:2",
        netClass: "POWER",
        fromPinLabel: "M1 A",
        toPinLabel: "A",
        label: "Motor load out",
      },
    ],
  };

  const upgraded = upgradeGeneratedSchematicLayout(legacy);
  const logical = upgraded.traces.filter((trace) => !trace.visualOnly);
  assert.equal(upgraded.layoutEngineVersion, 5);
  assert.equal(upgraded.visualNetLabelVersion, 3);
  assert.equal(logical.find((trace) => trace.netId === "POWER:1")?.netClass, "VBAT");
  assert.equal(logical.find((trace) => trace.netId === "POWER:2")?.netClass, "MOTOR_PHASE");
  assert.ok(upgraded.schematicParts.some((part) => part.visualOnly && part.type === "vcc"));
  assert.ok(!logical.find((trace) => trace.netId === "POWER:2")?.renderAsNetLabel);
});

test("classifies wireless ground-monitor relationships as RF rather than GND", async () => {
  const { canonicalNetClass } = await import("./architectureToSchematic.js");
  assert.equal(canonicalNetClass({
    label: "ANALOG_FPV_5G8",
    description: "Wireless video reaches the ground monitor",
    from_pin: "radiating element",
    to_pin: "RP-SMA antenna",
  }), "RF");
});

test("marks only over-the-air RF links as nonconductive relationships", () => {
  const wireless = architectureGraphToSchematicState(
    [
      { id: "tx", label: "Radio", type: "Communication", pins: ["antenna"] },
      { id: "rx", label: "Receiver", type: "Communication", pins: ["antenna"] },
    ],
    [{ id: "rf", from: "tx", to: "rx", from_pin: "antenna", to_pin: "antenna", label: "wireless 2.4GHz radio link" }],
  );
  const wirelessTrace = wireless.traces.find((trace) => !trace.visualOnly);
  assert.equal(wirelessTrace.netClass, "RF");
  assert.equal(wirelessTrace.nonConductiveRelationship, true);

  const coax = architectureGraphToSchematicState(
    [
      { id: "vtx", label: "VTX", type: "Communication", pins: ["MMCX"] },
      { id: "ant", label: "Antenna", type: "Communication", pins: ["MMCX"] },
    ],
    [{ id: "coax", from: "vtx", to: "ant", from_pin: "MMCX", to_pin: "MMCX", label: "MMCX coax" }],
  );
  const coaxTrace = coax.traces.find((trace) => !trace.visualOnly);
  assert.equal(coaxTrace.netClass, "RF");
  assert.equal(Boolean(coaxTrace.nonConductiveRelationship), false);
});

test("generated GND symbol terminal is exactly its declared pin target", async () => {
  const { generatedPartPinTargets } = await import("./architectureToSchematic.js");
  const targets = generatedPartPinTargets({ id: "gnd_1", type: "gnd", x: 96, y: 144, label: "GND" });
  assert.deepEqual(targets, [{
    id: "gnd_1-pin-1",
    partId: "gnd_1",
    number: "1",
    label: "GND",
    x: 96,
    y: 160,
    side: 0,
  }]);
});

test("reflow keeps generated power-symbol stubs clear of unrelated component keepouts", async () => {
  const {
    generatedPartPinTargets,
    generatedPartRoutingBounds,
    reflowSchematicState,
  } = await import("./architectureToSchematic.js");
  const { routeDirectNetLabelStub, routeIntersectsObstacles } = await import("./orthogonalRouter.js");

  const state = {
    schematicParts: [
      {
        id: "target",
        type: "blank_ic",
        label: "Video transmitter",
        pins: [
          { number: "1", label: "VIDEO" },
          { number: "2", label: "SA" },
          { number: "3", label: "VIN" },
          { number: "4", label: "GND" },
        ],
        x: 0,
        y: 0,
      },
      {
        id: "blocker",
        type: "blank_ic",
        label: "Large ESC",
        pins: Array.from({ length: 16 }, (_, index) => ({ number: String(index + 1), label: `P${index + 1}` })),
        x: -240,
        y: 0,
      },
      {
        id: "target_ground",
        type: "gnd",
        label: "GND",
        visualOnly: true,
        generatedNetLabel: true,
        targetPartId: "target",
        targetPinId: "target-pin-4",
        anchorPinId: "target-pin-4",
        anchorIndex: 0,
        x: -96,
        y: 96,
      },
      {
        id: "target_supply",
        type: "vcc",
        label: "VBAT",
        visualOnly: true,
        generatedNetLabel: true,
        targetPartId: "target",
        targetPinId: "target-pin-3",
        anchorPinId: "target-pin-3",
        anchorIndex: 0,
        x: -96,
        y: -96,
      },
    ],
    traces: [],
  };

  const reflowed = reflowSchematicState(state);
  const byId = new Map(reflowed.schematicParts.map((part) => [part.id, part]));
  const targetPins = new Map(generatedPartPinTargets(byId.get("target")).map((pin) => [pin.id, pin]));
  const blockerBounds = generatedPartRoutingBounds(byId.get("blocker"));
  const obstacles = [{
    x: blockerBounds.left,
    y: blockerBounds.top,
    width: blockerBounds.right - blockerBounds.left,
    height: blockerBounds.bottom - blockerBounds.top,
  }];

  for (const [symbolId, targetPinId] of [["target_ground", "target-pin-4"], ["target_supply", "target-pin-3"]]) {
    const symbolPin = generatedPartPinTargets(byId.get(symbolId))[0];
    const route = routeDirectNetLabelStub(targetPins.get(targetPinId), symbolPin);
    assert.ok(route.length >= 2);
    assert.equal(routeIntersectsObstacles(route, obstacles), false);
  }
});

test("schematic validation fingerprint changes when rendered route issues change", () => {
  const base = {
    schemaVersion: 1,
    schematicParts: [{ id: "p1", type: "ic", pins: [{ number: "1", label: "VIN" }] }],
    traces: [],
    conversionIssues: [],
    renderedRouteIssues: [],
  };
  const before = schematicValidationFingerprint(base);
  const after = schematicValidationFingerprint({
    ...base,
    renderedRouteIssues: [{
      id: "route-1",
      code: "SCHEMATIC.ROUTE_DANGLING",
      severity: "structural_blockers",
      subjectId: "trace-1",
      message: "Route endpoint is not snapped.",
      focus: { traceIndex: 0 },
    }],
  });
  assert.notEqual(after, before);
});

test("hydration restores stable endpoint anchors when persisted points lost pin IDs", () => {
  const hydrated = hydrateSchematicTrace({
    points: [{ x: 16, y: 32 }, { x: 80, y: 96 }],
    endpointAnchorIds: ["controller-pin-1", "sensor-pin-2"],
    netId: "UART:1",
  });
  assert.equal(hydrated[0].pinId, "controller-pin-1");
  assert.equal(hydrated.at(-1).pinId, "sensor-pin-2");
});

test("automatic reflow never changes a manually locked component", () => {
  const state = {
    schematicParts: [
      { id: "manual", type: "blank_ic", x: 432, y: -176, manual_position: true, layout_locked: true, placement_source: "manual", pins: [] },
      { id: "generated", type: "blank_ic", x: 40, y: 40, pins: [] },
    ],
    traces: [],
  };
  const reflowed = reflowSchematicState(state);
  assert.deepEqual(
    (({ x, y, manual_position, layout_locked }) => ({ x, y, manual_position, layout_locked }))(reflowed.schematicParts.find((part) => part.id === "manual")),
    { x: 432, y: -176, manual_position: true, layout_locked: true },
  );
});

test("support materialization preserves existing IDs, unrelated traces, and manual positions", () => {
  const state = {
    schematicParts: [
      {
        id: "camera", type: "blank_ic", x: 320, y: -96,
        manual_position: true, layout_locked: true, placement_source: "manual",
        pins: [{ number: "1", label: "5V" }, { number: "2", label: "GND" }],
      },
      { id: "unrelated", type: "connector", x: -240, y: 160, pins: [{ number: "1", label: "SIG" }] },
    ],
    traces: [{
      id: "trace_unrelated", traceId: "trace_unrelated", routeId: "route_trace_unrelated",
      points: [{ pinId: "unrelated-pin-1" }, { pinId: "camera-pin-1" }],
      endpointAnchorIds: ["unrelated-pin-1", "camera-pin-1"], netId: "5V", netClass: "POWER",
    }],
  };
  const result = applySchematicSupportRequirements(state, [{
    id: "SUPPORT.DECOUPLING:camera:5v", kind: "decoupling", label: "100 nF",
    targetPartId: "camera", positivePinId: "camera-pin-1", returnPinId: "camera-pin-2",
    positiveNetId: "5V", returnNetId: "GND",
  }]);
  const byId = new Map(result.state.schematicParts.map((part) => [part.id, part]));
  assert.equal(result.addedCount, 1);
  assert.deepEqual({ x: byId.get("camera").x, y: byId.get("camera").y }, { x: 320, y: -96 });
  assert.ok(byId.has("unrelated"));
  assert.ok(result.state.traces.some((trace) => trace.id === "trace_unrelated" && trace.netId === "5V"));
});

test("equivalent support already connected across the target rails is not duplicated", () => {
  const state = {
    schematicParts: [
      { id: "target", type: "blank_ic", pins: [{ number: "1", label: "5V" }, { number: "2", label: "GND" }] },
      { id: "existing_cap", type: "capacitor", label: "100 nF", pins: [{ number: "A" }, { number: "B" }] },
    ],
    traces: [
      { points: [{ pinId: "existing_cap-pin-A" }, { pinId: "target-pin-1" }], netId: "5V" },
      { points: [{ pinId: "existing_cap-pin-B" }, { pinId: "target-pin-2" }], netId: "GND" },
    ],
  };
  const result = applySchematicSupportRequirements(state, [{
    id: "SUPPORT.DECOUPLING:target:5v", kind: "decoupling", label: "100 nF",
    targetPartId: "target", positivePinId: "target-pin-1", returnPinId: "target-pin-2",
    positiveNetId: "5V", returnNetId: "GND",
  }]);
  assert.equal(result.addedCount, 0);
  assert.equal(result.state.schematicParts.filter((part) => part.type === "capacitor").length, 1);
});

test("AI semantic motor plan preserves canonical phase pins, commands, and serialization", () => {
  const motors = [1, 2, 3, 4];
  const phases = ["A", "B", "C"];
  const escPins = motors.flatMap((motor) => phases.map((phase) => ({ number: `M${motor}_${phase}`, label: `M${motor}_${phase}` })));
  const parts = [
    { id: "esc", source_component_ids: ["esc"], pins: [...escPins, ...motors.map((motor) => ({ number: `S${motor}`, label: `S${motor}` }))] },
    { id: "fc", source_component_ids: ["fc"], pins: motors.map((motor) => ({ number: `M${motor}`, label: `M${motor}` })) },
    ...motors.map((motor) => ({ id: `motor_${motor}`, source_component_ids: [`motor_${motor}`], pins: phases.map((phase) => ({ number: phase, label: phase })) })),
  ];
  const nets = motors.flatMap((motor) => [
    { id: `command_${motor}`, net_class: "CONTROL", endpoints: [{ part_id: "fc", pin: `M${motor}`, pin_number: `M${motor}` }, { part_id: "esc", pin: `S${motor}`, pin_number: `S${motor}` }] },
    ...phases.map((phase) => ({ id: `M${motor}_PHASE_${phase}`, net_class: "MOTOR_OUTPUT", endpoints: [{ part_id: "esc", pin: `M${motor}_${phase}`, pin_number: `M${motor}_${phase}` }, { part_id: `motor_${motor}`, pin: phase, pin_number: phase }] })),
  ]);
  const architecture = { components: [{ id: "esc", type: "Driver" }, { id: "fc", type: "Controller" }, ...motors.map((motor) => ({ id: `motor_${motor}`, type: "Actuator" }))] };
  const state = aiSchematicPlanToState({ parts, nets }, architecture);
  const esc = state.schematicParts.find((part) => part.id === "arch_esc");
  assert.equal(state.schematicParts.filter((part) => /^arch_motor_/.test(part.id)).length, 4);
  assert.deepEqual(escPins.map((pin) => pin.number).sort(), esc.pins.filter((pin) => /^M\d+_[ABC]$/.test(pin.number)).map((pin) => pin.number).sort());
  assert.equal(state.traces.filter((trace) => trace.netClass === "MOTOR_PHASE").length, 12);
  assert.equal(state.traces.filter((trace) => trace.points.some((point) => /^arch_esc-pin-S\d$/.test(point.pinId))).length, 4);
  assert.equal(state.traces.some((trace) => trace.points.some((point) => /^arch_esc-pin-(?:4|5|7|8|10|11|13|14)$/.test(point.pinId))), false);
  const reloaded = JSON.parse(JSON.stringify(serializeSchematicState(state)));
  assert.equal(reloaded.traces.filter((trace) => trace.netClass === "MOTOR_PHASE").length, 12);
  assert.equal(reloaded.traces.filter((trace) => trace.points.some((point) => /^arch_esc-pin-S\d$/.test(point.pinId))).length, 4);
  assert.deepEqual(reloaded.schematicParts.find((part) => part.id === "arch_esc").pins.map((pin) => pin.number), esc.pins.map((pin) => pin.number));
});


test("quantity-expanded motors sharing one source component stay distinct through editable conversion and serialization", () => {
  const motors = [1, 2, 3, 4];
  const phases = ["U", "V", "W"];
  const architecture = {
    components: [
      { id: "esc_4in1", label: "55A 4-in-1 ESC", type: "Driver", part_id: "esc_material" },
      { id: "motor_set_live", label: "Four 2207 Motors", type: "Actuator", part_id: "motor_material", quantity: 4 },
    ],
    materials: [
      { id: "esc_material", quantity: 1 },
      // Deliberately stale BOM quantity: explicit physical identity must still win.
      { id: "motor_material", quantity: 1 },
    ],
  };
  const escPins = motors.flatMap((motor) => phases.map((phase) => ({
    number: `M${motor} ${phase}`,
    label: `M${motor} ${phase}`,
  })));
  const parts = [
    {
      id: "esc_4in1",
      source_component_id: "esc_4in1",
      source_component_ids: ["esc_4in1"],
      pins: escPins,
    },
    ...motors.map((motor) => ({
      id: `motor_set_live_${motor}`,
      source_component_id: "motor_set_live",
      source_component_ids: ["motor_set_live"],
      source_instance_id: `motor_set_live_${motor}`,
      source_instance_index: motor,
      source_instance_count: 4,
      quantity_parent_id: "motor_set_live",
      pins: phases.map((phase) => ({ number: phase, label: phase, aliases: [`M${motor} ${phase}`] })),
    })),
  ];
  const nets = motors.flatMap((motor) => phases.map((phase) => ({
    id: `c08_esc_motors_${motor}_${phase}`,
    label: `M${motor} ${phase}`,
    net_class: "MOTOR_OUTPUT",
    source_connection_ids: ["c08_esc_motors"],
    endpoints: [
      { part_id: "esc_4in1", pin: `M${motor} ${phase}`, pin_number: `M${motor} ${phase}` },
      { part_id: `motor_set_live_${motor}`, pin: phase, pin_number: phase },
    ],
  })));

  const state = aiSchematicPlanToState({ parts, nets }, architecture);
  const motorParts = state.schematicParts.filter((part) => /^arch_motor_set_live_\d$/.test(part.id));
  assert.deepEqual(motorParts.map((part) => part.id).sort(), motors.map((motor) => `arch_motor_set_live_${motor}`));
  assert.deepEqual(motorParts.map((part) => part.architectureInstanceId).sort(), motors.map((motor) => `motor_set_live_${motor}`));
  assert.ok(motorParts.every((part) => part.architectureNodeId === "motor_set_live"));
  assert.ok(motorParts.every((part) => part.pins.map((pin) => pin.number).sort().join(",") === "U,V,W"));
  assert.equal(state.traces.filter((trace) => trace.netClass === "MOTOR_PHASE").length, 12);
  const motorPinIds = state.traces
    .filter((trace) => trace.netClass === "MOTOR_PHASE")
    .flatMap((trace) => trace.points.map((point) => point.pinId))
    .filter((pinId) => /^arch_motor_set_live_\d-pin-[UVW]$/.test(pinId));
  assert.equal(new Set(motorPinIds).size, 12);

  const reloaded = JSON.parse(JSON.stringify(serializeSchematicState(state)));
  assert.deepEqual(
    reloaded.schematicParts.filter((part) => /^arch_motor_set_live_\d$/.test(part.id)).map((part) => part.id).sort(),
    motors.map((motor) => `arch_motor_set_live_${motor}`),
  );
  assert.equal(reloaded.traces.filter((trace) => trace.netClass === "MOTOR_PHASE").length, 12);
});

test("multidisciplinary system-map nodes never become schematic parts or nets", () => {
  const canonicalNodes = [
    { id: "battery", label: "Battery", type: "Power Source", pins: ["+", "-"] },
    { id: "controller", label: "Controller", type: "Controller", pins: ["VIN", "GND"] },
  ];
  const canonicalEdges = [
    { id: "power", from: "battery", to: "controller", from_pin: "+", to_pin: "VIN", label: "VBAT", kind: "resource" },
  ];
  const state = architectureGraphToSchematicState(canonicalNodes, canonicalEdges, {
    title: "Mapped product",
    system_map: {
      version: 1,
      nodes: [
        { id: "req_runtime", domain: "requirements", kind: "requirement", label: "Two-hour runtime" },
        { id: "sw_safety", domain: "software", kind: "module", label: "Safety state machine" },
        { id: "mech_chassis", domain: "mechanical", kind: "chassis", label: "Chassis" },
      ],
      relationships: [
        { id: "trace", from: "req_runtime", to: "sw_safety", type: "requires", label: "Logical dependency" },
      ],
    },
  });

  const physicalParts = state.schematicParts.filter((part) => !part.visualOnly);
  assert.deepEqual(new Set(physicalParts.map((part) => part.architectureNodeId)), new Set(["battery", "controller"]));
  assert.equal(state.traces.filter((trace) => !trace.visualOnly).length, 1);
  assert.ok(!JSON.stringify(state).includes("req_runtime"));
  assert.ok(!JSON.stringify(state).includes("sw_safety"));
  assert.ok(!JSON.stringify(state).includes("mech_chassis"));
});


test("AI semantic schematic plans create explicit source/return wiring and support parts", () => {
  const architecture = {
    title: "AI power path",
    components: [
      { id: "battery", label: "Battery", type: "Power Source", layer: "power", pins: ["BAT+", "BAT-"] },
      { id: "switch", label: "Main switch", type: "Power Distribution", layer: "power", pins: ["IN", "OUT"] },
      { id: "controller", label: "Controller", type: "Controller", layer: "compute", pins: ["VIN", "GND", "SDA"] },
    ],
    materials: [],
  };
  const plan = {
    schema_version: "1.0",
    title: "AI power path",
    parts: [
      { id: "battery", source_component_ids: ["battery"], label: "Battery", symbol_type: "blank_ic", pins: [{ number: "BAT+", label: "BAT+" }, { number: "BAT-", label: "BAT-" }] },
      { id: "switch", source_component_ids: ["switch"], label: "Main switch", symbol_type: "switch", pins: [{ number: "IN", label: "IN" }, { number: "OUT", label: "OUT" }] },
      { id: "controller", source_component_ids: ["controller"], label: "Controller", symbol_type: "blank_ic", pins: [{ number: "VIN", label: "VIN" }, { number: "GND", label: "GND" }, { number: "SDA", label: "SDA" }] },
      { id: "c_controller", source_component_ids: [], source_kind: "ai_support_network", support_kind: "decoupling", placement_group: "support", label: "100 nF", value: "100 nF provisional", symbol_type: "capacitor", pins: [{ number: "A", label: "A" }, { number: "B", label: "B" }], evidence_basis: "Controller has explicit supply and ground pins." },
    ],
    nets: [
      { id: "vbat", label: "VBAT", net_class: "BATTERY", endpoints: [{ part_id: "battery", pin: "BAT+" }, { part_id: "switch", pin: "IN" }] },
      { id: "switched", label: "SWITCHED", net_class: "POWER", endpoints: [{ part_id: "switch", pin: "OUT" }, { part_id: "controller", pin: "VIN" }, { part_id: "c_controller", pin: "A" }] },
      { id: "ground", label: "GND", net_class: "GND", endpoints: [{ part_id: "battery", pin: "BAT-" }, { part_id: "controller", pin: "GND" }, { part_id: "c_controller", pin: "B" }] },
    ],
    diagnostics: { unconnected_parts: [] },
    support_decisions: [{ kind: "decoupling", target_ids: ["controller"], decision: "Add local capacitor" }],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  const physicalParts = state.schematicParts.filter((part) => !part.visualOnly);
  const byArchitectureId = new Map(physicalParts.map((part) => [part.architectureInstanceId, part]));
  assert.equal(state.schematicGenerationMode, "ai_semantic_netlist");
  assert.equal(state.generatedByAi, true);
  assert.equal(physicalParts.length, 4);
  assert.equal(byArchitectureId.get("c_controller").type, "capacitor");
  const logicalTraces = state.traces.filter((trace) => !trace.visualOnly);
  assert.ok(logicalTraces.some((trace) => trace.fromArchitectureInstanceId === "battery" && trace.toArchitectureInstanceId === "switch"));
  assert.ok(logicalTraces.some((trace) => trace.fromArchitectureInstanceId === "battery" && trace.toArchitectureInstanceId === "controller"));
  assert.ok(state.schematicParts.some((part) => part.visualOnly && part.generatedNetLabel));
  assert.ok(logicalTraces.some((trace) => trace.fromArchitectureInstanceId === "switch" && trace.toArchitectureInstanceId === "c_controller"));
});

test("nonconductive relationships never merge with conductive RF feed nets", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "radio", label: "Radio module", type: "Communication", pins: ["RF"] },
      { id: "antenna", label: "Antenna", type: "Communication", pins: ["RF"] },
      { id: "remote", label: "Remote receiver", type: "Communication", pins: ["ANT"] },
    ],
    [
      { id: "coax", from: "radio", to: "antenna", from_pin: "RF", to_pin: "RF", label: "MMCX coax RF" },
      { id: "air", from: "antenna", to: "remote", from_pin: "RF", to_pin: "ANT", label: "wireless over-the-air radio link" },
    ],
    { useVisualNetLabels: false },
  );

  const coax = state.traces.find((trace) => trace.sourceArchitectureEdgeId === "coax");
  const air = state.traces.find((trace) => trace.sourceArchitectureEdgeId === "air");
  assert.ok(coax);
  assert.ok(air);
  assert.notEqual(coax.netId, air.netId);
  assert.equal(Boolean(coax.nonConductiveRelationship), false);
  assert.equal(air.nonConductiveRelationship, true);
  assert.equal(
    state.sourceGraph.edges.find((edge) => edge.id === "air")?.nonConductiveRelationship,
    true,
  );
});

test("module-level metadata distinguishes complete assemblies from bare ICs", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "module", label: "Camera module", type: "Sensor", pins: ["5V", "GND", "VIDEO"] },
      { id: "chip", label: "Sensor IC", type: "Sensor", pins: ["VDD", "GND", "OUT"] },
      { id: "source", label: "Supply", type: "Power Source", pins: ["5V", "GND"] },
    ],
    [
      { id: "m5", from: "source", to: "module", from_pin: "5V", to_pin: "5V" },
      { id: "mg", from: "source", to: "module", from_pin: "GND", to_pin: "GND" },
      { id: "c5", from: "source", to: "chip", from_pin: "5V", to_pin: "VDD" },
      { id: "cg", from: "source", to: "chip", from_pin: "GND", to_pin: "GND" },
    ],
    { useVisualNetLabels: false },
  );
  const modulePart = state.schematicParts.find((part) => part.architectureNodeId === "module");
  const chipPart = state.schematicParts.find((part) => part.architectureNodeId === "chip");
  assert.equal(modulePart.moduleLevel, true);
  assert.equal(chipPart.moduleLevel, false);
});


test("generated discrete symbols preserve canonical declared pin IDs", () => {
  const switchPart = {
    id: "arch_power_stop",
    type: "switch",
    x: 160,
    y: 80,
    pins: [
      { number: "1", label: "IN", function: "line_in" },
      { number: "2", label: "OUT", function: "line_out" },
    ],
  };
  const pins = generatedPartPinTargets(switchPart);
  assert.deepEqual(pins.map((pin) => pin.id), ["arch_power_stop-pin-1", "arch_power_stop-pin-2"]);
  assert.deepEqual(pins.map((pin) => pin.label), ["IN", "OUT"]);
  assert.ok(pins.every((pin) => pin.partId === "arch_power_stop"));
});

test("semantic net classes keep rover power, motor outputs, and motor UART commands distinct", () => {
  assert.equal(canonicalNetClass({ netClass: "POWER", label: "24V_SW", description: "Powers the motor driver" }), "24V");
  assert.equal(canonicalNetClass({ netClass: "MOTOR_OUTPUT", label: "M1A", from_pin: "M1A", to_pin: "A" }), "MOTOR_PHASE");
  assert.equal(canonicalNetClass({ netClass: "UART", label: "MOTOR_PACKET_TX", description: "Commands the motor driver" }), "UART");
});

test("AI rover switch endpoints resolve to the same canonical pin targets used by traces", () => {
  const plan = {
    parts: [
      { id: "battery", symbol_type: "blank_ic", pins: [{ number: "1", label: "BAT+" }, { number: "2", label: "BAT-" }] },
      { id: "fuse", symbol_type: "blank_ic", pins: [{ number: "1", label: "A" }, { number: "2", label: "B" }] },
      { id: "stop", symbol_type: "switch", pins: [{ number: "1", label: "IN" }, { number: "2", label: "OUT" }] },
      { id: "driver", symbol_type: "blank_ic", pins: [{ number: "1", label: "B+" }, { number: "2", label: "B-" }] },
    ],
    nets: [
      { id: "raw", label: "VBAT_RAW", net_class: "BATTERY", endpoints: [{ part_id: "battery", pin: "BAT+" }, { part_id: "fuse", pin: "A" }] },
      { id: "fused", label: "VBAT_FUSED", net_class: "POWER", endpoints: [{ part_id: "fuse", pin: "B" }, { part_id: "stop", pin: "IN" }] },
      { id: "switched", label: "24V_SW", net_class: "POWER", endpoints: [{ part_id: "stop", pin: "OUT" }, { part_id: "driver", pin: "B+" }] },
    ],
  };
  const architecture = { components: [
    { id: "battery", type: "Power Source" },
    { id: "fuse", type: "Passive" },
    { id: "stop", type: "Power Distribution" },
    { id: "driver", type: "Driver" },
  ] };
  const state = aiSchematicPlanToState(plan, architecture);
  const switchPart = state.schematicParts.find((part) => part.architectureInstanceId === "stop");
  const targetIds = new Set(generatedPartPinTargets(switchPart).map((pin) => pin.id));
  const switchTracePinIds = state.traces
    .flatMap((trace) => trace.points.map((point) => point.pinId))
    .filter((pinId) => pinId.startsWith(`${switchPart.id}-pin-`));
  assert.deepEqual(new Set(switchTracePinIds), targetIds);
  assert.ok(targetIds.has(`${switchPart.id}-pin-1`));
  assert.ok(targetIds.has(`${switchPart.id}-pin-2`));
});


test("AI semantic schematics use local labels only for shared fanout nets", () => {
  const architecture = {
    title: "FPV system",
    components: [
      { id: "battery", label: "6S flight battery", type: "Power Source", layer: "power", pins: ["+", "-"] },
      { id: "controller", label: "Flight controller", type: "Controller", layer: "compute", pins: ["VBAT", "GND"] },
    ],
  };
  const plan = {
    schema_version: "1.0",
    parts: [
      { id: "battery", source_component_ids: ["battery"], symbol_type: "connector" },
      { id: "controller", source_component_ids: ["controller"], symbol_type: "blank_ic" },
    ],
    nets: [
      { id: "vbat", label: "VBAT", net_class: "VBAT", endpoints: [{ part_id: "battery", pin: "+" }, { part_id: "controller", pin: "VBAT" }] },
      { id: "gnd", label: "GND", net_class: "GND", endpoints: [{ part_id: "battery", pin: "-" }, { part_id: "controller", pin: "GND" }] },
    ],
  };
  const generated = aiSchematicPlanToState(plan, architecture);
  assert.equal(generated.visualNetLabelMode, "auto");
  assert.ok(!generated.schematicParts.some((part) => part.visualOnly && part.generatedNetLabel));
  assert.ok(generated.traces.filter((trace) => !trace.visualOnly).every((trace) => !trace.renderAsNetLabel));

  const contaminated = {
    ...generated,
    layoutEngineVersion: 4,
    visualNetLabelVersion: 2,
    schematicParts: [
      ...generated.schematicParts,
      { id: "netlabel_fake", type: "gnd", visualOnly: true, generatedNetLabel: true, x: 400, y: 400 },
    ],
    traces: [
      ...generated.traces.map((trace) => ({ ...trace, renderAsNetLabel: true })),
      { visualOnly: true, netLabelTrace: true, points: [], netId: "GND:1" },
    ],
  };
  const upgraded = upgradeGeneratedSchematicLayout(contaminated);
  assert.equal(upgraded.visualNetLabelMode, "auto");
  assert.ok(!upgraded.schematicParts.some((part) => part.generatedNetLabel));
  assert.ok(!upgraded.traces.some((trace) => trace.netLabelTrace));
  assert.ok(upgraded.traces.every((trace) => !trace.renderAsNetLabel));
});

test("domain helpers classify separate wired subsystems without treating wireless links as copper", () => {
  const parts = [
    { id: "aircraft", label: "Flight controller", type: "blank_ic", pins: [{ number: "1" }] },
    { id: "flight_battery", label: "6S battery", type: "connector", pins: [{ number: "1" }] },
    { id: "radio", label: "Pilot ELRS radio", type: "blank_ic", pins: [{ number: "1" }] },
    { id: "radio_cells", label: "Transmitter battery", type: "connector", pins: [{ number: "1" }] },
  ];
  const traces = [
    { points: [{ pinId: "flight_battery-pin-1" }, { pinId: "aircraft-pin-1" }] },
    { points: [{ pinId: "radio_cells-pin-1" }, { pinId: "radio-pin-1" }] },
    { points: [{ pinId: "radio-pin-1" }, { pinId: "aircraft-pin-1" }], wirelessLink: true },
  ];
  const domains = deriveSchematicDomains(parts, traces);
  assert.equal(domains.length, 2);
  assert.ok(domains.some((domain) => domain.label === "Aircraft electrical system"));
  assert.ok(domains.some((domain) => domain.label === "Pilot radio"));
  const stripped = stripGeneratedNetLabels({ schematicParts: parts, traces });
  assert.equal(stripped.visualNetLabelMode, "off");
});

test("complete catalog IC symbols preserve every physical header pin and grow with pin count", () => {
  const pins = [
    ...Array.from({ length: 19 }, (_, index) => ({
      number: `J2-${index + 1}`,
      label: index === 13 ? "GND" : `L${index + 1}`,
      display_side: "left",
      catalog_pin: true,
    })),
    ...Array.from({ length: 19 }, (_, index) => ({
      number: `J3-${index + 1}`,
      label: index === 0 || index === 6 ? "GND" : `R${index + 1}`,
      display_side: "right",
      catalog_pin: true,
    })),
  ];
  const state = aiSchematicPlanToState({
    title: "ESP32 full symbol",
    parts: [{
      id: "esp32_controller",
      source_component_ids: ["esp32_controller"],
      label: "ESP32-DevKitC V4",
      symbol_type: "blank_ic",
      pins,
      pin_catalog_complete: true,
      pin_catalog_pin_count: 38,
    }],
    nets: [],
  }, {
    components: [{ id: "esp32_controller", label: "ESP32-DevKitC V4", type: "Controller" }],
  });
  const part = state.schematicParts.find((item) => item.architectureNodeId === "esp32_controller");
  assert.equal(part.pins.length, 38);
  assert.equal(part.pins.filter((pin) => pin.label === "GND").length, 3);
  assert.equal(part.pinCatalogComplete, true);
  const targets = generatedPartPinTargets(part);
  assert.equal(targets.length, 38);
  assert.ok(Math.max(...targets.map((pin) => pin.y)) - Math.min(...targets.map((pin) => pin.y)) > 500);
});

test("protected power chains stay ordered inline and shared ground uses the distribution hub", () => {
  const architecture = {
    title: "Protected rover power",
    components: [
      { id: "battery", label: "24 V battery", type: "Power Source", pins: ["BAT+", "BAT-"] },
      { id: "fuse", label: "40 A fuse", type: "Passive", pins: ["IN", "OUT"] },
      { id: "disconnect", label: "Emergency disconnect", type: "Power Distribution", pins: ["BAT_IN", "VBAT_SW_OUT"] },
      { id: "distribution", label: "Fused distribution", type: "Power Distribution", pins: ["POS_IN", "GND_BUS", "MOTOR_OUT"] },
      { id: "driver", label: "Motor driver", type: "Driver", pins: ["B+", "B-"] },
    ],
  };
  const chainId = "power_chain_main";
  const plan = {
    title: "Protected rover power",
    parts: architecture.components.map((component) => ({
      id: component.id,
      label: component.label,
      source_component_ids: [component.id],
      symbol_type: "blank_ic",
      pins: component.pins,
    })),
    nets: [
      { id: "c01", label: "VBAT_RAW", net_class: "VBAT", routing_hint: "series_inline", topology_role: "series_power_segment", critical_route: true, power_chain_id: chainId, power_chain_index: 0, source_connection_ids: ["c01"], endpoints: [{ part_id: "battery", pin: "BAT+" }, { part_id: "fuse", pin: "IN" }] },
      { id: "c02", label: "VBAT_FUSED", net_class: "VBAT", routing_hint: "series_inline", topology_role: "series_power_segment", critical_route: true, power_chain_id: chainId, power_chain_index: 1, source_connection_ids: ["c02"], endpoints: [{ part_id: "fuse", pin: "OUT" }, { part_id: "disconnect", pin: "BAT_IN" }] },
      { id: "c03", label: "VBAT_SW", net_class: "VBAT", routing_hint: "series_inline", topology_role: "series_power_segment", critical_route: true, power_chain_id: chainId, power_chain_index: 2, source_connection_ids: ["c03"], endpoints: [{ part_id: "disconnect", pin: "VBAT_SW_OUT" }, { part_id: "distribution", pin: "POS_IN" }] },
      { id: "gnd", label: "GND", net_class: "GND", routing_hint: "shared_return_bus", preferred_hub_part_id: "distribution", source_connection_ids: ["c04", "c06"], endpoints: [{ part_id: "battery", pin: "BAT-" }, { part_id: "distribution", pin: "GND_BUS" }, { part_id: "driver", pin: "B-" }] },
      { id: "drive", label: "VBAT_MOTOR", net_class: "VBAT", endpoints: [{ part_id: "distribution", pin: "MOTOR_OUT" }, { part_id: "driver", pin: "B+" }] },
    ],
  };

  const state = reflowSchematicState(aiSchematicPlanToState(plan, architecture));
  const byInstance = new Map(state.schematicParts.map((part) => [part.architectureInstanceId, part]));
  const ordered = ["battery", "fuse", "disconnect", "distribution"].map((id) => byInstance.get(id));
  assert.ok(ordered.every(Boolean));
  assert.deepEqual(ordered.map((part) => part.powerChainOrder), [0, 1, 2, 3]);
  assert.ok(ordered.every((part) => part.y === ordered[0].y));
  assert.ok(ordered.every((part, index) => index === 0 || part.x > ordered[index - 1].x));

  const fuseOutputTrace = state.traces.find((trace) => trace.sourceConnectionIds?.includes("c02"));
  assert.equal(fuseOutputTrace.routingHint, "series_inline");
  assert.equal(fuseOutputTrace.criticalRoute, true);
  const fusePart = byInstance.get("fuse");
  const disconnectPart = byInstance.get("disconnect");
  assert.deepEqual(fuseOutputTrace.points.map((point) => point.pinId), [
    `${fusePart.id}-pin-2`,
    `${disconnectPart.id}-pin-1`,
  ]);

  const groundTraces = state.traces.filter((trace) => !trace.visualOnly && trace.aiSourceNetId === "gnd");
  const distributionPart = byInstance.get("distribution");
  assert.equal(groundTraces.length, 2);
  assert.ok(groundTraces.every((trace) => trace.points.at(-1).pinId.startsWith(`${distributionPart.id}-pin-`)));
});

test("semantic conversion preserves merged power-chain segments and renders shared buses leaf-to-hub", () => {
  const architecture = {
    title: "Protected bus",
    components: [
      { id: "battery", label: "Battery", type: "Power Source", pins: ["BAT+"] },
      { id: "fuse", label: "Fuse", type: "Passive", pins: ["IN", "OUT"] },
      { id: "contactor", label: "Contactor", type: "Power Distribution", pins: ["B+"] },
      { id: "coil", label: "Coil branch", type: "Actuator", pins: ["IN"] },
      { id: "hub", label: "Ground bus", type: "Power Distribution", pins: ["GND"] },
      { id: "load_a", label: "Load A", type: "Sensor", pins: ["GND"] },
      { id: "load_b", label: "Load B", type: "Sensor", pins: ["GND"] },
    ],
    connections: [
      { id: "c01", from: "battery", to: "fuse", from_pin: "BAT+", to_pin: "IN" },
      { id: "c02", from: "fuse", to: "contactor", from_pin: "OUT", to_pin: "B+" },
      { id: "c03", from: "fuse", to: "coil", from_pin: "OUT", to_pin: "IN" },
    ],
  };
  const plan = {
    title: "Protected bus",
    parts: architecture.components.map((component) => ({
      id: component.id,
      label: component.label,
      source_component_id: component.id,
      source_component_ids: [component.id],
      pins: component.pins.map((label, index) => ({ number: String(index + 1), label })),
    })),
    nets: [
      {
        id: "power_in",
        label: "VBAT",
        net_class: "POWER",
        endpoints: [{ part_id: "battery", pin: "BAT+" }, { part_id: "fuse", pin: "IN" }],
        source_connection_ids: ["c01"],
        power_chain_segments: [{ source_connection_id: "c01", power_chain_id: "chain", power_chain_index: 0, from_part_id: "battery", to_part_id: "fuse" }],
      },
      {
        id: "fuse_out",
        label: "VBAT_FUSED",
        net_class: "POWER",
        endpoints: [{ part_id: "fuse", pin: "OUT" }, { part_id: "contactor", pin: "B+" }, { part_id: "coil", pin: "IN" }],
        source_connection_ids: ["c02", "c03"],
        power_chain_segments: [{ source_connection_id: "c02", power_chain_id: "chain", power_chain_index: 1, from_part_id: "fuse", to_part_id: "contactor" }],
      },
      {
        id: "gnd",
        label: "GND",
        net_class: "GND",
        preferred_hub_part_id: "hub",
        endpoints: [{ part_id: "hub", pin: "GND" }, { part_id: "load_a", pin: "GND" }, { part_id: "load_b", pin: "GND" }],
        source_connection_ids: [],
      },
    ],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  const mainSegments = state.traces.filter((trace) => trace.criticalRoute);
  assert.equal(mainSegments.length, 2);
  assert.deepEqual(mainSegments.map((trace) => trace.powerChainIndex).sort(), [0, 1]);
  assert.ok(mainSegments.every((trace) => trace.preserveEndpointContinuity));
  const fuseToContactor = mainSegments.find((trace) => trace.powerChainIndex === 1);
  assert.deepEqual(fuseToContactor.sourceConnectionIds, ["c02"]);

  const sharedBranches = state.traces.filter((trace) => !trace.visualOnly && (trace.netId === "GND:1" || trace.aiSourceNetId === "gnd"));
  assert.equal(sharedBranches.length, 2);
  assert.ok(sharedBranches.every((trace) => trace.points.at(-1).pinId.startsWith("arch_hub-pin-")));
  assert.ok(sharedBranches.every((trace) => trace.preserveEndpointContinuity));
});

test("semantic conversion preserves distinct regulator input and output return terminals", () => {
  const architecture = {
    title: "Buck terminal identity",
    components: [
      { id: "battery", label: "Battery", type: "Power Source", pins: ["BAT+", "BAT-"] },
      { id: "buck", label: "5 V buck", type: "Regulator", pins: ["IN+", "IN-", "OUT+", "OUT-"] },
      { id: "controller", label: "Controller", type: "Controller", pins: ["5V", "GND"] },
      { id: "sensor", label: "Sensor", type: "Sensor", pins: ["5V", "GND"] },
    ],
    connections: [
      { id: "input_return", from: "battery", to: "buck", from_pin: "BAT-", to_pin: "IN-" },
      { id: "controller_return", from: "buck", to: "controller", from_pin: "OUT-", to_pin: "GND" },
      { id: "sensor_return", from: "buck", to: "sensor", from_pin: "OUT-", to_pin: "GND" },
    ],
  };
  const plan = {
    title: architecture.title,
    parts: architecture.components.map((component) => ({
      id: component.id,
      label: component.label,
      source_component_id: component.id,
      source_component_ids: [component.id],
      pins: component.pins.map((label, index) => ({ number: String(index + 1), label })),
    })),
    nets: [{
      id: "gnd",
      label: "GND_COMMON",
      net_class: "GND",
      endpoints: [
        { part_id: "battery", pin: "BAT-", pin_number: "2" },
        { part_id: "buck", pin: "IN-", pin_number: "2" },
        { part_id: "buck", pin: "OUT-", pin_number: "4" },
        { part_id: "controller", pin: "GND", pin_number: "2" },
        { part_id: "sensor", pin: "GND", pin_number: "2" },
      ],
      source_connection_ids: ["input_return", "controller_return", "sensor_return"],
      connection_segments: [
        { source_connection_id: "input_return", from_part_id: "battery", from_pin: "BAT-", from_pin_number: "2", to_part_id: "buck", to_pin: "IN-", to_pin_number: "2" },
        { source_connection_id: "controller_return", from_part_id: "buck", from_pin: "OUT-", from_pin_number: "4", to_part_id: "controller", to_pin: "GND", to_pin_number: "2" },
        { source_connection_id: "sensor_return", from_part_id: "buck", from_pin: "OUT-", from_pin_number: "4", to_part_id: "sensor", to_pin: "GND", to_pin_number: "2" },
      ],
    }],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  const buck = state.schematicParts.find((part) => part.architectureInstanceId === "buck");
  assert.ok(buck);
  const inputReturnId = `${buck.id}-pin-2`;
  const outputReturnId = `${buck.id}-pin-4`;
  const inputTrace = state.traces.find((trace) => trace.sourceConnectionIds?.includes("input_return"));
  const controllerTrace = state.traces.find((trace) => trace.sourceConnectionIds?.includes("controller_return"));
  const sensorTrace = state.traces.find((trace) => trace.sourceConnectionIds?.includes("sensor_return"));
  assert.ok(inputTrace.points.some((point) => point.pinId === inputReturnId));
  assert.ok(controllerTrace.points.some((point) => point.pinId === outputReturnId));
  assert.ok(sensorTrace.points.some((point) => point.pinId === outputReturnId));
  assert.notEqual(inputReturnId, outputReturnId);
});

test("dense semantic groups receive a deterministic final collision-free packing", () => {
  const components = [
    { id: "motor_driver", label: "Sabertooth dual motor driver", type: "Driver", layer: "actuator", part_id: "motor_driver", pins: ["B+", "B-", "S1", "S2", "M1A", "M1B", "M2A", "M2B"], quantity: 1 },
    { id: "level_shifter", label: "5 V PWM buffer", type: "Communication", layer: "communication", part_id: "level_shifter", pins: ["5V", "GND", "A_IN", "A_OUT", "B_IN", "B_OUT"], quantity: 1 },
    { id: "front_right_sensor", label: "Front-right ToF sensor", type: "Sensor", layer: "sensor", part_id: "front_right_sensor", pins: ["VIN", "GND", "SDA", "SCL", "XSHUT"], quantity: 1 },
    { id: "right_motor", label: "Right drive motor", type: "Actuator", layer: "actuator", part_id: "right_motor", pins: ["M+", "M-", "SHAFT"], quantity: 1 },
    { id: "start_button", label: "Start button", type: "Passive", layer: "compute", part_id: "start_button", pins: ["NO", "COM"], quantity: 1 },
  ];
  const connections = [
    { id: "c17", from: "level_shifter", to: "motor_driver", from_pin: "A_OUT", to_pin: "S1", label: "PWM_LEFT_5V", kind: "control", wire_kind: "data", direction: "output" },
    { id: "c19", from: "level_shifter", to: "motor_driver", from_pin: "B_OUT", to_pin: "S2", label: "PWM_RIGHT_5V", kind: "control", wire_kind: "data", direction: "output" },
    { id: "c22", from: "motor_driver", to: "right_motor", from_pin: "M2A", to_pin: "M+", label: "RIGHT_MOTOR_A", kind: "resource", wire_kind: "power", direction: "output" },
    { id: "c23", from: "motor_driver", to: "right_motor", from_pin: "M2B", to_pin: "M-", label: "RIGHT_MOTOR_B", kind: "resource", wire_kind: "power", direction: "output" },
  ];
  const part = (component) => ({
    id: component.id,
    label: component.label,
    symbol_type: "blank_ic",
    source_component_id: component.id,
    source_component_ids: [component.id],
    pins: component.pins.map((label, index) => ({ number: String(index + 1), label })),
  });
  const segment = (id, from, fromPin, fromNumber, to, toPin, toNumber) => ({
    source_connection_id: id,
    from_part_id: from,
    from_pin: fromPin,
    from_pin_number: String(fromNumber),
    to_part_id: to,
    to_pin: toPin,
    to_pin_number: String(toNumber),
  });
  const plan = {
    schema_version: "1",
    title: "Dense rover control group",
    parts: components.map(part),
    support_decisions: [],
    nets: [
      {
        id: "arch_c11",
        label: "GND_COMMON",
        net_class: "POWER",
        endpoints: [
          { part_id: "level_shifter", pin: "GND", pin_number: "2" },
          { part_id: "front_right_sensor", pin: "GND", pin_number: "2" },
          { part_id: "start_button", pin: "COM", pin_number: "2" },
        ],
        source_connection_ids: ["c11"],
        connection_segments: [],
        power_chain_segments: [],
      },
      {
        id: "arch_c17",
        label: "PWM_LEFT_5V",
        net_class: "DATA",
        endpoints: [{ part_id: "level_shifter", pin: "A_OUT", pin_number: "4" }, { part_id: "motor_driver", pin: "S1", pin_number: "3" }],
        source_connection_ids: ["c17"],
        connection_segments: [segment("c17", "level_shifter", "A_OUT", 4, "motor_driver", "S1", 3)],
        power_chain_segments: [],
      },
      {
        id: "arch_c19",
        label: "PWM_RIGHT_5V",
        net_class: "DATA",
        endpoints: [{ part_id: "level_shifter", pin: "B_OUT", pin_number: "6" }, { part_id: "motor_driver", pin: "S2", pin_number: "4" }],
        source_connection_ids: ["c19"],
        connection_segments: [segment("c19", "level_shifter", "B_OUT", 6, "motor_driver", "S2", 4)],
        power_chain_segments: [],
      },
      {
        id: "arch_c22",
        label: "RIGHT_MOTOR_A",
        net_class: "MOTOR_OUTPUT",
        endpoints: [{ part_id: "motor_driver", pin: "M2A", pin_number: "7" }, { part_id: "right_motor", pin: "M+", pin_number: "1" }],
        source_connection_ids: ["c22"],
        connection_segments: [segment("c22", "motor_driver", "M2A", 7, "right_motor", "M+", 1)],
        power_chain_segments: [],
      },
      {
        id: "arch_c23",
        label: "RIGHT_MOTOR_B",
        net_class: "MOTOR_OUTPUT",
        endpoints: [{ part_id: "motor_driver", pin: "M2B", pin_number: "8" }, { part_id: "right_motor", pin: "M-", pin_number: "2" }],
        source_connection_ids: ["c23"],
        connection_segments: [segment("c23", "motor_driver", "M2B", 8, "right_motor", "M-", 2)],
        power_chain_segments: [],
      },
    ],
  };

  const state = aiSchematicPlanToState(plan, { title: plan.title, components, connections });
  assert.deepEqual(schematicLayoutDiagnostics(state).overlaps, []);
});

test("local ESC bulk capacitor stays beside the ESC with explicit canonical-net wiring", () => {
  const architecture = {
    title: "FPV power input",
    components: [
      { id: "battery", label: "6S battery", type: "Power Source", layer: "power", pins: ["VBAT", "GND"] },
      { id: "esc", label: "4-in-1 ESC", type: "Driver", layer: "actuator", pins: ["VBAT", "GND", "M1"] },
      { id: "input_capacitor", label: "ESC input capacitor", type: "Passive", layer: "power", pins: ["+", "-"] },
    ],
  };
  const plan = {
    schema_version: "1.0",
    parts: [
      { id: "battery", source_component_ids: ["battery"], label: "6S battery", symbol_type: "blank_ic", pins: [{ number: "1", label: "VBAT" }, { number: "2", label: "GND" }] },
      { id: "esc", source_component_ids: ["esc"], label: "4-in-1 ESC", symbol_type: "blank_ic", pins: [{ number: "1", label: "VBAT" }, { number: "2", label: "GND" }, { number: "3", label: "M1" }] },
      {
        id: "input_capacitor",
        source_component_ids: ["input_capacitor"],
        label: "ESC input capacitor",
        symbol_type: "capacitor",
        pins: [{ number: "1", label: "+" }, { number: "2", label: "-" }],
        topology_role: "local_parallel_support",
        render_policy: "explicit_wire",
        target_part_id: "esc",
        target_pin_ids: ["1", "2"],
        support_pin_ids: ["1", "2"],
        local_support_net_ids: ["vbat_6s", "gnd_power"],
        placement_constraints: { adjacent_to: "esc", maximum_distance_grid: 10 },
      },
    ],
    nets: [
      {
        id: "vbat_6s",
        label: "VBAT_6S",
        net_class: "VBAT",
        endpoints: [
          { part_id: "battery", pin: "VBAT", pin_number: "1" },
          { part_id: "esc", pin: "VBAT", pin_number: "1" },
          { part_id: "input_capacitor", pin: "+", pin_number: "1" },
        ],
        render_segments: [{
          id: "cap_vbat",
          support_part_id: "input_capacitor",
          target_part_id: "esc",
          from_part_id: "input_capacitor",
          from_pin: "+",
          from_pin_number: "1",
          to_part_id: "esc",
          to_pin: "VBAT",
          to_pin_number: "1",
          render_policy: "explicit_wire",
          topology_role: "local_parallel_support",
          required_rendered_route: true,
        }],
      },
      {
        id: "gnd_power",
        label: "GND",
        net_class: "GND",
        endpoints: [
          { part_id: "battery", pin: "GND", pin_number: "2" },
          { part_id: "esc", pin: "GND", pin_number: "2" },
          { part_id: "input_capacitor", pin: "-", pin_number: "2" },
        ],
        render_segments: [{
          id: "cap_gnd",
          support_part_id: "input_capacitor",
          target_part_id: "esc",
          from_part_id: "input_capacitor",
          from_pin: "-",
          from_pin_number: "2",
          to_part_id: "esc",
          to_pin: "GND",
          to_pin_number: "2",
          render_policy: "explicit_wire",
          topology_role: "local_parallel_support",
          required_rendered_route: true,
        }],
      },
    ],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  assert.deepEqual(state.renderedSemanticIssues, []);
  const physical = state.schematicParts.filter((part) => !part.visualOnly);
  const capacitor = physical.find((part) => part.architectureInstanceId === "input_capacitor");
  const esc = physical.find((part) => part.architectureInstanceId === "esc");
  assert.equal(capacitor.targetPartId, esc.id);
  assert.ok(Math.hypot(capacitor.x - esc.x, capacitor.y - esc.y) < 400);

  const capacitorTraces = state.traces.filter((trace) =>
    !trace.visualOnly && trace.points.some((point) => point.pinId.startsWith(`${capacitor.id}-pin-`))
  );
  assert.equal(capacitorTraces.length, 2);
  assert.deepEqual(new Set(capacitorTraces.map((trace) => trace.netId)), new Set(["vbat_6s", "gnd_power"]));
  assert.ok(capacitorTraces.every((trace) => trace.renderAsNetLabel !== true));
  assert.ok(capacitorTraces.every((trace) => trace.requiredRenderedRoute === true));
  assert.ok(capacitorTraces.every((trace) => trace.topologyRole === "local_parallel_support"));
});

test("semantic equivalence resolves paired connector endpoints by label when catalog numbers are synthetic", () => {
  const architecture = {
    title: "Analog FPV ground station",
    components: [
      {
        id: "monitor_antennas_node",
        label: "Ground monitor RHCP antenna pair",
        type: "Communication",
        pins: ["SMA_A", "SMA_B"],
      },
      {
        id: "ground_monitor_node",
        label: "Ground FPV monitor",
        type: "Display",
        pins: ["DC_POS", "DC_NEG", "SMA_A", "SMA_B"],
      },
    ],
    connections: [],
  };
  const plan = {
    title: "Ground monitor RF inputs",
    parts: [
      {
        id: "monitor_antennas_node",
        source_component_ids: ["monitor_antennas_node"],
        pin_catalog_complete: false,
        pins: [
          { number: "SMA_A", label: "SMA_A" },
          { number: "SMA_B", label: "SMA_B" },
        ],
      },
      {
        id: "ground_monitor_node",
        source_component_ids: ["ground_monitor_node"],
        pin_catalog_complete: false,
        pins: [
          { number: "DC_POS", label: "DC_POS" },
          { number: "DC_NEG", label: "DC_NEG" },
          { number: "SMA_A", label: "SMA_A" },
          { number: "SMA_B", label: "SMA_B" },
        ],
      },
    ],
    nets: [
      {
        id: "arch_monitor_antennas_rf_1",
        label: "5G8_RF_A",
        net_class: "RF",
        endpoints: [
          { part_id: "monitor_antennas_node", pin: "SMA_A", pin_number: "1" },
          { part_id: "ground_monitor_node", pin: "SMA_A", pin_number: "3" },
        ],
        connection_segments: [{
          from_part_id: "monitor_antennas_node",
          from_pin: "SMA_A",
          from_pin_number: "1",
          to_part_id: "ground_monitor_node",
          to_pin: "SMA_A",
          to_pin_number: "3",
        }],
      },
      {
        id: "arch_monitor_antennas_rf_2",
        label: "5G8_RF_B",
        net_class: "RF",
        endpoints: [
          { part_id: "monitor_antennas_node", pin: "SMA_B", pin_number: "2" },
          { part_id: "ground_monitor_node", pin: "SMA_B", pin_number: "4" },
        ],
        connection_segments: [{
          from_part_id: "monitor_antennas_node",
          from_pin: "SMA_B",
          from_pin_number: "2",
          to_part_id: "ground_monitor_node",
          to_pin: "SMA_B",
          to_pin_number: "4",
        }],
      },
    ],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  assert.deepEqual(state.renderedSemanticIssues, []);
  const logical = state.traces.filter((trace) => !trace.visualOnly && !trace.wirelessLink);
  assert.equal(logical.length, 2);
  assert.deepEqual(new Set(logical.map((trace) => trace.netId)), new Set([
    "arch_monitor_antennas_rf_1",
    "arch_monitor_antennas_rf_2",
  ]));
});

test("semantic equivalence preserves every canonical alias when functional plan parts collapse into one physical module", () => {
  const architecture = {
    title: "Rover vision and supervision module",
    materials: [
      { id: "companion_board", name: "Companion computer board", quantity: 1 },
      { id: "controller_board", name: "Motion controller", quantity: 1 },
      { id: "logic_supply", name: "5 V supply", quantity: 1 },
    ],
    components: [
      {
        id: "vision_computer",
        label: "Fiducial vision computer",
        type: "Computer",
        layer: "compute",
        part_id: "companion_board",
        pins: ["5V", "GND"],
      },
      {
        id: "operator_supervisor",
        label: "Operator supervision endpoint",
        type: "Communication",
        layer: "communication",
        part_id: "companion_board",
        pins: ["TX"],
      },
      {
        id: "motion_controller",
        label: "Motion controller",
        type: "Controller",
        layer: "compute",
        part_id: "controller_board",
        pins: ["RX"],
      },
      {
        id: "logic_5v",
        label: "5 V source",
        type: "Power Source",
        layer: "power",
        part_id: "logic_supply",
        pins: ["5V", "GND"],
      },
    ],
    connections: [],
  };
  const plan = {
    title: "Rover companion module",
    parts: [
      {
        id: "vision_computer",
        source_component_ids: ["vision_computer"],
        pins: [
          { number: "5V", label: "5V" },
          { number: "GND", label: "GND" },
        ],
      },
      {
        id: "operator_supervisor",
        source_component_ids: ["operator_supervisor"],
        pins: [{ number: "TX", label: "TX" }],
      },
      {
        id: "motion_controller",
        source_component_ids: ["motion_controller"],
        pins: [{ number: "RX", label: "RX" }],
      },
      {
        id: "logic_5v",
        source_component_ids: ["logic_5v"],
        pins: [
          { number: "5V", label: "5V" },
          { number: "GND", label: "GND" },
        ],
      },
    ],
    nets: [
      {
        id: "logic_positive",
        label: "5V_LOGIC",
        net_class: "POWER",
        endpoints: [
          { part_id: "logic_5v", pin: "5V", pin_number: "5V" },
          { part_id: "vision_computer", pin: "5V", pin_number: "5V" },
        ],
      },
      {
        id: "logic_return",
        label: "GND",
        net_class: "GND",
        endpoints: [
          { part_id: "logic_5v", pin: "GND", pin_number: "GND" },
          { part_id: "vision_computer", pin: "GND", pin_number: "GND" },
        ],
      },
      {
        id: "operator_command",
        label: "SUPERVISOR_TX",
        net_class: "SIGNAL",
        endpoints: [
          { part_id: "operator_supervisor", pin: "TX", pin_number: "TX" },
          { part_id: "motion_controller", pin: "RX", pin_number: "RX" },
        ],
      },
    ],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  assert.deepEqual(state.renderedSemanticIssues, []);
  const renderedIds = new Set(
    state.schematicParts
      .filter((part) => !part.visualOnly)
      .map((part) => part.architectureInstanceId),
  );
  assert.ok(renderedIds.has("vision_computer"));
  assert.ok(renderedIds.has("operator_supervisor"));
});

test("semantic renderer materializes compiler-added shared-return endpoints that are absent from original connection segments", () => {
  const ids = ["battery", "logic_buck", "stm32_controller", "safety_assembly", "imu_sensor", "vision_computer"];
  const architecture = {
    title: "Compiled rover return domain",
    components: ids.map((id) => ({
      id,
      label: id,
      type: id === "battery" ? "Power Source" : id === "logic_buck" ? "Regulator" : "Controller",
      layer: id === "battery" || id === "logic_buck" || id === "safety_assembly" ? "power" : "compute",
      pins: ["GND"],
    })),
    materials: [],
    connections: [],
  };
  const plan = {
    title: "Compiled rover return domain",
    parts: ids.map((id) => ({
      id,
      source_component_ids: [id],
      pins: [{ number: "1", label: "GND" }],
    })),
    nets: [{
      id: "gnd_common",
      label: "GND_COMMON",
      net_class: "GND",
      preferred_hub_part_id: "logic_buck",
      endpoints: ids.map((id) => ({ part_id: id, pin: "GND", pin_number: "1" })),
      connection_segments: [{
        source_connection_id: "battery_return",
        from_part_id: "battery",
        from_pin: "GND",
        from_pin_number: "1",
        to_part_id: "logic_buck",
        to_pin: "GND",
        to_pin_number: "1",
      }],
    }],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  assert.deepEqual(state.renderedSemanticIssues, []);
  const renderedPins = new Set(
    state.traces
      .filter((trace) => !trace.visualOnly && trace.netId === "gnd_common")
      .flatMap((trace) => trace.points.map((point) => point.pinId).filter(Boolean)),
  );
  ids.forEach((id) => {
    const part = state.schematicParts.find((item) => !item.visualOnly && item.architectureInstanceId === id);
    assert.ok(part, `${id} should be rendered`);
    assert.ok(renderedPins.has(`${part.id}-pin-1`), `${id} return pin should be present on GND_COMMON`);
  });
});

test("direct display projection connects every shared-net endpoint back to the actual source", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "source", label: "5 V regulator", type: "Regulator", pins: ["VOUT", "GND"] },
      { id: "a", label: "Controller", type: "Controller", pins: ["5V", "GND"] },
      { id: "b", label: "Sensor B", type: "Sensor", pins: ["5V", "GND"] },
      { id: "c", label: "Sensor C", type: "Sensor", pins: ["5V", "GND"] },
    ],
    [
      { id: "p1", from: "source", to: "a", from_pin: "VOUT", to_pin: "5V", label: "5V_LOGIC" },
      { id: "p2", from: "source", to: "b", from_pin: "VOUT", to_pin: "5V", label: "5V_LOGIC" },
      { id: "p3", from: "source", to: "c", from_pin: "VOUT", to_pin: "5V", label: "5V_LOGIC" },
    ],
  );
  const direct = state.traces.filter((trace) => trace.visualOnly && trace.directDisplayTrace);
  assert.equal(direct.length, 3);
  const rootPinIds = new Set(direct.map((trace) => trace.points[0].pinId));
  assert.equal(rootPinIds.size, 1);
  assert.match([...rootPinIds][0], /arch_source-pin-/);
  assert.deepEqual(
    new Set(direct.map((trace) => trace.points[1].pinId)),
    new Set(["arch_a-pin-1", "arch_b-pin-1", "arch_c-pin-1"]),
  );
  assert.ok(state.traces.filter((trace) => !trace.visualOnly).every((trace) => trace.directDisplaySuppressed));
});

test("expands compact reversible H-bridge plus/minus bundles into distinct motor phases", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "driver", label: "Dual H-bridge", type: "Driver", pins: ["CH1_OUT+/-"] },
      { id: "motor", label: "Gearmotor", type: "Actuator", pins: ["M+", "M-"] },
    ],
    [
      {
        id: "motor_phase",
        from: "driver",
        to: "motor",
        from_pin: "CH1_OUT+/-",
        to_pin: "M+/-",
        label: "MOTOR_PHASE",
        wire_kind: "power",
      },
    ],
  );

  const logicalTraces = state.traces.filter((trace) => !trace.visualOnly);
  assert.equal(logicalTraces.length, 2);
  const driver = state.schematicParts.find((part) => part.architectureNodeId === "driver");
  const motor = state.schematicParts.find((part) => part.architectureNodeId === "motor");
  assert.deepEqual(
    driver.pins.map((pin) => pin.label).sort(),
    ["CH1_OUT negative", "CH1_OUT positive"],
  );
  assert.ok(motor.pins.some((pin) => pin.label === "M negative"));
  assert.ok(motor.pins.some((pin) => pin.label === "M positive"));
  assert.deepEqual(
    logicalTraces.map((trace) => trace.sourceConductorIndex).sort((a, b) => a - b),
    [0, 1],
  );
  assert.equal(state.conversionIssues.length, 0);
});

test("retains the complete canonical architecture source for traceable independent review", () => {
  const architecture = {
    title: "Traceable rover",
    materials: [{ id: "sensor_bom", name: "Range sensor" }],
    components: [
      { id: "controller", label: "Controller", type: "Controller", pins: ["3V3", "GND", "SDA", "SCL"] },
      { id: "sensor", label: "Distance sensor", type: "Sensor", pins: ["VIN", "GND", "SDA", "SCL"] },
    ],
    connections: [
      { id: "power", from: "controller", to: "sensor", from_pin: "3V3", to_pin: "VIN", label: "3V3" },
    ],
    safety_notes: ["Stop on invalid sensing."],
    validation_requirements: [{ id: "verify_sensor", requirement: "Verify range coverage." }],
  };
  const plan = {
    title: "Traceable rover schematic",
    parts: architecture.components.map((part) => ({
      id: part.id,
      label: part.label,
      type: part.type,
      pins: part.pins,
      source_component_id: part.id,
    })),
    nets: [
      {
        id: "power",
        label: "3V3",
        net_class: "regulated_power",
        endpoints: [
          { part_id: "controller", pin: "3V3" },
          { part_id: "sensor", pin: "VIN" },
        ],
      },
    ],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  assert.deepEqual(state.canonicalArchitectureSource, architecture);
  assert.notEqual(state.canonicalArchitectureSource, architecture);
});

test("selected architecture board and sensor assemblies default to module-level support semantics", () => {
  const state = architectureGraphToSchematicState(
    [
      { id: "controller", label: "Matek F405-WTE Flight Controller", type: "Controller", part_id: "stm32_board", pins: ["5V", "GND", "3V3"] },
      { id: "tof", label: "VL53L1X distance sensor", type: "Sensor", part_id: "tof_carrier", pins: ["VIN", "GND", "SCL", "SDA"] },
      { id: "source", label: "Logic source", type: "Power Source", pins: ["5V", "GND"] },
    ],
    [
      { id: "p1", from: "source", to: "controller", from_pin: "5V", to_pin: "5V" },
      { id: "g1", from: "source", to: "controller", from_pin: "GND", to_pin: "GND" },
      { id: "p2", from: "controller", to: "tof", from_pin: "3V3", to_pin: "VIN" },
      { id: "g2", from: "controller", to: "tof", from_pin: "GND", to_pin: "GND" },
    ],
    { useVisualNetLabels: false },
  );
  assert.equal(state.schematicParts.find((part) => part.architectureNodeId === "controller").moduleLevel, true);
  assert.equal(state.schematicParts.find((part) => part.architectureNodeId === "tof").moduleLevel, true);
});
