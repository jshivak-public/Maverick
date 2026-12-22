import assert from "node:assert/strict";
import test from "node:test";

import {
  getArchitectureNodeDimensions,
  layoutArchitectureGraph,
  orthogonalFallbackRoute,
  routeEndpointMatchesPort,
  routeIntersectsNode,
} from "./architectureLayout.js";
import { CONNECTION_VISUALS, classifyConnection } from "./architectureVisuals.js";

function graphFixture() {
  return {
    nodes: [
      { id: "battery", label: "12 V battery", type: "Power Source", layout_zone: "power" },
      { id: "controller", label: "Main controller", type: "Controller", layout_zone: "center", is_coordinator: true },
      { id: "sensor", label: "I2C sensor", type: "Sensor", layout_zone: "input" },
      { id: "driver", label: "Motor driver", type: "Driver", layout_zone: "process" },
      { id: "motor", label: "DC motor", type: "Actuator", layout_zone: "output" },
      { id: "frame", label: "Support frame", type: "Support", layout_zone: "support", support_only: true },
    ],
    edges: [
      { id: "battery_positive_a", from: "battery", to: "controller", kind: "power", net_name: "+12V", from_pin: "+", to_pin: "VIN" },
      { id: "battery_positive_b", from: "battery", to: "controller", kind: "power", net_name: "+12V AUX", from_pin: "+ AUX", to_pin: "AUX" },
      { id: "battery_ground", from: "battery", to: "controller", kind: "power", net_name: "GND", from_pin: "-", to_pin: "GND" },
      { id: "sensor_sda", from: "sensor", to: "controller", protocol: "I2C", net_name: "SDA", from_pin: "SDA", to_pin: "GPIO21" },
      { id: "sensor_scl", from: "sensor", to: "controller", protocol: "I2C", net_name: "SCL", from_pin: "SCL", to_pin: "GPIO22" },
      { id: "controller_pwm", from: "controller", to: "driver", kind: "control", protocol: "PWM", from_pin: "GPIO18", to_pin: "PWM" },
      { id: "driver_motor", from: "driver", to: "motor", kind: "power", net_name: "MOTOR+", from_pin: "OUT+", to_pin: "+" },
      { id: "frame_mount", from: "driver", to: "frame", kind: "mechanical", label: "Mount" },
    ],
  };
}

function denseGraphFixture() {
  const sensors = Array.from({ length: 4 }, (_, index) => ({
    id: `sensor_${index + 1}`,
    label: `I2C sensor ${index + 1}`,
    type: "Sensor",
    layout_zone: "input",
  }));
  const drivers = Array.from({ length: 3 }, (_, index) => ({
    id: `driver_${index + 1}`,
    label: `Output driver ${index + 1}`,
    type: "Driver",
    layout_zone: "process",
  }));
  const loads = Array.from({ length: 3 }, (_, index) => ({
    id: `load_${index + 1}`,
    label: `Load ${index + 1}`,
    type: "Actuator",
    layout_zone: "output",
  }));
  return {
    nodes: [
      { id: "source", label: "System source", type: "Power Source", layout_zone: "power" },
      { id: "hub", label: "High-degree controller", type: "Controller", layout_zone: "center", is_coordinator: true },
      ...sensors,
      ...drivers,
      ...loads,
    ],
    edges: [
      { id: "source_positive", from: "source", to: "hub", kind: "power", net_name: "+5V", from_pin: "+", to_pin: "VIN" },
      { id: "source_ground", from: "source", to: "hub", kind: "power", net_name: "GND", from_pin: "-", to_pin: "GND" },
      ...sensors.flatMap((sensor, index) => [
        { id: `${sensor.id}_sda`, from: sensor.id, to: "hub", protocol: "I2C", net_name: "SDA", from_pin: "SDA", to_pin: `SDA_${index + 1}` },
        { id: `${sensor.id}_scl`, from: sensor.id, to: "hub", protocol: "I2C", net_name: "SCL", from_pin: "SCL", to_pin: `SCL_${index + 1}` },
      ]),
      ...drivers.map((driver, index) => ({
        id: `hub_to_${driver.id}`,
        from: "hub",
        to: driver.id,
        kind: "control",
        protocol: "PWM",
        from_pin: `PWM_${index + 1}`,
        to_pin: "IN",
      })),
      ...drivers.map((driver, index) => ({
        id: `${driver.id}_to_${loads[index].id}`,
        from: driver.id,
        to: loads[index].id,
        kind: "power",
        net_name: `LOAD_${index + 1}`,
        from_pin: "OUT",
        to_pin: "+",
      })),
    ],
  };
}

function assertOrthogonal(points, message = "route") {
  for (let index = 0; index < points.length - 1; index += 1) {
    const current = points[index];
    const next = points[index + 1];
    assert.equal(
      Math.abs(current.x - next.x) < 0.001 || Math.abs(current.y - next.y) < 0.001,
      true,
      `${message} segment ${index}`
    );
  }
}

function pointIsOnNodeBoundary(point, node) {
  const { width, height } = getArchitectureNodeDimensions(node);
  const left = node.x - width / 2;
  const right = node.x + width / 2;
  const top = node.y - height / 2;
  const bottom = node.y + height / 2;
  const onVertical = Math.abs(point.x - left) < 0.001 || Math.abs(point.x - right) < 0.001;
  const onHorizontal = Math.abs(point.y - top) < 0.001 || Math.abs(point.y - bottom) < 0.001;
  const withinX = point.x >= left - 0.001 && point.x <= right + 0.001;
  const withinY = point.y >= top - 0.001 && point.y <= bottom + 0.001;
  return (onVertical && withinY) || (onHorizontal && withinX);
}

