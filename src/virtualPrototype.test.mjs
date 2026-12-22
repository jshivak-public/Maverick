import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";

import {
  VIRTUAL_PROTOTYPE_PRIMITIVES,
  categoryProfile,
  defaultPrototypeViewState,
  fittedPrototypeCamera,
  deriveVirtualPrototype,
  layoutPrototypeParts,
  mergePrototypeWithOverrides,
  normalizeVirtualPrototype,
  prototypeBounds,
  prototypeMassEstimate,
  prototypeSceneProfile,
  preparePrototypePartsForRendering,
  resolvePrototypeHierarchy,
  validateVirtualPrototype,
} from "./virtualPrototype.js";

const architecture = {
  title: "Stationary embedded device",
  materials: [
    { id: "case", name: "ABS enclosure" },
    { id: "battery_part", name: "12 V 7 Ah battery" },
  ],
  components: [
    { id: "case", label: "Main enclosure", type: "Mechanical Structure", layer: "mechanical", part_id: "case" },
    { id: "battery", label: "Battery pack", type: "Power Source", layer: "power", part_id: "battery_part" },
    { id: "board", label: "Controller PCB", type: "Controller", layer: "compute" },
    { id: "sensor", label: "External sensor", type: "Sensor", layer: "sensor" },
    { id: "connector", label: "Terminal connector", type: "Connector", layer: "power" },
    { id: "laptop", label: "Setup laptop", type: "External Interface", layer: "compute" },
  ],
  system_map: { nodes: [{ id: "control", related_component_ids: ["board", "sensor"] }] },
};

test("category mapping is generalized across physical component classes", () => {
  assert.deepEqual(categoryProfile({ label: "Drive wheel" }), { category: "wheel", primitive: "cylinder" });
  assert.deepEqual(categoryProfile({ label: "Motor driver board" }), { category: "board", primitive: "board" });
  assert.deepEqual(categoryProfile({ label: "5-inch FPV carbon frame" }), { category: "structure", primitive: "drone_frame" });
  assert.deepEqual(categoryProfile({ label: "Unknown part" }), { category: "placeholder", primitive: "placeholder" });
});


test("FPV prototype profile separates the aircraft from detached ground equipment", () => {
  const profile = prototypeSceneProfile({
    assembly: { name: "6S 5-inch FPV drone and ground monitor" },
    parts: [
      { id: "airframe", name: "5-inch Carbon Frame", category: "structure" },
      ...[1, 2, 3, 4].map((index) => ({ id: `motor_${index}`, name: `Motor ${index}`, category: "motor" })),
      ...[1, 2, 3, 4].map((index) => ({ id: `propeller_${index}`, name: `Propeller ${index}`, category: "rotating_load" })),
      { id: "ground_monitor", name: "Analog FPV Ground Monitor", category: "ground_equipment" },
      { id: "radio_transmitter", name: "Pilot ELRS Radio", category: "ground_equipment" },
    ],
  });
  assert.equal(profile.id, "fpv_drone");
  assert.match(profile.label, /6S 5-inch FPV Drone/);
  assert.ok(profile.aircraftPartIds.includes("airframe"));
  assert.ok(profile.groundPartIds.includes("ground_monitor"));
  assert.ok(profile.groundPartIds.includes("radio_transmitter"));
});

test("generated prototype cameras fit visible geometry and ignore hidden detached parts", () => {
  const camera = fittedPrototypeCamera({
    parts: [
      { id: "rover", visible: true, dimensions: { x: 500, y: 650, z: 350 }, transform: { position: { x: 0, y: 0, z: 175 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } } },
      { id: "detached", visible: true, dimensions: { x: 100, y: 100, z: 100 }, transform: { position: { x: 5000, y: 0, z: 50 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } } },
    ],
  }, { yaw: 1, pitch: 1, projection: "orthographic" }, {
    hiddenPartIds: ["detached"],
    resetOrientation: true,
  });
  assert.equal(camera.yaw, -0.82);
  assert.equal(camera.pitch, 0.58);
  assert.equal(camera.projection, "orthographic");
  assert.deepEqual(camera.target, { x: 0, y: 0, z: 196 });
  assert.ok(camera.distance >= 1000 && camera.distance < 1200);
});

