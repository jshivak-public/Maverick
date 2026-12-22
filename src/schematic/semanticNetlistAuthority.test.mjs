import assert from "node:assert/strict";
import test from "node:test";

import {
  aiSchematicPlanToState,
  repairRenderedSemanticEndpointCoverage,
  validateRenderedSemanticEquivalence,
} from "./architectureToSchematic.js";

function canonicalPlan() {
  return {
    schema_version: "1.0",
    generation_status: "complete",
    canonical_connectivity_authority: "semantic_netlist",
    renderer_contract: {
      geometry_only: true,
      may_invent_pins: false,
      may_invent_nets: false,
      may_merge_nets_semantically: false,
      may_repair_missing_topology: false,
    },
    parts: [
      {
        id: "part:controller",
        label: "Controller",
        symbol_type: "datasheet_ic",
        source_component_ids: ["controller"],
        pins: [
          { number: "10", label: "PWM_OUT", physical_terminal_id: "pt:controller:pwm", physical_terminal_authority: true },
          { number: "11", label: "UNUSED", physical_terminal_id: "pt:controller:unused", physical_terminal_authority: true },
        ],
      },
      {
        id: "part:driver",
        label: "Driver",
        symbol_type: "datasheet_ic",
        source_component_ids: ["driver"],
        pins: [
          { number: "3", label: "PWM_IN", physical_terminal_id: "pt:driver:pwm", physical_terminal_authority: true },
        ],
      },
    ],
    nets: [
      {
        id: "semantic:pwm",
        label: "PWM",
        net_class: "SIGNAL",
        signal_type: "signal",
        realization_status: "resolved",
        canonical_semantic_net: true,
        source_connection_ids: ["intent:pwm"],
        endpoints: [
          { part_id: "part:controller", pin: "PWM_OUT", pin_number: "10", physical_terminal_id: "pt:controller:pwm" },
          { part_id: "part:driver", pin: "PWM_IN", pin_number: "3", physical_terminal_id: "pt:driver:pwm" },
        ],
      },
    ],
    diagnostics: { renderer_authority: "geometry_only" },
  };
}

function architectureWithContradictoryEdge() {
  return {
    title: "Logical architecture",
    components: [
      { id: "controller", label: "Controller", pins: ["GPIO18", "ARCH_FAKE_PIN"] },
      { id: "driver", label: "Driver", pins: ["MOTOR1", "ARCH_DRIVER_FAKE"] },
    ],
    connections: [
      { id: "architecture_direct_edge", from: "controller", to: "driver", from_pin: "GPIO18", to_pin: "MOTOR1" },
    ],
  };
}

test("render round-trip preserves exactly the canonical semantic netlist", () => {
  const plan = canonicalPlan();
  const state = aiSchematicPlanToState(plan, architectureWithContradictoryEdge());

  assert.equal(state.renderedSemanticEquivalence.valid, true);
  assert.deepEqual(state.canonicalSemanticNetlist.map((net) => net.id), ["semantic:pwm"]);
  assert.equal(state.traces.length, 1);
  assert.equal(state.traces[0].netId, "semantic:pwm");
  assert.equal(state.traces.some((trace) => trace.netId === "architecture_direct_edge"), false);
});

test("renderer cannot create extra connectivity on a canonical net", () => {
  const plan = canonicalPlan();
  const state = aiSchematicPlanToState(plan, architectureWithContradictoryEdge());
  const controller = state.schematicParts.find((part) => part.architectureInstanceId === "part:controller");
  const driver = state.schematicParts.find((part) => part.architectureInstanceId === "part:driver");
  assert.ok(controller && driver);

  const tampered = {
    ...state,
    traces: [
      ...state.traces,
      {
        ...state.traces[0],
        sourceArchitectureEdgeId: "renderer_invented_branch",
        points: [
          { pinId: `${controller.id}-pin-11` },
          { pinId: `${driver.id}-pin-3` },
        ],
        netId: "semantic:pwm",
      },
    ],
  };
  const result = validateRenderedSemanticEquivalence(tampered, plan);

  assert.equal(result.valid, false);
  assert.ok(result.issues.some((issue) => issue.code === "SCHEMATIC.EXTRA_RENDERED_CONNECTIVITY"));
});

test("renderer does not repair a missing canonical endpoint", () => {
  const plan = canonicalPlan();
  const state = aiSchematicPlanToState(plan, architectureWithContradictoryEdge());
  const broken = { ...state, traces: [] };
  const repaired = repairRenderedSemanticEndpointCoverage(broken, plan);

  assert.deepEqual(repaired.traces, []);
  assert.equal(repaired.connectionData.rendererTopologyRepairDisabled, true);
  assert.deepEqual(repaired.semanticEndpointRepairs, []);
  const result = validateRenderedSemanticEquivalence(repaired, plan);
  assert.equal(result.valid, false);
  assert.ok(result.issues.some((issue) => issue.code === "SCHEMATIC.SEMANTIC_ENDPOINT_NOT_RENDERED"));
});

test("semantic renderer never falls back to architecture pin text or synthetic P1/P2", () => {
  const plan = canonicalPlan();
  plan.parts.push({
    id: "part:unresolved",
    label: "Unresolved exact part",
    symbol_type: "datasheet_ic",
    source_component_ids: ["unresolved"],
    pins: [],
  });
  const architecture = architectureWithContradictoryEdge();
  architecture.components.push({ id: "unresolved", label: "Logical role", pins: ["PA9", "GPIO18"] });

  const state = aiSchematicPlanToState(plan, architecture);
  const unresolved = state.schematicParts.find((part) => part.architectureInstanceId === "part:unresolved");
  assert.ok(unresolved);
  assert.deepEqual(unresolved.pins, []);
  assert.equal(unresolved.pinCount, 0);
});