test("every routed edge terminates at stable ports on exact node boundaries", () => {
  const fixture = graphFixture();
  const graph = layoutArchitectureGraph(fixture.nodes, fixture.edges);
  const nodeById = new Map(graph.nodes.map((node) => [node.id, node]));

  graph.edges.forEach((edge) => {
    assert.ok(edge.source_port_id);
    assert.ok(edge.target_port_id);
    assert.equal(routeEndpointMatchesPort(edge, "source"), true, `${edge.id} source endpoint`);
    assert.equal(routeEndpointMatchesPort(edge, "target"), true, `${edge.id} target endpoint`);
    assert.equal(pointIsOnNodeBoundary(edge.source_port, nodeById.get(edge.from)), true, `${edge.id} source boundary`);
    assert.equal(pointIsOnNodeBoundary(edge.target_port, nodeById.get(edge.to)), true, `${edge.id} target boundary`);
  });
});

test("orthogonal routes avoid every unrelated node interior", () => {
  const fixture = graphFixture();
  const graph = layoutArchitectureGraph(fixture.nodes, fixture.edges);
  graph.edges.forEach((edge) => {
    graph.nodes
      .filter((node) => node.id !== edge.from && node.id !== edge.to)
      .forEach((node) => {
        assert.equal(routeIntersectsNode(edge.route_points, node), false, `${edge.id} must avoid ${node.id}`);
      });
  });
});

test("parallel edges have distinct port identities and distinguishable routes", () => {
  const fixture = graphFixture();
  const graph = layoutArchitectureGraph(fixture.nodes, fixture.edges);
  const first = graph.edges.find((edge) => edge.id === "battery_positive_a");
  const second = graph.edges.find((edge) => edge.id === "battery_positive_b");

  assert.notEqual(first.source_port_id, second.source_port_id);
  assert.notEqual(first.target_port_id, second.target_port_id);
  assert.notDeepEqual(first.route_points, second.route_points);
});

test("layout, port ordering, and routes are deterministic", () => {
  const fixture = graphFixture();
  const first = layoutArchitectureGraph(fixture.nodes, fixture.edges);
  const second = layoutArchitectureGraph(fixture.nodes, fixture.edges);
  const snapshot = (graph) => ({
    nodes: graph.nodes.map((node) => ({
      id: node.id,
      x: node.x,
      y: node.y,
      width: node.layout_width,
      height: node.layout_height,
      ports: node.ports.map((port) => ({ id: port.id, x: port.x, y: port.y, side: port.side })),
    })),
    edges: graph.edges.map((edge) => ({
      id: edge.id,
      source_port_id: edge.source_port_id,
      target_port_id: edge.target_port_id,
      route_points: edge.route_points,
    })),
  });
  assert.deepEqual(snapshot(first), snapshot(second));
});

test("dense high-degree graphs keep unique ports, deterministic orthogonal routes, and clear obstacles", () => {
  const fixture = denseGraphFixture();
  const first = layoutArchitectureGraph(fixture.nodes, fixture.edges);
  const second = layoutArchitectureGraph(fixture.nodes, fixture.edges);
  assert.deepEqual(first, second);

  const hub = first.nodes.find((node) => node.id === "hub");
  assert.ok(hub);
  assert.equal(hub.ports.length, 13);
  assert.equal(new Set(hub.ports.map((port) => port.id)).size, hub.ports.length);

  first.edges.forEach((edge) => {
    assertOrthogonal(edge.route_points, edge.id);
    assert.equal(routeEndpointMatchesPort(edge, "source"), true, `${edge.id} source endpoint`);
    assert.equal(routeEndpointMatchesPort(edge, "target"), true, `${edge.id} target endpoint`);
    first.nodes
      .filter((node) => node.id !== edge.from && node.id !== edge.to)
      .forEach((node) => {
        assert.equal(routeIntersectsNode(edge.route_points, node), false, `${edge.id} must avoid ${node.id}`);
      });
  });
});

test("last-resort router remains orthogonal when both direct L routes are obstructed", () => {
  const start = { x: 0, y: 0 };
  const end = { x: 100, y: 100 };
  const obstacles = [
    { x: 20, y: -10, width: 60, height: 20 },
    { x: -10, y: 20, width: 20, height: 60 },
  ];
  const first = orthogonalFallbackRoute(start, end, obstacles, 40);
  const second = orthogonalFallbackRoute(start, end, obstacles, 40);
  assert.deepEqual(first, second);
  assert.deepEqual(first[0], start);
  assert.deepEqual(first[first.length - 1], end);
  assertOrthogonal(first, "fallback");
});

test("semantic styles keep positive power red and ground black with a light halo", () => {
  assert.equal(classifyConnection({ kind: "power", net_name: "+5V" }), "positive_power");
  assert.equal(classifyConnection({ kind: "power", net_name: "GND" }), "ground");
  assert.equal(classifyConnection({ kind: "power", netName: "GND" }), "ground");
  assert.equal(classifyConnection({ kind: "resource", from_pin: "VSS" }), "ground");
  assert.equal(
    classifyConnection({ connection_class: "positive_power", kind: "power", net_name: "0V" }),
    "ground"
  );
  assert.equal(CONNECTION_VISUALS.positive_power.color, "#ef4444");
  assert.equal(CONNECTION_VISUALS.ground.color, "#050505");
  assert.match(CONNECTION_VISUALS.ground.glow, /226, 232, 240/);

  const graph = layoutArchitectureGraph(graphFixture().nodes, graphFixture().edges);
  const ground = graph.edges.find((edge) => edge.id === "battery_ground");
  assert.equal(ground.connection_class, "ground");
  assert.equal(ground.source_port.side, "bottom");
  assert.equal(ground.target_port.side, "bottom");
});
