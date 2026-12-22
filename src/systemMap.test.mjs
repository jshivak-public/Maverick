import assert from "node:assert/strict";
import test from "node:test";

import {
  SYSTEM_MAP_LANES,
  defaultArchitectureViewMode,
  hasUsefulSystemMap,
  layoutSystemMap,
  normalizeSystemMap,
  resolveCanonicalComponentId,
  systemMapNodesForFit,
  systemMapNodesOverlap,
} from "./systemMap.js";

const SAMPLE_MAP = {
  version: 1,
  nodes: [
    {
      id: "req_runtime",
      domain: "requirement",
      kind: "performance_requirement",
      label: "Two-hour runtime",
      summary: "Operate continuously for at least two hours.",
      specifications: { minimum_runtime_hours: 2 },
      requirement_ids: ["req_runtime"],
      verification_status: "specified",
      source: "user",
    },
    {
      id: "mech_chassis",
      domain: "mechanical",
      kind: "chassis",
      label: "Load-bearing chassis",
      summary: "Supports the rover and payload.",
      requirement_ids: ["req_runtime"],
      verification_status: "needs_verification",
      unresolved_questions: ["Confirm center of gravity."],
    },
    {
      id: "elec_battery",
      domain: "electronics",
      kind: "power_source",
      label: "Main battery",
      summary: "Stores energy for the requested runtime.",
      related_component_ids: ["main_battery"],
      verification_status: "selected",
    },
    {
      id: "sw_monitor",
      domain: "firmware",
      kind: "software_module",
      label: "Battery monitor module",
      summary: "Tracks energy and raises low-battery events.",
      related_component_ids: ["battery_monitor"],
      verification_status: "specification_only",
    },
  ],
  relationships: [
    {
      id: "runtime_to_battery",
      from: "req_runtime",
      to: "elec_battery",
      type: "selects",
      label: "Runtime drives capacity",
      rationale: "The battery must store enough energy for the two-hour target.",
    },
    {
      id: "battery_to_monitor",
      from: "elec_battery",
      to: "sw_monitor",
      type: "monitors",
      label: "Battery state feeds software",
      rationale: "Measured voltage and current are used for runtime decisions.",
    },
    {
      id: "payload_to_chassis",
      from: "req_runtime",
      to: "mech_chassis",
      type: "constrains",
      label: "Requirement shapes structure",
      rationale: "The structure must support the operating target.",
    },
  ],
};

test("system-map lane order remains Requirements, Mechanical, Electrical, Software", () => {
  assert.deepEqual(
    SYSTEM_MAP_LANES.map((lane) => lane.id),
    ["requirements", "mechanical", "electrical", "software"],
  );
});

test("normalization assigns aliases to the correct lane and keeps valid endpoints", () => {
  const map = normalizeSystemMap(SAMPLE_MAP);
  assert.deepEqual(
    map.nodes.map((node) => node.domain),
    ["requirements", "mechanical", "electrical", "software"],
  );
  const ids = new Set(map.nodes.map((node) => node.id));
  assert.ok(map.relationships.every((relationship) => ids.has(relationship.from) && ids.has(relationship.to)));
});

test("layout is deterministic across repeated renders", () => {
  const first = layoutSystemMap(SAMPLE_MAP);
  const second = layoutSystemMap(SAMPLE_MAP);
  assert.deepEqual(first, second);
});

test("cards are placed entirely inside their lane without overlap", () => {
  const layout = layoutSystemMap(SAMPLE_MAP);
  const laneById = new Map(layout.lanes.map((lane) => [lane.id, lane]));
  for (const node of layout.nodes) {
    const lane = laneById.get(node.domain);
    assert.ok(lane);
    assert.ok(node.x >= lane.x);
    assert.ok(node.x + node.width <= lane.x + lane.width);
    assert.ok(node.y >= lane.y);
    assert.ok(node.y + node.height <= lane.y + lane.height);
  }
  for (let i = 0; i < layout.nodes.length; i += 1) {
    for (let j = i + 1; j < layout.nodes.length; j += 1) {
      assert.equal(systemMapNodesOverlap(layout.nodes[i], layout.nodes[j]), false);
    }
  }
});

test("fit nodes use each rendered card's real center and dimensions", () => {
  const layout = layoutSystemMap(SAMPLE_MAP);
  const fitNodes = systemMapNodesForFit(layout);
  assert.equal(fitNodes.length, layout.nodes.length);
  for (const fitNode of fitNodes) {
    const card = layout.nodes.find((node) => node.id === fitNode.id);
    assert.equal(fitNode.x, card.x + card.width / 2);
    assert.equal(fitNode.y, card.y + card.height / 2);
    assert.equal(fitNode.width, card.width);
    assert.equal(fitNode.height, card.height);
  }
});

test("view mode defaults to System Map only when a useful map exists", () => {
  assert.equal(defaultArchitectureViewMode(SAMPLE_MAP), "system_map");
  assert.equal(defaultArchitectureViewMode(null), "electrical_detail");
  assert.equal(defaultArchitectureViewMode(SAMPLE_MAP, "electrical_detail"), "electrical_detail");
  assert.equal(defaultArchitectureViewMode(null, "system_map"), "electrical_detail");
  assert.equal(hasUsefulSystemMap({ version: 1, nodes: [{ id: "only", domain: "electrical", kind: "part", label: "Only" }], relationships: [] }), false);
});

test("electrical proxy selection resolves to the canonical electrical component", () => {
  const node = normalizeSystemMap(SAMPLE_MAP).nodes.find((item) => item.id === "elec_battery");
  assert.equal(
    resolveCanonicalComponentId(node, [{ id: "main_battery" }, { id: "battery_monitor" }]),
    "main_battery",
  );
  assert.equal(resolveCanonicalComponentId(node, [{ id: "other" }]), "");
});