test("new prototype views default to a clean Fusion-style presentation", () => {
  const view = defaultPrototypeViewState({});
  assert.equal(view.showLabels, false);
  assert.equal(view.showRegions, false);
  assert.equal(view.showAssemblyLinks, false);
  assert.equal(view.activeScene, "all");
});

test("derived prototype is deterministic and excludes external setup equipment", () => {
  const first = deriveVirtualPrototype(architecture);
  const second = deriveVirtualPrototype(structuredClone(architecture));
  assert.deepEqual(first, second);
  assert.ok(first.parts.length >= 5);
  assert.ok(!first.parts.some((part) => part.source_component_ids.includes("laptop")));
  assert.ok(first.parts.every((part) => VIRTUAL_PROTOTYPE_PRIMITIVES.includes(part.primitive)));
});

test("rover derivation and normalization keep the handheld transmitter off the vehicle", () => {
  const rover = {
    title: "Indoor delivery rover",
    materials: [
      { id: "tx", name: "Operator transmitter", notes: "User-operated external device." },
      { id: "rx", name: "Vehicle receiver" },
    ],
    components: [
      { id: "chassis", label: "Rover chassis", type: "Mechanical Structure", layer: "mechanical" },
      { id: "left_motor", label: "Left drive motor", type: "Actuator", layer: "actuator" },
      { id: "right_motor", label: "Right drive motor", type: "Actuator", layer: "actuator" },
      { id: "receiver", label: "ELRS receiver", type: "Communication", layer: "communication", role: "Vehicle-mounted receiver", part_id: "rx" },
      { id: "transmitter", label: "ELRS operator transmitter", type: "External Interface", layer: "communication", role: "External handheld operator control", part_id: "tx" },
    ],
    system_map: { nodes: [] },
  };
  const derived = deriveVirtualPrototype(rover);
  assert.ok(derived.parts.some((part) => part.source_component_ids.includes("receiver")));
  assert.ok(!derived.parts.some((part) => part.source_component_ids.includes("transmitter")));

  const raw = structuredClone(derived);
  raw.parts.push({
    id: "prototype_transmitter",
    name: "ELRS operator transmitter",
    category: "placeholder",
    primitive: "placeholder",
    source_component_ids: ["transmitter"],
    source_material_ids: ["tx"],
    parent_id: "root_assembly",
    transform_space: "world",
    dimensions: { x: 160, y: 95, z: 55 },
    transform: { position: { x: 900, y: 0, z: 80 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
  });
  const normalized = normalizeVirtualPrototype(raw, rover);
  assert.ok(!normalized.parts.some((part) => part.source_component_ids.includes("transmitter")));
});

test("layout keeps stable valid transforms and reduces obvious overlap", () => {
  const parts = deriveVirtualPrototype(architecture).parts;
  const laidOut = layoutPrototypeParts(parts);
  assert.deepEqual(laidOut, layoutPrototypeParts(parts));
  assert.ok(laidOut.every((part) => ["x", "y", "z"].every((axis) => Number.isFinite(part.transform.position[axis]))));
  const body = laidOut.find((part) => ["structure", "enclosure"].includes(part.category));
  assert.ok(Math.abs(body.transform.position.x) < 1);
  assert.ok(Math.abs(body.transform.position.y) < 1);
});

test("bounds, mass, and partial center of gravity are computed", () => {
  const prototype = deriveVirtualPrototype(architecture);
  const bounds = prototypeBounds(prototype.parts, prototype.functional_regions);
  const mass = prototypeMassEstimate(prototype.parts);
  assert.ok(bounds.dimensions.x > 0 && bounds.dimensions.y > 0 && bounds.dimensions.z > 0);
  assert.ok(mass.total_mass_kg > 0);
  assert.ok(mass.center_of_gravity_mm);
});

test("normalization falls back safely for absent prototype data", () => {
  const prototype = normalizeVirtualPrototype(null, architecture);
  assert.ok(prototype.parts.length);
  assert.equal(validateVirtualPrototype(prototype, architecture).valid, true);
});

test("view state and placement overrides persist separately from generated geometry", () => {
  const prototype = deriveVirtualPrototype(architecture);
  const part = prototype.parts[0];
  const view = defaultPrototypeViewState({
    selectedPartId: part.id,
    hiddenPartIds: [part.id],
    placementOverrides: { [part.id]: { position: { x: 22, y: 11, z: 7 } } },
  });
  const merged = mergePrototypeWithOverrides(prototype, view);
  const updated = merged.parts.find((item) => item.id === part.id);
  assert.equal(updated.visible, false);
  assert.deepEqual(updated.transform.position, { x: 22, y: 11, z: 7 });
  assert.notDeepEqual(part.transform.position, updated.transform.position);
});


test("parent-local transforms resolve mounted loads onto their host", () => {
  const parts = [
    {
      id: "motor_fl",
      parent_id: "root_assembly",
      transform_space: "world",
      category: "motor",
      primitive: "cylinder",
      dimensions: { x: 28, y: 28, z: 30 },
      transform: { position: { x: 90, y: 90, z: 18 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
      estimated_mass_kg: 0.032,
    },
    {
      id: "propeller_fl",
      parent_id: "motor_fl",
      transform_space: "local",
      category: "mechanical_load",
      primitive: "cylinder",
      dimensions: { x: 127, y: 127, z: 4 },
      transform: { position: { x: 0, y: 0, z: 18 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
      estimated_mass_kg: 0.004,
    },
  ];
  const resolved = resolvePrototypeHierarchy(parts);
  const propeller = resolved.find((part) => part.id === "propeller_fl");
  assert.deepEqual(propeller.transform.position, { x: 90, y: 90, z: 36 });
  const bounds = prototypeBounds(parts);
  assert.ok(bounds.max.x > 150);
  assert.ok(bounds.max.y > 150);
});

test("legacy absolute child coordinates are not added to the parent twice", () => {
  const parts = [
    {
      id: "motor",
      parent_id: "root_assembly",
      category: "motor",
      primitive: "cylinder",
      dimensions: { x: 28, y: 28, z: 30 },
      transform: { position: { x: 90, y: -90, z: 18 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
    },
    {
      id: "propeller",
      parent_id: "motor",
      category: "mechanical_load",
      primitive: "cylinder",
      dimensions: { x: 127, y: 127, z: 4 },
      transform: { position: { x: 90, y: -90, z: 35 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
    },
  ];
  const propeller = resolvePrototypeHierarchy(parts).find((part) => part.id === "propeller");
  assert.deepEqual(propeller.transform.position, { x: 90, y: -90, z: 35 });
});

test("Virtual Prototype remains the Physical Design editor behind the System Map", () => {
  const navigation = fs.readFileSync(new URL("./UnifiedProjectNavigation.jsx", import.meta.url), "utf8");
  const workspace = fs.readFileSync(new URL("./UnifiedProjectWorkspace.jsx", import.meta.url), "utf8");
  const app = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
  assert.match(navigation, /id: "system_map"/);
  assert.match(workspace, /Physical Design/);
  assert.match(app, /<UnifiedProjectNavigation/);
  assert.doesNotMatch(app, /<UnifiedArtifactTabs/);
  assert.match(app, /viewMode === "virtual_prototype"/);
});

test("App imports the Virtual Prototype component with an explicit JSX extension", () => {
  const app = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
  assert.match(app, /import VirtualPrototype(?:, \{[^}]+\})? from ["']\.\/VirtualPrototype\.jsx["'];/);
  assert.doesNotMatch(app, /import VirtualPrototype from ["']\.\/VirtualPrototype["'];/);
});

test("virtual prototype viewer contains required selection, fit, grid, label, and traceability controls", () => {
  const source = fs.readFileSync(new URL("./VirtualPrototype.jsx", import.meta.url), "utf8");
  assert.match(source, /PrototypeTree/);
  assert.match(source, /PrototypeInspector/);
  assert.match(source, /fitView/);
  assert.match(source, /showGrid/);
  assert.match(source, /showLabels/);
  assert.match(source, /Locate in Architecture/);
  assert.match(source, /Locate in Schematic/);
});


test("normalization preserves explicit backend or model-authored placement", () => {
  const raw = deriveVirtualPrototype(architecture);
  raw.parts[0].transform.position = { x: 123, y: -45, z: 67 };
  raw.parts[0].placement_mode = "explicit";
  const normalized = normalizeVirtualPrototype(raw, architecture);
  assert.deepEqual(normalized.parts.find((part) => part.id === raw.parts[0].id).transform.position, { x: 123, y: -45, z: 67 });
});

test("explicit prototype mode does not derive geometry merely by opening the page", () => {
  const empty = normalizeVirtualPrototype(null, architecture, { deriveFallback: false });
  assert.equal(empty.parts.length, 0);
  assert.equal(empty.completeness.status, "not_generated");
});

test("virtual prototype canvas exposes seamless orbit, pan, zoom, touch, and focus gestures", () => {
  const source = fs.readFileSync(new URL("./VirtualPrototype.jsx", import.meta.url), "utf8");
  assert.match(source, /setPointerCapture/);
  assert.match(source, /pointerMapRef/);
  assert.match(source, /event\.shiftKey/);
  assert.match(source, /event\.button === 2|event\.button === 1/);
  assert.match(source, /pointerMapRef\.current\.size >= 2/);
  assert.match(source, /onWheel/);
  assert.match(source, /onDoubleClick/);
  assert.match(source, /requestAnimationFrame/);
  assert.match(source, /drag\.moved/);
});

test("Virtual Prototype uses a lazy WebGL parametric renderer instead of React-driven canvas redraws", () => {
  const viewer = fs.readFileSync(new URL("./VirtualPrototype.jsx", import.meta.url), "utf8");
  const renderer = fs.readFileSync(new URL("./PrototypeWebGLScene.jsx", import.meta.url), "utf8");
  assert.match(viewer, /lazy\(\(\) => import\("\.\/PrototypeWebGLScene\.jsx"\)\)/);
  assert.match(viewer, /<PrototypeWebGLScene/);
  assert.match(renderer, /\.\/vendor\/three\/three\.module\.js/);
  assert.match(renderer, /\.\/vendor\/three\/OrbitControls\.js/);
  assert.doesNotMatch(renderer, /from ["']three(?:\/|["'])/);
  assert.match(renderer, /THREE\.WebGLRenderer/);
  assert.match(renderer, /OrbitControls/);
  assert.doesNotMatch(renderer, /three\/(?:examples|addons)\//);
  assert.doesNotMatch(renderer, /import\s+\{?[^\n]*RoundedBoxGeometry/);
  assert.match(renderer, /powerPreference: "high-performance"/);
  assert.match(renderer, /render-on-demand|controls\.addEventListener\("change", render\)/);
  assert.doesNotMatch(renderer, /setInterval|setAnimationLoop/);
});

test("Virtual Prototype contains a local WebGL crash boundary and safe canvas fallback", () => {
  const viewer = fs.readFileSync(new URL("./VirtualPrototype.jsx", import.meta.url), "utf8");
  const packageJson = JSON.parse(fs.readFileSync(new URL("../package.json", import.meta.url), "utf8"));
  assert.equal(typeof packageJson.dependencies?.three, "string");
  assert.match(viewer, /class PrototypeSceneBoundary extends Component/);
  assert.match(viewer, /browserSupportsWebGL/);
  assert.match(viewer, /useCanvasFallback/);
  assert.match(viewer, /Retry WebGL/);
  assert.match(viewer, /Maverick Virtual Prototype WebGL renderer failed; using the safe canvas renderer/);
});

test("camera interaction does not rebuild the prototype geometry memo", () => {
  const viewer = fs.readFileSync(new URL("./VirtualPrototype.jsx", import.meta.url), "utf8");
  const overrides = viewer.match(/const geometryOverrides = useMemo\(\(\) => \(\{[\s\S]*?\}\), \[([\s\S]*?)\]\);/);
  assert.ok(overrides, "geometry override memo should be present");
  assert.doesNotMatch(overrides[1], /camera|yaw|pitch|distance|target/);
  assert.match(overrides[1], /viewState\.hiddenPartIds/);
  assert.match(overrides[1], /viewState\.placementOverrides/);
  assert.match(viewer, /const prototype = useMemo\([\s\S]*?\[overriddenPrototype\]\);/);
});

test("normalization repairs traction-load wheels for both WebGL and fallback renderers", () => {
  const raw = {
    version: 1,
    units: "mm",
    parts: [{
      id: "wheel_lf",
      name: "Left-front driven wheel",
      category: "traction_load",
      primitive: "cylinder",
      parent_id: "root_assembly",
      transform_space: "world",
      transform: {
        position: { x: -260, y: 230, z: 90 },
        rotation: { x: 0, y: 90, z: 0 },
        scale: { x: 1, y: 1, z: 1 },
      },
      dimensions: { x: 45, y: 180, z: 180 },
      metadata: { axis: { x: 1, y: 0, z: 0 } },
    }],
  };
  const normalized = normalizeVirtualPrototype(raw, {}, { deriveFallback: false });
  assert.equal(normalized.parts[0].category, "wheel");
  assert.equal(normalized.parts[0].primitive, "cylinder");
  assert.equal(normalized.parts[0].metadata.visual_profile, "drive_wheel");
  assert.equal(normalized.parts[0].metadata.source_category, "traction_load");
});


test("render preparation aligns frame arms and mounts with authored drone components", () => {
  const parts = resolvePrototypeHierarchy([
    {
      id: "frame",
      name: "5-inch carbon frame",
      category: "structure",
      primitive: "drone_frame",
      parent_id: "root_assembly",
      transform_space: "world",
      transform: { position: { x: 0, y: 0, z: 12 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
      dimensions: { x: 225, y: 225, z: 8 },
      metadata: { motor_diagonal_mm: 220, forward_axis: "+X" },
    },
    ...[
      ["front_right", 77.78, 77.78],
      ["rear_right", -77.78, 77.78],
      ["rear_left", -77.78, -77.78],
      ["front_left", 77.78, -77.78],
    ].map(([station, x, y]) => ({
      id: `motor_${station}`,
      name: `${station} 2207 brushless motor`,
      category: "motor",
      primitive: "cylinder",
      parent_id: "frame",
      transform_space: "world",
      transform: { position: { x, y, z: 24.5 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
      dimensions: { x: 28.5, y: 28.5, z: 18 },
      metadata: { station, visual_profile: "2207_outunner_motor" },
    })),
    {
      id: "camera",
      name: "RunCam analog FPV camera",
      category: "sensor",
      primitive: "sensor",
      parent_id: "frame",
      transform_space: "world",
      transform: { position: { x: 58, y: 0, z: 27 }, rotation: { x: 0, y: -20, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
      dimensions: { x: 22, y: 19, z: 19 },
    },
    {
      id: "battery",
      name: "1800mAh 4S LiPo battery",
      category: "battery",
      primitive: "rounded_box",
      parent_id: "frame",
      transform_space: "world",
      transform: { position: { x: -3, y: 0, z: 55 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
      dimensions: { x: 105, y: 35, z: 34 },
    },
  ]);
  const prepared = preparePrototypePartsForRendering(parts);
  const frame = prepared.find((part) => part.id === "frame");
  assert.equal(frame.metadata.motor_mount_positions.length, 4);
  assert.deepEqual(
    new Set(frame.metadata.motor_mount_positions.map((mount) => `${mount.x.toFixed(2)},${mount.y.toFixed(2)}`)),
    new Set(["77.78,77.78", "-77.78,77.78", "-77.78,-77.78", "77.78,-77.78"]),
  );
  assert.equal(frame.metadata.camera_mount_position.x, 58);
  assert.equal(frame.metadata.battery_mount_envelope.dimensions.x, 105);
});

test("WebGL drone frame and retention renderer use mounted rather than floating geometry", () => {
  const renderer = fs.readFileSync(new URL("./PrototypeWebGLScene.jsx", import.meta.url), "utf8");
  assert.match(renderer, /const armZ = dims\.z \/ 2 - armThickness \/ 2/);
  assert.match(renderer, /visualModel === "battery_strap"/);
  assert.match(renderer, /function addAntennaMount/);
  assert.match(renderer, /metadata\.camera_mount_position/);
});
