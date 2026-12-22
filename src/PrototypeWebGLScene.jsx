import { useEffect, useRef } from "react";
import * as THREE from "./vendor/three/three.module.js";
import { OrbitControls } from "./vendor/three/OrbitControls.js";
import { resolvePrototypeVisualModel } from "./prototypeVisualProfiles.js";

const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const radians = (value) => (Number(value || 0) * Math.PI) / 180;
const finite = (value, fallback = 0) => Number.isFinite(Number(value)) ? Number(value) : fallback;

function dimensionsOf(item) {
  return {
    x: Math.max(1, finite(item?.dimensions?.x, 40)),
    y: Math.max(1, finite(item?.dimensions?.y, 40)),
    z: Math.max(1, finite(item?.dimensions?.z, 20)),
  };
}

function categoryText(part) {
  return `${part?.category || ""} ${part?.primitive || ""} ${part?.name || ""} ${part?.metadata?.visual_profile || ""}`.toLowerCase();
}

function createPalette() {
  const standard = (color, metalness = 0.15, roughness = 0.55, extras = {}) => new THREE.MeshStandardMaterial({
    color,
    metalness,
    roughness,
    ...extras,
  });
  return {
    frame: standard(0x26313d, 0.72, 0.28),
    frameEdge: standard(0x5d6c7e, 0.62, 0.28),
    deck: standard(0x465362, 0.5, 0.38),
    tray: standard(0x6a7583, 0.22, 0.5),
    battery: standard(0x242a31, 0.18, 0.42),
    batteryLabel: standard(0xd6dde7, 0.05, 0.48),
    positive: standard(0xd84d55, 0.55, 0.28),
    negative: standard(0x1b2027, 0.52, 0.32),
    pcb: standard(0x164d45, 0.12, 0.48),
    pcbBlue: standard(0x1d4f8f, 0.12, 0.46),
    pcbRed: standard(0x8c2631, 0.12, 0.46),
    pcbPurple: standard(0x5a3f78, 0.12, 0.46),
    pcbDark: standard(0x202831, 0.35, 0.38),
    chip: standard(0x11161c, 0.28, 0.34),
    connector: standard(0xaeb8c5, 0.55, 0.32),
    terminal: standard(0xd3a54b, 0.62, 0.28),
    motor: standard(0x333b45, 0.72, 0.28),
    motorBand: standard(0x8793a2, 0.6, 0.26),
    tire: standard(0x15191f, 0.02, 0.86),
    rim: standard(0x7f8b98, 0.7, 0.26),
    sensor: standard(0x213d47, 0.18, 0.42),
    lens: standard(0x0b1119, 0.12, 0.18),
    carbon: standard(0x171b20, 0.7, 0.25),
    carbonEdge: standard(0x343b44, 0.62, 0.28),
    aluminum: standard(0x909ba8, 0.78, 0.22),
    copper: standard(0xb66b32, 0.72, 0.26),
    copperBright: standard(0xd18a42, 0.78, 0.22),
    heatsink: standard(0x2b3037, 0.82, 0.22),
    plasticWhite: standard(0xe4e7eb, 0.04, 0.48),
    plasticBlue: standard(0x2c5d94, 0.08, 0.48),
    cardboard: standard(0x8b653f, 0.02, 0.72),
    silicon: standard(0x2e343d, 0.18, 0.62),
    propeller: standard(0x2b3038, 0.18, 0.32, { side: THREE.DoubleSide }),
    propellerEdge: standard(0x697684, 0.25, 0.28),
    screen: standard(0x07131d, 0.08, 0.14, { emissive: 0x0a3150, emissiveIntensity: 0.4 }),
    cable: standard(0x20252c, 0.12, 0.72),
    wireRed: standard(0xb83e45, 0.12, 0.6),
    wireBlack: standard(0x15191e, 0.12, 0.72),
    yellow: standard(0xe0a923, 0.28, 0.38),
    generic: standard(0x4a5664, 0.42, 0.38),
    selected: standard(0xffffff, 0.18, 0.22, { emissive: 0x314764, emissiveIntensity: 0.42 }),
    region: standard(0x4b78a8, 0.05, 0.78, { transparent: true, opacity: 0.1, depthWrite: false }),
  };
}

function roundedBox(dimensions, material, radiusFactor = 0.08) {
  const { x, y, z } = dimensions;
  // Keep the WebGL renderer portable across Three.js installs. Some older or
  // partially refreshed node_modules trees resolve the core `three` package
  // but do not contain the optional RoundedBoxGeometry example module. A
  // segmented BoxGeometry preserves the same dimensions and shading contract
  // without depending on that optional subpath.
  const segments = radiusFactor > 0 ? 2 : 1;
  const geometry = new THREE.BoxGeometry(x, y, z, segments, segments, segments);
  geometry.computeVertexNormals();
  const mesh = new THREE.Mesh(geometry, material);
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

function regularBox(dimensions, material) {
  const geometry = new THREE.BoxGeometry(dimensions.x, dimensions.y, dimensions.z);
  const mesh = new THREE.Mesh(geometry, material);
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

function cylinder(radius, length, material, radialSegments = 32) {
  const geometry = new THREE.CylinderGeometry(radius, radius, length, radialSegments, 1, false);
  const mesh = new THREE.Mesh(geometry, material);
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

function addChassis(group, dims, palette) {
  const rail = Math.max(18, Math.min(42, dims.z * 0.55));
  const railZ = Math.max(rail, dims.z * 0.72);
  const longRail = { x: dims.x, y: rail, z: railZ };
  const crossRail = { x: rail, y: Math.max(rail, dims.y - rail * 1.4), z: railZ };
  [-1, 1].forEach((side) => {
    const mesh = roundedBox(longRail, palette.frame, 0.18);
    mesh.position.set(0, side * (dims.y / 2 - rail / 2), 0);
    group.add(mesh);
  });
  [-1, 0, 1].forEach((position) => {
    const mesh = roundedBox(crossRail, palette.frameEdge, 0.18);
    mesh.position.set(position * (dims.x / 2 - rail), 0, 0);
    group.add(mesh);
  });
  const deck = regularBox({ x: dims.x * 0.82, y: dims.y * 0.76, z: Math.max(4, dims.z * 0.12) }, palette.deck);
  deck.position.z = dims.z * 0.36;
  group.add(deck);
}

function addCargoTray(group, dims, palette) {
  const wall = Math.max(4, Math.min(12, dims.z * 0.18));
  const bottom = roundedBox({ x: dims.x, y: dims.y, z: wall }, palette.tray, 0.08);
  bottom.position.z = -dims.z / 2 + wall / 2;
  group.add(bottom);
  const sideHeight = Math.max(wall * 2.5, dims.z - wall);
  [-1, 1].forEach((side) => {
    const sideWall = roundedBox({ x: dims.x, y: wall, z: sideHeight }, palette.tray, 0.08);
    sideWall.position.set(0, side * (dims.y / 2 - wall / 2), -dims.z / 2 + wall + sideHeight / 2);
    group.add(sideWall);
  });
  [-1, 1].forEach((side) => {
    const endWall = roundedBox({ x: wall, y: dims.y - wall * 1.2, z: sideHeight }, palette.tray, 0.08);
    endWall.position.set(side * (dims.x / 2 - wall / 2), 0, -dims.z / 2 + wall + sideHeight / 2);
    group.add(endWall);
  });
}

function addBattery(group, dims, palette) {
  group.add(roundedBox(dims, palette.battery, 0.07));
  const label = roundedBox({ x: dims.x * 0.66, y: dims.y * 0.03, z: dims.z * 0.42 }, palette.batteryLabel, 0.05);
  label.position.set(0, -dims.y / 2 - dims.y * 0.016, 0);
  group.add(label);
  const terminalRadius = Math.max(4, Math.min(dims.x, dims.y) * 0.055);
  [-1, 1].forEach((side, index) => {
    const terminal = cylinder(terminalRadius, terminalRadius * 0.9, index ? palette.positive : palette.negative, 24);
    terminal.position.set(side * dims.x * 0.28, 0, dims.z / 2 + terminalRadius * 0.42);
    group.add(terminal);
  });
  const strap = regularBox({ x: dims.x * 0.09, y: dims.y * 1.04, z: dims.z * 1.03 }, palette.negative);
  strap.material = palette.negative;
  group.add(strap);
}

function addBoard(group, dims, palette, profile = "") {
  const boardZ = Math.max(3, dims.z * 0.2);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, palette.pcb, 0.06);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  const chipCount = /raspberry|computer|controller/.test(profile) ? 4 : 2;
  for (let index = 0; index < chipCount; index += 1) {
    const chip = roundedBox({ x: dims.x * 0.18, y: dims.y * 0.22, z: Math.max(4, dims.z * 0.19) }, palette.chip, 0.06);
    const column = index % 2;
    const row = Math.floor(index / 2);
    chip.position.set((column - 0.5) * dims.x * 0.34, (row - 0.5) * dims.y * 0.34, -dims.z / 2 + boardZ + chip.geometry.parameters.height / 2 + 1);
    group.add(chip);
  }
  const connectorCount = /raspberry|computer/.test(profile) ? 4 : 3;
  for (let index = 0; index < connectorCount; index += 1) {
    const connector = roundedBox({ x: dims.x * 0.16, y: Math.max(7, dims.y * 0.12), z: Math.max(7, dims.z * 0.28) }, palette.connector, 0.08);
    connector.position.set(-dims.x * 0.4 + index * dims.x * 0.25, dims.y * 0.43, -dims.z / 2 + boardZ + connector.geometry.parameters.height / 2);
    group.add(connector);
  }
  const headerRows = 2;
  for (let row = 0; row < headerRows; row += 1) {
    for (let index = 0; index < 8; index += 1) {
      const pin = regularBox({ x: Math.max(1.3, dims.x * 0.012), y: Math.max(1.3, dims.y * 0.02), z: Math.max(5, dims.z * 0.35) }, palette.terminal);
      pin.position.set(-dims.x * 0.34 + index * dims.x * 0.095, -dims.y * 0.36 + row * dims.y * 0.08, -dims.z / 2 + boardZ + pin.geometry.parameters.height / 2);
      group.add(pin);
    }
  }
}

function addMotor(group, dims, palette) {
  const diameter = Math.min(dims.y, dims.z);
  const bodyLength = dims.x * 0.58;
  const body = cylinder(diameter * 0.43, bodyLength, palette.motor, 40);
  body.rotation.z = Math.PI / 2;
  body.position.x = dims.x * 0.12;
  group.add(body);
  const band = cylinder(diameter * 0.45, Math.max(5, bodyLength * 0.1), palette.motorBand, 40);
  band.rotation.z = Math.PI / 2;
  band.position.x = dims.x * 0.12;
  group.add(band);
  const gearbox = roundedBox({ x: dims.x * 0.34, y: diameter * 0.94, z: diameter * 0.94 }, palette.frameEdge, 0.12);
  gearbox.position.x = -dims.x * 0.32;
  group.add(gearbox);
  const shaft = cylinder(Math.max(3, diameter * 0.09), dims.x * 0.2, palette.connector, 24);
  shaft.rotation.z = Math.PI / 2;
  shaft.position.x = dims.x * 0.56;
  group.add(shaft);
}

function addWheelHub(group, dims, palette) {
  const diameter = Math.max(8, Math.min(dims.x, dims.z));
  const depth = Math.max(5, dims.y);
  const flange = cylinder(diameter / 2, Math.max(3, depth * 0.42), palette.aluminum, 36);
  group.add(flange);
  const collar = cylinder(diameter * 0.31, depth, palette.frameEdge, 32);
  group.add(collar);
  const shaftBore = cylinder(Math.max(2.5, diameter * 0.09), depth * 1.08, palette.negative, 24);
  group.add(shaftBore);
  const retainingBoss = cylinder(Math.max(3.5, diameter * 0.13), Math.max(3, depth * 0.22), palette.connector, 24);
  retainingBoss.position.y = depth * 0.48;
  group.add(retainingBoss);
}

function addWheel(group, dims, palette) {
  const diameter = Math.min(dims.x, dims.z);
  const width = dims.y;
  const tire = cylinder(diameter / 2, width, palette.tire, 48);
  group.add(tire);
  const rim = cylinder(diameter * 0.3, width * 1.04, palette.rim, 40);
  group.add(rim);
  const hub = cylinder(diameter * 0.1, width * 1.2, palette.connector, 28);
  group.add(hub);
}

function addSensor(group, dims, palette) {
  const boardZ = Math.max(3, dims.z * 0.18);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, palette.sensor, 0.08);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  const lensRadius = Math.max(5, Math.min(dims.y, dims.z) * 0.22);
  const lens = cylinder(lensRadius, Math.max(6, dims.x * 0.18), palette.lens, 36);
  lens.position.set(dims.x * 0.28, 0, -dims.z * 0.05);
  group.add(lens);
  const emitter = cylinder(lensRadius * 0.55, Math.max(5, dims.x * 0.12), palette.connector, 28);
  emitter.rotation.z = Math.PI / 2;
  emitter.position.set(dims.x * 0.24, dims.y * 0.27, -dims.z * 0.05);
  group.add(emitter);
}

function addPowerModule(group, dims, palette, profile) {
  group.add(roundedBox(dims, palette.generic, 0.08));
  const terminalCount = /distribution|driver/.test(profile) ? 6 : /contactor/.test(profile) ? 4 : 2;
  for (let index = 0; index < terminalCount; index += 1) {
    const terminal = cylinder(Math.max(3, dims.y * 0.045), Math.max(5, dims.z * 0.16), index % 2 ? palette.positive : palette.terminal, 20);
    terminal.position.set(-dims.x * 0.38 + index * (dims.x * 0.76 / Math.max(1, terminalCount - 1)), dims.y * 0.35, dims.z / 2 + Math.max(2, dims.z * 0.06));
    group.add(terminal);
  }
}

function addServiceDeck(group, dims, palette) {
  const plateThickness = Math.max(3, Math.min(dims.z, 10));
  const plate = roundedBox({ x: dims.x, y: dims.y, z: plateThickness }, palette.deck, 0.025);
  group.add(plate);
  const railWidth = Math.max(5, Math.min(14, dims.y * 0.035));
  [-1, 1].forEach((side) => {
    const rail = roundedBox({ x: dims.x * 0.92, y: railWidth, z: Math.max(2, plateThickness * 0.55) }, palette.frameEdge, 0.04);
    rail.position.set(0, side * (dims.y / 2 - railWidth), plateThickness * 0.28);
    group.add(rail);
  });
  const standoffRadius = Math.max(2.5, Math.min(6, dims.y * 0.018));
  [-1, 1].forEach((sx) => [-1, 1].forEach((sy) => {
    const standoff = cylinderZ(standoffRadius, Math.max(3, plateThickness * 0.8), palette.aluminum, 20);
    standoff.position.set(sx * dims.x * 0.42, sy * dims.y * 0.4, plateThickness * 0.38);
    group.add(standoff);
  }));
}

function addMotorBracket(group, dims, palette) {
  const thickness = Math.max(3, Math.min(dims.y, 14));
  const upright = roundedBox({ x: dims.x, y: thickness, z: dims.z }, palette.aluminum, 0.025);
  group.add(upright);
  const flangeDepth = Math.max(thickness * 3.2, Math.min(36, dims.z * 0.42));
  const base = roundedBox({ x: dims.x, y: flangeDepth, z: thickness }, palette.frameEdge, 0.025);
  base.position.set(0, (flangeDepth - thickness) / 2, -dims.z / 2 + thickness / 2);
  group.add(base);
  [-1, 1].forEach((side) => {
    const hole = cylinder(Math.max(2, dims.z * 0.045), thickness + 2, palette.negative, 18);
    hole.position.set(side * dims.x * 0.3, -thickness * 0.1, dims.z * 0.12);
    group.add(hole);
  });
}

function addSensorRail(group, dims, palette) {
  const thickness = Math.max(3, Math.min(dims.x, dims.y, 12));
  group.add(roundedBox(dims, palette.frameEdge, 0.025));
  const longAxisX = dims.x >= dims.y;
  const padCount = longAxisX ? 3 : 2;
  for (let index = 0; index < padCount; index += 1) {
    const ratio = padCount === 1 ? 0 : index / (padCount - 1) - 0.5;
    const pad = roundedBox({
      x: longAxisX ? Math.max(12, dims.x * 0.12) : thickness * 1.8,
      y: longAxisX ? thickness * 1.8 : Math.max(12, dims.y * 0.22),
      z: Math.max(5, Math.min(14, dims.z * 0.16)),
    }, palette.aluminum, 0.04);
    pad.position.set(longAxisX ? ratio * dims.x * 0.72 : 0, longAxisX ? 0 : ratio * dims.y * 0.58, dims.z * 0.36);
    group.add(pad);
  }
}

function addEmergencyStop(group, dims, palette) {
  const baseHeight = Math.max(8, dims.z * 0.38);
  const base = roundedBox({ x: dims.x * 0.86, y: dims.y * 0.86, z: baseHeight }, palette.negative, 0.09);
  base.position.z = -dims.z / 2 + baseHeight / 2;
  group.add(base);
  const collar = cylinderZ(Math.min(dims.x, dims.y) * 0.29, Math.max(4, dims.z * 0.12), palette.terminal, 32);
  collar.position.z = -dims.z * 0.06;
  group.add(collar);
  const mushroom = cylinderZ(Math.min(dims.x, dims.y) * 0.4, Math.max(8, dims.z * 0.32), palette.positive, 40);
  mushroom.position.z = dims.z * 0.22;
  group.add(mushroom);
}

function addStructuralMount(group, dims, palette) {
  const thickness = Math.max(3, Math.min(dims.y, dims.z, 10));
  const spine = roundedBox({ x: dims.x, y: thickness, z: dims.z }, palette.aluminum, 0.025);
  group.add(spine);
  const foot = roundedBox({ x: dims.x, y: Math.max(thickness * 2.5, dims.y), z: thickness }, palette.frameEdge, 0.025);
  foot.position.z = -dims.z / 2 + thickness / 2;
  group.add(foot);
}


function cylinderZ(radius, height, material, segments = 32) {
  const mesh = cylinder(radius, height, material, segments);
  mesh.rotation.x = Math.PI / 2;
  return mesh;
}

function addCable(group, points, radius, material) {
  const curve = new THREE.CatmullRomCurve3(points.map((point) => new THREE.Vector3(point.x, point.y, point.z)));
  const mesh = new THREE.Mesh(new THREE.TubeGeometry(curve, Math.max(8, points.length * 5), radius, 8, false), material);
  mesh.castShadow = true;
  group.add(mesh);
  return mesh;
}



function addMountHoles(group, dims, palette, inset = 0.12, z = 0) {
  const radius = Math.max(0.8, Math.min(2.2, Math.min(dims.x, dims.y) * 0.035));
  [-1, 1].forEach((sx) => [-1, 1].forEach((sy) => {
    const hole = cylinderZ(radius, Math.max(2.5, dims.z * 0.35), palette.negative, 16);
    hole.position.set(sx * dims.x * (0.5 - inset), sy * dims.y * (0.5 - inset), z);
    group.add(hole);
  }));
}

function addHeaderRow(group, count, start, step, y, z, palette, pinHeight = 5, material = null) {
  for (let index = 0; index < count; index += 1) {
    const pin = regularBox({ x: 1.25, y: 1.25, z: pinHeight }, material || palette.terminal);
    pin.position.set(start + index * step, y, z + pinHeight / 2);
    group.add(pin);
  }
}

function addFinnedHeatsink(group, x, y, z, width, depth, height, palette) {
  const base = roundedBox({ x: width, y: depth, z: Math.max(2, height * 0.18) }, palette.heatsink, 0.02);
  base.position.set(x, y, z);
  group.add(base);
  const finCount = 7;
  for (let index = 0; index < finCount; index += 1) {
    const fin = regularBox({ x: Math.max(1, width * 0.025), y: depth * 0.9, z: height * 0.72 }, palette.heatsink);
    fin.position.set(x - width * 0.38 + index * width * 0.126, y, z + height * 0.42);
    group.add(fin);
  }
}

function addCsiCameraModuleTwin(group, dims, palette, exact = false) {
  const boardZ = Math.max(1.8, dims.z * 0.16);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, palette.pcb, 0.04);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  addMountHoles(group, dims, palette, 0.14, -dims.z / 2 + boardZ * 0.58);

  const housingSize = Math.min(dims.x, dims.y) * (exact ? 0.46 : 0.42);
  const housing = roundedBox({ x: housingSize, y: housingSize, z: Math.max(5, dims.z * 0.46) }, palette.negative, 0.08);
  housing.position.set(0, 0, -dims.z * 0.08);
  group.add(housing);
  const lensBase = cylinderZ(housingSize * 0.34, Math.max(4, dims.z * 0.25), palette.motor, 36);
  lensBase.position.z = dims.z * 0.18;
  group.add(lensBase);
  const lens = cylinderZ(housingSize * 0.24, Math.max(3, dims.z * 0.29), palette.lens, 40);
  lens.position.z = dims.z * 0.30;
  group.add(lens);
  const ribbon = roundedBox({ x: dims.x * 0.62, y: Math.max(3, dims.y * 0.13), z: Math.max(2, dims.z * 0.12) }, palette.connector, 0.03);
  ribbon.position.set(0, -dims.y * 0.39, -dims.z * 0.28);
  group.add(ribbon);
}

function addSingleBoardComputerTwin(group, dims, palette, exact = false) {
  const boardZ = Math.max(2.2, dims.z * 0.14);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, palette.pcb, 0.05);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  addMountHoles(group, dims, palette, 0.09, -dims.z / 2 + boardZ * 0.7);
  const soc = roundedBox({ x: dims.x * 0.22, y: dims.y * 0.25, z: Math.max(2.8, dims.z * 0.18) }, palette.chip, 0.04);
  soc.position.set(-dims.x * 0.08, 0, -dims.z / 2 + boardZ + soc.geometry.parameters.height / 2);
  group.add(soc);
  const ram = roundedBox({ x: dims.x * 0.16, y: dims.y * 0.19, z: Math.max(2.3, dims.z * 0.13) }, palette.chip, 0.04);
  ram.position.set(dims.x * 0.17, dims.y * 0.03, -dims.z / 2 + boardZ + ram.geometry.parameters.height / 2);
  group.add(ram);

  const usbStack = roundedBox({ x: dims.x * 0.23, y: dims.y * 0.23, z: dims.z * 0.55 }, palette.connector, 0.04);
  usbStack.position.set(dims.x * 0.37, dims.y * 0.20, -dims.z * 0.06);
  group.add(usbStack);
  const ethernet = roundedBox({ x: dims.x * 0.22, y: dims.y * 0.28, z: dims.z * 0.60 }, palette.connector, 0.04);
  ethernet.position.set(dims.x * 0.37, -dims.y * 0.22, -dims.z * 0.03);
  group.add(ethernet);
  [-0.26, -0.08, 0.10].forEach((ratio, index) => {
    const sideConnector = roundedBox({ x: dims.x * (index === 2 ? 0.12 : 0.10), y: Math.max(4, dims.y * 0.10), z: Math.max(4, dims.z * 0.25) }, index === 2 ? palette.plasticWhite : palette.connector, 0.03);
    sideConnector.position.set(ratio * dims.x, -dims.y * 0.49, -dims.z * 0.18);
    group.add(sideConnector);
  });
  const gpioBase = roundedBox({ x: dims.x * 0.55, y: Math.max(4, dims.y * 0.10), z: Math.max(3, dims.z * 0.16) }, palette.negative, 0.02);
  gpioBase.position.set(-dims.x * 0.12, dims.y * 0.42, -dims.z * 0.25);
  group.add(gpioBase);
  addHeaderRow(group, exact ? 20 : 14, -dims.x * 0.36, dims.x * (exact ? 0.038 : 0.052), dims.y * 0.42, -dims.z * 0.24, palette, dims.z * 0.38);
}

function addDevelopmentBoardTwin(group, dims, palette, exact = false) {
  const boardZ = Math.max(2.2, dims.z * 0.13);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, exact ? palette.pcbBlue : palette.pcb, 0.04);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  addMountHoles(group, dims, palette, 0.08, -dims.z / 2 + boardZ * 0.7);
  const divider = regularBox({ x: dims.x * 0.018, y: dims.y * 0.90, z: Math.max(1.5, dims.z * 0.10) }, palette.plasticWhite);
  divider.position.set(-dims.x * 0.18, 0, -dims.z * 0.30);
  group.add(divider);
  const mcu = roundedBox({ x: dims.x * 0.18, y: dims.y * 0.20, z: Math.max(2.5, dims.z * 0.14) }, palette.chip, 0.04);
  mcu.position.set(dims.x * 0.12, 0, -dims.z / 2 + boardZ + mcu.geometry.parameters.height / 2);
  group.add(mcu);
  const stlink = roundedBox({ x: dims.x * 0.18, y: dims.y * 0.22, z: Math.max(2.4, dims.z * 0.13) }, palette.chip, 0.04);
  stlink.position.set(-dims.x * 0.34, 0, -dims.z / 2 + boardZ + stlink.geometry.parameters.height / 2);
  group.add(stlink);
  const usb = roundedBox({ x: dims.x * 0.12, y: dims.y * 0.18, z: dims.z * 0.33 }, palette.connector, 0.03);
  usb.position.set(-dims.x * 0.47, 0, -dims.z * 0.16);
  group.add(usb);
  [-1, 1].forEach((side) => {
    const header = roundedBox({ x: dims.x * 0.58, y: Math.max(4, dims.y * 0.075), z: Math.max(4, dims.z * 0.24) }, palette.negative, 0.02);
    header.position.set(dims.x * 0.09, side * dims.y * 0.38, -dims.z * 0.18);
    group.add(header);
  });
}

function addImuBreakoutTwin(group, dims, palette, exact = false) {
  const boardZ = Math.max(1.8, dims.z * 0.20);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, exact ? palette.pcbPurple : palette.pcbBlue, 0.05);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  addMountHoles(group, dims, palette, 0.13, -dims.z / 2 + boardZ * 0.7);
  const sensor = roundedBox({ x: dims.x * 0.30, y: dims.y * 0.34, z: Math.max(2.4, dims.z * 0.28) }, palette.chip, 0.04);
  sensor.position.set(0, dims.y * 0.04, -dims.z / 2 + boardZ + sensor.geometry.parameters.height / 2);
  group.add(sensor);
  const headerBase = roundedBox({ x: dims.x * 0.65, y: Math.max(3, dims.y * 0.14), z: Math.max(2, dims.z * 0.18) }, palette.negative, 0.02);
  headerBase.position.set(0, -dims.y * 0.39, -dims.z * 0.27);
  group.add(headerBase);
  addHeaderRow(group, 6, -dims.x * 0.25, dims.x * 0.10, -dims.y * 0.39, -dims.z * 0.24, palette, dims.z * 0.52);
}

function addTofModuleTwin(group, dims, palette, exact = false) {
  const boardZ = Math.max(1.6, dims.z * 0.22);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, exact ? palette.pcbRed : palette.pcbBlue, 0.04);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  const packageBody = roundedBox({ x: dims.x * 0.36, y: dims.y * 0.44, z: Math.max(2.2, dims.z * 0.28) }, palette.negative, 0.04);
  packageBody.position.set(0, dims.y * 0.10, -dims.z * 0.04);
  group.add(packageBody);
  const aperture = cylinderZ(Math.min(dims.x, dims.y) * 0.10, Math.max(2.5, dims.z * 0.32), palette.lens, 24);
  aperture.position.set(0, dims.y * 0.10, dims.z * 0.16);
  group.add(aperture);
  const headerBase = roundedBox({ x: dims.x * 0.70, y: Math.max(2.6, dims.y * 0.14), z: Math.max(2, dims.z * 0.15) }, palette.negative, 0.02);
  headerBase.position.set(0, -dims.y * 0.40, -dims.z * 0.27);
  group.add(headerBase);
  addHeaderRow(group, 6, -dims.x * 0.27, dims.x * 0.108, -dims.y * 0.40, -dims.z * 0.25, palette, dims.z * 0.50);
}

function addDualMotorDriverTwin(group, dims, palette, exact = false) {
  const boardZ = Math.max(3, dims.z * 0.12);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, exact ? palette.pcbBlue : palette.pcb, 0.04);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  addMountHoles(group, dims, palette, 0.07, -dims.z / 2 + boardZ * 0.7);
  addFinnedHeatsink(group, -dims.x * 0.20, 0, -dims.z * 0.16, dims.x * 0.27, dims.y * 0.44, dims.z * 0.55, palette);
  addFinnedHeatsink(group, dims.x * 0.20, 0, -dims.z * 0.16, dims.x * 0.27, dims.y * 0.44, dims.z * 0.55, palette);
  const terminalCount = 6;
  for (let index = 0; index < terminalCount; index += 1) {
    const block = roundedBox({ x: dims.x * 0.105, y: dims.y * 0.16, z: dims.z * 0.23 }, index < 2 ? palette.plasticBlue : palette.connector, 0.04);
    block.position.set(-dims.x * 0.34 + index * dims.x * 0.137, dims.y * 0.39, -dims.z * 0.20);
    group.add(block);
    const screw = cylinderZ(Math.max(1.2, dims.x * 0.012), dims.z * 0.07, palette.aluminum, 18);
    screw.position.set(block.position.x, block.position.y, block.position.z + dims.z * 0.15);
    group.add(screw);
  }
  const controlHeader = roundedBox({ x: dims.x * 0.42, y: dims.y * 0.09, z: dims.z * 0.16 }, palette.negative, 0.02);
  controlHeader.position.set(0, -dims.y * 0.41, -dims.z * 0.25);
  group.add(controlHeader);
}

function addDcContactorTwin(group, dims, palette, exact = false) {
  const body = roundedBox({ x: dims.x * 0.88, y: dims.y * 0.84, z: dims.z * 0.72 }, palette.negative, 0.10);
  body.position.z = -dims.z * 0.04;
  group.add(body);
  const cap = roundedBox({ x: dims.x * 0.72, y: dims.y * 0.72, z: dims.z * 0.20 }, exact ? palette.plasticBlue : palette.generic, 0.08);
  cap.position.z = dims.z * 0.35;
  group.add(cap);
  [-1, 1].forEach((side) => {
    const stud = cylinderZ(Math.max(4, dims.x * 0.065), dims.z * 0.24, palette.copperBright, 28);
    stud.position.set(side * dims.x * 0.25, 0, dims.z * 0.55);
    group.add(stud);
    const nut = cylinderZ(Math.max(5, dims.x * 0.082), dims.z * 0.08, palette.aluminum, 6);
    nut.position.set(side * dims.x * 0.25, 0, dims.z * 0.67);
    group.add(nut);
  });
  [-1, 1].forEach((side) => {
    const coil = roundedBox({ x: dims.x * 0.08, y: dims.y * 0.12, z: dims.z * 0.16 }, palette.connector, 0.03);
    coil.position.set(side * dims.x * 0.18, -dims.y * 0.48, -dims.z * 0.12);
    group.add(coil);
  });
  [-1, 1].forEach((side) => {
    const foot = roundedBox({ x: dims.x * 0.18, y: dims.y * 0.22, z: dims.z * 0.06 }, palette.frameEdge, 0.03);
    foot.position.set(side * dims.x * 0.37, 0, -dims.z * 0.49);
    group.add(foot);
  });
}

function addBoltDownFuseTwin(group, dims, palette, exact = false) {
  const blade = roundedBox({ x: dims.x, y: dims.y * 0.68, z: Math.max(2, dims.z * 0.18) }, palette.copperBright, 0.04);
  blade.position.z = -dims.z * 0.24;
  group.add(blade);
  const body = roundedBox({ x: dims.x * 0.48, y: dims.y * 0.82, z: dims.z * 0.68 }, exact ? palette.plasticWhite : palette.connector, 0.10);
  body.position.z = dims.z * 0.06;
  group.add(body);
  [-1, 1].forEach((side) => {
    const bolt = cylinderZ(Math.max(2.5, dims.y * 0.16), dims.z * 0.30, palette.aluminum, 24);
    bolt.position.set(side * dims.x * 0.38, 0, dims.z * 0.06);
    group.add(bolt);
  });
  const window = roundedBox({ x: dims.x * 0.22, y: dims.y * 0.42, z: dims.z * 0.06 }, palette.batteryLabel, 0.06);
  window.position.z = dims.z * 0.43;
  group.add(window);
}

function addBusbarTwin(group, dims, palette, exact = false) {
  const base = roundedBox(dims, exact ? palette.plasticBlue : palette.positive, 0.08);
  group.add(base);
  const bar = roundedBox({ x: dims.x * 0.88, y: dims.y * 0.38, z: dims.z * 0.16 }, palette.copperBright, 0.04);
  bar.position.z = dims.z * 0.38;
  group.add(bar);
  const studCount = Math.max(4, Math.min(8, Math.round(dims.x / 24)));
  for (let index = 0; index < studCount; index += 1) {
    const x = -dims.x * 0.38 + index * (dims.x * 0.76 / Math.max(1, studCount - 1));
    const stud = cylinderZ(Math.max(2.5, dims.y * 0.09), dims.z * 0.28, palette.copperBright, 24);
    stud.position.set(x, 0, dims.z * 0.56);
    group.add(stud);
    const nut = cylinderZ(Math.max(3.4, dims.y * 0.12), dims.z * 0.08, palette.aluminum, 6);
    nut.position.set(x, 0, dims.z * 0.70);
    group.add(nut);
  }
}

function addDcDcRegulatorTwin(group, dims, palette, exact = false) {
  const boardZ = Math.max(2.2, dims.z * 0.16);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, exact ? palette.pcbRed : palette.pcbBlue, 0.04);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  addMountHoles(group, dims, palette, 0.10, -dims.z / 2 + boardZ * 0.7);
  const inductor = roundedBox({ x: dims.x * 0.32, y: dims.y * 0.38, z: dims.z * 0.52 }, palette.silicon, 0.10);
  inductor.position.set(0, 0, -dims.z * 0.03);
  group.add(inductor);
  [-1, 1].forEach((side) => {
    const cap = cylinderZ(Math.max(3, dims.y * 0.09), dims.z * 0.45, palette.motorBand, 28);
    cap.position.set(side * dims.x * 0.25, dims.y * 0.08, -dims.z * 0.02);
    group.add(cap);
    const terminal = roundedBox({ x: dims.x * 0.17, y: dims.y * 0.20, z: dims.z * 0.28 }, palette.plasticBlue, 0.04);
    terminal.position.set(side * dims.x * 0.38, -dims.y * 0.25, -dims.z * 0.18);
    group.add(terminal);
  });
}

function addLevelTranslatorTwin(group, dims, palette, exact = false) {
  const boardZ = Math.max(1.5, dims.z * 0.23);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, exact ? palette.pcbRed : palette.pcbBlue, 0.04);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  for (let index = 0; index < 4; index += 1) {
    const chip = roundedBox({ x: dims.x * 0.10, y: dims.y * 0.16, z: Math.max(1.6, dims.z * 0.18) }, palette.chip, 0.03);
    chip.position.set(-dims.x * 0.24 + index * dims.x * 0.16, 0, -dims.z * 0.12);
    group.add(chip);
  }
  [-1, 1].forEach((side) => {
    const rail = roundedBox({ x: dims.x * 0.78, y: Math.max(2, dims.y * 0.12), z: Math.max(1.8, dims.z * 0.15) }, palette.negative, 0.02);
    rail.position.set(0, side * dims.y * 0.37, -dims.z * 0.22);
    group.add(rail);
    addHeaderRow(group, 6, -dims.x * 0.31, dims.x * 0.124, side * dims.y * 0.37, -dims.z * 0.20, palette, dims.z * 0.58);
  });
}

function addPayloadBoxTwin(group, dims, palette) {
  const box = roundedBox(dims, palette.cardboard, 0.03);
  group.add(box);
  const tape = regularBox({ x: dims.x * 0.10, y: dims.y * 1.01, z: dims.z * 1.01 }, palette.terminal);
  group.add(tape);
  const label = roundedBox({ x: dims.x * 0.42, y: dims.y * 0.015, z: dims.z * 0.26 }, palette.plasticWhite, 0.03);
  label.position.y = -dims.y * 0.508;
  group.add(label);
}



function addEnclosureTwin(group, dims, palette) {
  const body = roundedBox({ x: dims.x, y: dims.y, z: dims.z * 0.82 }, palette.generic, 0.08);
  body.position.z = -dims.z * 0.09;
  group.add(body);
  const lid = roundedBox({ x: dims.x * 0.96, y: dims.y * 0.96, z: Math.max(3, dims.z * 0.12) }, palette.frameEdge, 0.05);
  lid.position.z = dims.z * 0.42;
  group.add(lid);
  addMountHoles(group, dims, palette, 0.08, dims.z * 0.47);
  [-1, 1].forEach((side) => {
    const foot = roundedBox({ x: dims.x * 0.18, y: dims.y * 0.12, z: Math.max(3, dims.z * 0.06) }, palette.negative, 0.04);
    foot.position.set(side * dims.x * 0.34, 0, -dims.z * 0.47);
    group.add(foot);
  });
}

function addStructuralFrameTwin(group, dims, palette) {
  const rail = Math.max(8, Math.min(24, Math.min(dims.y, dims.z) * 0.28));
  [-1, 1].forEach((side) => {
    const longRail = roundedBox({ x: dims.x, y: rail, z: rail }, palette.frame, 0.08);
    longRail.position.set(0, side * (dims.y / 2 - rail / 2), 0);
    group.add(longRail);
  });
  [-1, 0, 1].forEach((position) => {
    const cross = roundedBox({ x: rail, y: Math.max(rail, dims.y - rail * 1.4), z: rail }, palette.frameEdge, 0.08);
    cross.position.set(position * (dims.x / 2 - rail), 0, 0);
    group.add(cross);
  });
}

function addRelayModuleTwin(group, dims, palette) {
  const body = roundedBox({ x: dims.x * 0.78, y: dims.y * 0.74, z: dims.z * 0.72 }, palette.plasticWhite, 0.08);
  body.position.z = dims.z * 0.02;
  group.add(body);
  const base = roundedBox({ x: dims.x, y: dims.y, z: dims.z * 0.20 }, palette.negative, 0.05);
  base.position.z = -dims.z * 0.40;
  group.add(base);
  for (let index = 0; index < 6; index += 1) {
    const terminal = roundedBox({ x: dims.x * 0.10, y: dims.y * 0.16, z: dims.z * 0.18 }, palette.connector, 0.03);
    terminal.position.set(-dims.x * 0.30 + index * dims.x * 0.12, dims.y * 0.38, -dims.z * 0.30);
    group.add(terminal);
  }
  const indicator = cylinderZ(Math.max(2, dims.x * 0.035), dims.z * 0.05, palette.positive, 20);
  indicator.position.set(dims.x * 0.22, -dims.y * 0.20, dims.z * 0.39);
  group.add(indicator);
}

function addConnectorModuleTwin(group, dims, palette) {
  const body = roundedBox(dims, palette.negative, 0.10);
  group.add(body);
  const face = roundedBox({ x: dims.x * 0.82, y: dims.y * 0.08, z: dims.z * 0.72 }, palette.connector, 0.04);
  face.position.y = -dims.y * 0.52;
  group.add(face);
  const contacts = Math.max(2, Math.min(8, Math.round(dims.x / 8)));
  for (let index = 0; index < contacts; index += 1) {
    const contact = cylinder(Math.max(1.2, dims.z * 0.045), dims.y * 0.10, palette.terminal, 16);
    contact.position.set(-dims.x * 0.30 + index * (dims.x * 0.60 / Math.max(1, contacts - 1)), -dims.y * 0.57, 0);
    group.add(contact);
  }
  const key = roundedBox({ x: dims.x * 0.18, y: dims.y * 0.12, z: dims.z * 0.18 }, palette.plasticBlue, 0.03);
  key.position.set(0, dims.y * 0.50, dims.z * 0.24);
  group.add(key);
}

function addLiFePO4BatteryTwin(group, dims, palette) {
  addBattery(group, dims, palette);
  [-1, 1].forEach((side) => {
    const handle = roundedBox({ x: dims.x * 0.22, y: dims.y * 0.10, z: dims.z * 0.10 }, palette.negative, 0.18);
    handle.position.set(side * dims.x * 0.25, 0, dims.z * 0.51);
    group.add(handle);
  });
}


function addDroneFrame(group, dims, palette, part) {
  const metadata = part?.metadata || {};
  const armThickness = Math.max(3, Math.min(Math.max(4, dims.z - 1), finite(metadata.arm_thickness_mm, 6)));
  const plateThickness = Math.max(1.8, Math.min(3.2, armThickness * 0.42));
  const centerX = Math.max(58, Math.min(dims.x * 0.46, 88));
  const centerY = Math.max(48, Math.min(dims.y * 0.5, 72));
  const authoredMounts = Array.isArray(metadata.motor_mount_positions)
    ? metadata.motor_mount_positions.filter((mount) => Number.isFinite(Number(mount?.x)) && Number.isFinite(Number(mount?.y)))
    : [];
  const diagonal = finite(metadata.motor_diagonal_mm, finite(metadata.wheelbase_mm, 0));
  const ratioNorm = Math.hypot(dims.x, dims.y) || 1;
  const fallbackX = diagonal > 0 ? (diagonal * dims.x) / ratioNorm / 2 : dims.x * 0.35;
  const fallbackY = diagonal > 0 ? (diagonal * dims.y) / ratioNorm / 2 : dims.y * 0.35;
  const mounts = authoredMounts.length >= 4 ? authoredMounts.slice(0, 4) : [
    { slot: "front_right", x: fallbackX, y: fallbackY },
    { slot: "rear_right", x: -fallbackX, y: fallbackY },
    { slot: "rear_left", x: -fallbackX, y: -fallbackY },
    { slot: "front_left", x: fallbackX, y: -fallbackY },
  ];

  const lowerPlate = roundedBox({ x: centerX, y: centerY, z: plateThickness }, palette.carbon, 0.03);
  lowerPlate.position.z = -dims.z / 2 + plateThickness / 2;
  group.add(lowerPlate);
  const upperPlate = roundedBox({ x: centerX * 0.82, y: centerY * 0.82, z: plateThickness }, palette.carbonEdge, 0.03);
  upperPlate.position.z = dims.z / 2 - plateThickness / 2;
  group.add(upperPlate);

  // The arm top is the motor mounting datum. Keep it at the top of the frame
  // envelope so a motor whose lower face touches frame top does not visibly float.
  const armZ = dims.z / 2 - armThickness / 2 - 0.2;
  mounts.forEach((mount) => {
    const x = finite(mount.x);
    const y = finite(mount.y);
    const length = Math.hypot(x, y);
    const arm = roundedBox({ x: length + 12, y: 15, z: armThickness }, palette.carbon, 0.04);
    arm.position.set(x / 2, y / 2, armZ);
    arm.rotation.z = Math.atan2(y, x);
    group.add(arm);
    const pad = cylinderZ(16, armThickness + 0.8, palette.carbonEdge, 32);
    pad.position.set(x, y, armZ);
    group.add(pad);
    [45, 135, 225, 315].forEach((angle) => {
      const hole = cylinderZ(1.7, armThickness + 1.4, palette.negative, 16);
      hole.position.set(x + Math.cos(radians(angle)) * 8, y + Math.sin(radians(angle)) * 8, armZ);
      group.add(hole);
    });
  });

  const stackSpacing = finite(metadata.mount_pattern_mm, finite(metadata.stack_pattern_mm, 30.5)) / 2;
  [-1, 1].forEach((sx) => [-1, 1].forEach((sy) => {
    const standoff = cylinderZ(2.4, Math.max(5, dims.z * 0.7), palette.aluminum, 20);
    standoff.position.set(sx * stackSpacing, sy * stackSpacing, 0);
    group.add(standoff);
  }));

  const forwardAxis = String(metadata.forward_axis || "+Y").toUpperCase();
  const cameraMount = metadata.camera_mount_position || {};
  if (forwardAxis.includes("X")) {
    const sign = forwardAxis.startsWith("-") ? -1 : 1;
    const cameraX = Number.isFinite(Number(cameraMount.x)) ? finite(cameraMount.x) : sign * Math.max(...mounts.map((mount) => sign * finite(mount.x))) * 0.62;
    [-1, 1].forEach((side) => {
      const cameraSide = roundedBox({ x: 30, y: 3, z: 24 }, palette.aluminum, 0.04);
      cameraSide.position.set(cameraX, side * 13, 1);
      group.add(cameraSide);
    });
  } else {
    const sign = forwardAxis.startsWith("-") ? -1 : 1;
    const cameraY = Number.isFinite(Number(cameraMount.y)) ? finite(cameraMount.y) : sign * Math.max(...mounts.map((mount) => sign * finite(mount.y))) * 0.62;
    [-1, 1].forEach((side) => {
      const cameraSide = roundedBox({ x: 3, y: 30, z: 24 }, palette.aluminum, 0.04);
      cameraSide.position.set(side * 13, cameraY, 1);
      group.add(cameraSide);
    });
  }

  const batteryEnvelope = metadata.battery_mount_envelope || {};
  const batteryDims = batteryEnvelope.dimensions || {};
  const batteryPosition = batteryEnvelope.position || {};
  const hasBatteryEnvelope = Number.isFinite(Number(batteryDims.x)) && Number.isFinite(Number(batteryDims.y));
  const padX = hasBatteryEnvelope
    ? Math.min(dims.x * 0.64, Math.max(42, finite(batteryDims.x) * 0.94))
    : (forwardAxis.includes("X") ? Math.min(100, dims.x * 0.62) : 42);
  const padY = hasBatteryEnvelope
    ? Math.min(dims.y * 0.64, Math.max(36, finite(batteryDims.y) * 1.08))
    : (forwardAxis.includes("X") ? 42 : Math.min(92, dims.y * 0.66));
  const batteryPad = roundedBox({ x: padX, y: padY, z: 2.2 }, palette.silicon, 0.05);
  batteryPad.position.set(finite(batteryPosition.x), finite(batteryPosition.y), dims.z / 2 + 1.1);
  group.add(batteryPad);
  const strapOffset = (forwardAxis.includes("X") ? padX : padY) * 0.24;
  [-1, 1].forEach((offset) => {
    const strapSlot = forwardAxis.includes("X")
      ? roundedBox({ x: 4, y: padY * 1.04, z: 2.6 }, palette.negative, 0.02)
      : roundedBox({ x: padX * 1.04, y: 4, z: 2.6 }, palette.negative, 0.02);
    strapSlot.position.set(
      finite(batteryPosition.x) + (forwardAxis.includes("X") ? offset * strapOffset : 0),
      finite(batteryPosition.y) + (forwardAxis.includes("X") ? 0 : offset * strapOffset),
      dims.z / 2 + 1.2,
    );
    group.add(strapSlot);
  });
}

function addTriBladePropeller(group, dims, palette, part) {
  const radius = Math.max(20, Math.min(dims.x, dims.y) / 2);
  const thickness = Math.max(1.2, Math.min(4, dims.z * 0.45));
  const hubRadius = Math.max(5, radius * 0.09);
  const bladeShape = new THREE.Shape();
  bladeShape.moveTo(hubRadius * 0.7, -hubRadius * 0.42);
  bladeShape.bezierCurveTo(radius * 0.28, -radius * 0.18, radius * 0.72, -radius * 0.13, radius * 0.96, -radius * 0.035);
  bladeShape.bezierCurveTo(radius * 1.01, radius * 0.005, radius * 0.78, radius * 0.14, radius * 0.42, radius * 0.18);
  bladeShape.bezierCurveTo(radius * 0.22, radius * 0.16, hubRadius * 0.8, hubRadius * 0.46, hubRadius * 0.7, hubRadius * 0.42);
  bladeShape.closePath();
  for (let index = 0; index < 3; index += 1) {
    const geometry = new THREE.ExtrudeGeometry(bladeShape, { depth: thickness, bevelEnabled: true, bevelSize: 0.8, bevelThickness: 0.6, bevelSegments: 2 });
    geometry.translate(0, 0, -thickness / 2);
    const blade = new THREE.Mesh(geometry, index % 2 ? palette.propellerEdge : palette.propeller);
    blade.rotation.z = (index * Math.PI * 2) / 3 + (part?.metadata?.rotation_direction === "ccw" ? Math.PI / 8 : -Math.PI / 8);
    blade.castShadow = true;
    group.add(blade);
  }
  const hub = cylinderZ(hubRadius, thickness * 2.5, palette.aluminum, 32);
  group.add(hub);
  const nut = cylinderZ(hubRadius * 0.55, thickness * 3.2, palette.terminal, 24);
  nut.position.z = thickness * 1.4;
  group.add(nut);
}

function addBrushlessMotor(group, dims, palette) {
  const diameter = Math.min(dims.x, dims.y);
  const height = dims.z;
  const base = cylinderZ(diameter * 0.46, Math.max(2.5, height * 0.18), palette.aluminum, 40);
  base.position.z = -height * 0.4;
  group.add(base);
  const stator = cylinderZ(diameter * 0.36, height * 0.54, palette.copper, 40);
  stator.position.z = -height * 0.08;
  group.add(stator);
  const bell = cylinderZ(diameter * 0.49, height * 0.66, palette.motor, 48);
  bell.position.z = height * 0.08;
  group.add(bell);
  const top = cylinderZ(diameter * 0.36, Math.max(2.2, height * 0.13), palette.motorBand, 40);
  top.position.z = height * 0.43;
  group.add(top);
  const shaft = cylinderZ(Math.max(2.2, diameter * 0.09), height * 0.55, palette.aluminum, 24);
  shaft.position.z = height * 0.55;
  group.add(shaft);
  const nut = cylinderZ(Math.max(3.4, diameter * 0.14), 4, palette.terminal, 6);
  nut.position.z = height * 0.86;
  group.add(nut);
  [-1, 0, 1].forEach((offset, index) => {
    addCable(group, [
      { x: offset * 2.2, y: -diameter * 0.3, z: -height * 0.38 },
      { x: offset * 3.1, y: -diameter * 0.7, z: -height * 0.32 },
      { x: offset * 4.2, y: -diameter * 1.05, z: -height * 0.3 },
    ], 0.7, [palette.wireRed, palette.wireBlack, palette.yellow][index]);
  });
}

function addMountingHoles(group, dims, palette, spacing = 30.5) {
  const maxSpacing = Math.min(spacing, dims.x * 0.72, dims.y * 0.72) / 2;
  [-1, 1].forEach((sx) => [-1, 1].forEach((sy) => {
    const hole = cylinderZ(Math.max(1.6, Math.min(dims.x, dims.y) * 0.045), dims.z + 2, palette.negative, 18);
    hole.position.set(sx * maxSpacing, sy * maxSpacing, 0);
    group.add(hole);
  }));
}

function addFourInOneEsc(group, dims, palette, part) {
  const boardZ = Math.max(2.4, dims.z * 0.28);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, palette.pcbDark, 0.035);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  addMountingHoles(group, dims, palette, finite(part?.metadata?.mount_pattern_mm, 30.5));
  const fetX = dims.x * 0.12;
  const fetY = dims.y * 0.14;
  for (let side = -1; side <= 1; side += 2) {
    for (let index = 0; index < 6; index += 1) {
      const fet = roundedBox({ x: fetX, y: fetY, z: Math.max(2.2, dims.z * 0.28) }, palette.chip, 0.03);
      fet.position.set(side * dims.x * 0.32, -dims.y * 0.34 + index * dims.y * 0.135, -dims.z * 0.05);
      group.add(fet);
    }
  }
  const controller = roundedBox({ x: dims.x * 0.22, y: dims.y * 0.22, z: Math.max(2.5, dims.z * 0.3) }, palette.chip, 0.04);
  controller.position.z = -dims.z * 0.03;
  group.add(controller);
  [-1, 1].forEach((side) => {
    const pad = roundedBox({ x: dims.x * 0.2, y: dims.y * 0.13, z: 1.2 }, side > 0 ? palette.positive : palette.copper, 0.02);
    pad.position.set(side * dims.x * 0.34, dims.y * 0.41, dims.z * 0.1);
    group.add(pad);
  });
  for (let channel = 0; channel < 4; channel += 1) {
    const angle = (channel * Math.PI) / 2 + Math.PI / 4;
    for (let phase = -1; phase <= 1; phase += 1) {
      const pad = roundedBox({ x: 4.2, y: 7.2, z: 1.2 }, palette.copper, 0.02);
      pad.position.set(Math.cos(angle) * dims.x * 0.43 + Math.cos(angle + Math.PI / 2) * phase * 5.2, Math.sin(angle) * dims.y * 0.43 + Math.sin(angle + Math.PI / 2) * phase * 5.2, dims.z * 0.08);
      pad.rotation.z = angle;
      group.add(pad);
    }
  }
}

function addFlightControllerTwin(group, dims, palette, part) {
  const boardZ = Math.max(2, dims.z * 0.24);
  const board = roundedBox({ x: dims.x, y: dims.y, z: boardZ }, palette.pcb, 0.035);
  board.position.z = -dims.z / 2 + boardZ / 2;
  group.add(board);
  addMountingHoles(group, dims, palette, finite(part?.metadata?.mount_pattern_mm, 30.5));
  const mcu = roundedBox({ x: dims.x * 0.24, y: dims.y * 0.24, z: dims.z * 0.3 }, palette.chip, 0.03);
  mcu.position.set(-dims.x * 0.08, 0, -dims.z * 0.02);
  group.add(mcu);
  const gyro = roundedBox({ x: dims.x * 0.13, y: dims.y * 0.13, z: dims.z * 0.24 }, palette.chip, 0.03);
  gyro.position.set(dims.x * 0.2, -dims.y * 0.05, -dims.z * 0.03);
  group.add(gyro);
  const usb = roundedBox({ x: dims.x * 0.24, y: 7, z: 4.4 }, palette.connector, 0.05);
  usb.position.set(0, dims.y * 0.49, -dims.z * 0.03);
  group.add(usb);
  for (let edge = -1; edge <= 1; edge += 2) {
    for (let index = 0; index < 9; index += 1) {
      const pad = roundedBox({ x: 2.1, y: 4.4, z: 0.9 }, palette.terminal, 0.01);
      pad.position.set(-dims.x * 0.35 + index * dims.x * 0.0875, edge * dims.y * 0.44, dims.z * 0.05);
      group.add(pad);
    }
  }
  const arrow = new THREE.Mesh(new THREE.ConeGeometry(3.2, 8, 3), palette.terminal);
  arrow.rotation.x = Math.PI / 2;
  arrow.position.set(0, dims.y * 0.18, dims.z * 0.17);
  group.add(arrow);
}

function addLipoBattery(group, dims, palette) {
  const body = roundedBox(dims, palette.battery, 0.06);
  group.add(body);
  for (let cell = 1; cell < 6; cell += 1) {
    const seam = regularBox({ x: dims.x * 1.01, y: 0.7, z: dims.z * 1.01 }, palette.batteryLabel);
    seam.position.y = -dims.y / 2 + (cell * dims.y) / 6;
    group.add(seam);
  }
  [-1, 1].forEach((offset) => {
    const strap = roundedBox({ x: dims.x * 1.08, y: dims.y * 0.11, z: dims.z * 1.04 }, palette.negative, 0.025);
    strap.position.y = offset * dims.y * 0.23;
    group.add(strap);
  });
  addCable(group, [
    { x: dims.x * 0.18, y: -dims.y * 0.45, z: dims.z * 0.25 },
    { x: dims.x * 0.32, y: -dims.y * 0.68, z: dims.z * 0.18 },
    { x: dims.x * 0.5, y: -dims.y * 0.82, z: dims.z * 0.12 },
  ], 1.5, palette.wireRed);
  addCable(group, [
    { x: dims.x * 0.08, y: -dims.y * 0.45, z: dims.z * 0.22 },
    { x: dims.x * 0.2, y: -dims.y * 0.68, z: dims.z * 0.12 },
    { x: dims.x * 0.38, y: -dims.y * 0.82, z: dims.z * 0.05 },
  ], 1.5, palette.wireBlack);
  const xt60 = roundedBox({ x: 13, y: 18, z: 8 }, palette.yellow, 0.07);
  xt60.position.set(dims.x * 0.44, -dims.y * 0.86, dims.z * 0.08);
  group.add(xt60);
}

function addBatteryStrap(group, dims, palette) {
  const ordered = [dims.x, dims.y, dims.z].sort((a, b) => a - b);
  const thickness = Math.max(1.8, Math.min(5, ordered[0]));
  const spanY = Math.max(18, ordered[2]);
  const spanZ = Math.max(14, ordered[1]);
  const top = roundedBox({ x: thickness, y: spanY, z: thickness }, palette.silicon, 0.14);
  top.position.z = spanZ / 2 - thickness / 2;
  group.add(top);
  const bottom = roundedBox({ x: thickness, y: spanY, z: thickness }, palette.silicon, 0.14);
  bottom.position.z = -spanZ / 2 + thickness / 2;
  group.add(bottom);
  [-1, 1].forEach((side) => {
    const wall = roundedBox({ x: thickness, y: thickness, z: spanZ }, palette.silicon, 0.14);
    wall.position.y = side * (spanY / 2 - thickness / 2);
    group.add(wall);
  });
}

function addElrsAntenna(group, dims, palette) {
  const mastHeight = Math.max(18, dims.z * 0.75);
  const mast = cylinderZ(1.1, mastHeight, palette.cable, 14);
  mast.position.z = -mastHeight * 0.08;
  group.add(mast);
  const junction = cylinderZ(2.2, 4.5, palette.connector, 18);
  junction.position.z = mastHeight * 0.18;
  group.add(junction);
  const armLength = Math.max(22, Math.max(dims.x, dims.y) * 0.85);
  [-1, 1].forEach((side) => {
    const active = roundedBox({ x: armLength, y: 1.8, z: 1.8 }, palette.negative, 0.35);
    active.position.set(side * armLength * 0.52, 0, mastHeight * 0.24 + Math.abs(side) * 0.6);
    active.rotation.z = side * 0.42;
    group.add(active);
  });
}

function addAntennaMount(group, dims, palette) {
  const base = roundedBox({ x: dims.x, y: dims.y, z: Math.max(4, dims.z * 0.28) }, palette.silicon, 0.14);
  base.position.z = -dims.z / 2 + Math.max(4, dims.z * 0.28) / 2;
  group.add(base);
  const upright = roundedBox({ x: Math.max(5, dims.x * 0.25), y: dims.y * 0.72, z: dims.z * 0.78 }, palette.silicon, 0.16);
  upright.position.set(-dims.x * 0.28, 0, dims.z * 0.08);
  group.add(upright);
  const bore = cylinder(Math.max(2.5, Math.min(dims.y, dims.z) * 0.13), Math.max(6, dims.x * 0.34), palette.negative, 24);
  bore.rotation.z = Math.PI / 2;
  bore.position.set(-dims.x * 0.31, 0, dims.z * 0.16);
  group.add(bore);
}

function addFpvCameraTwin(group, dims, palette, part) {
  const normal = String(part?.metadata?.sensing_normal || part?.metadata?.field_of_regard || "+Y").toUpperCase();
  const alongX = normal.includes("+X") || normal.includes("-X");
  const negative = normal.includes("-X") || normal.includes("-Y");
  const bodyDepth = Math.max(12, dims.y * 0.68);
  const bodyWidth = Math.max(18, dims.x * 0.9);
  const bodyHeight = Math.max(16, dims.z * 0.92);
  const body = alongX
    ? roundedBox({ x: bodyDepth, y: bodyWidth, z: bodyHeight }, palette.sensor, 0.08)
    : roundedBox({ x: bodyWidth, y: bodyDepth, z: bodyHeight }, palette.sensor, 0.08);
  group.add(body);
  const bracketOffset = alongX ? bodyWidth * 0.48 : bodyWidth * 0.48;
  [-1, 1].forEach((side) => {
    const sidePlate = roundedBox(alongX ? { x: 2.6, y: 14, z: bodyHeight + 4 } : { x: 14, y: 2.6, z: bodyHeight + 4 }, palette.aluminum, 0.05);
    if (alongX) sidePlate.position.y = side * bracketOffset;
    else sidePlate.position.x = side * bracketOffset;
    group.add(sidePlate);
  });
  const lensBase = cylinder(Math.min(bodyWidth, bodyHeight) * 0.2, 10, palette.motor, 28);
  const lens = cylinder(Math.min(bodyWidth, bodyHeight) * 0.14, 10, palette.lens, 28);
  const bezel = cylinder(Math.min(bodyWidth, bodyHeight) * 0.26, 2.8, palette.connector, 28);
  if (alongX) {
    lensBase.rotation.z = negative ? Math.PI / 2 : -Math.PI / 2;
    lens.rotation.z = lensBase.rotation.z;
    bezel.rotation.z = lensBase.rotation.z;
    lensBase.position.x = (negative ? -1 : 1) * bodyDepth * 0.46;
    bezel.position.x = (negative ? -1 : 1) * bodyDepth * 0.54;
    lens.position.x = (negative ? -1 : 1) * bodyDepth * 0.6;
  } else {
    lensBase.position.y = (negative ? -1 : 1) * bodyDepth * 0.46;
    bezel.position.y = (negative ? -1 : 1) * bodyDepth * 0.54;
    lens.position.y = (negative ? -1 : 1) * bodyDepth * 0.6;
  }
  group.add(lensBase);
  group.add(bezel);
  group.add(lens);
}

function addAnalogVtx(group, dims, palette) {
  const board = roundedBox({ x: dims.x, y: dims.y, z: Math.max(2.2, dims.z * 0.24) }, palette.pcbDark, 0.04);
  board.position.z = -dims.z * 0.34;
  group.add(board);
  const sink = roundedBox({ x: dims.x * 0.78, y: dims.y * 0.72, z: dims.z * 0.34 }, palette.aluminum, 0.03);
  sink.position.z = dims.z * 0.03;
  group.add(sink);
  for (let index = -3; index <= 3; index += 1) {
    const fin = regularBox({ x: 1.2, y: dims.y * 0.64, z: dims.z * 0.28 }, palette.aluminum);
    fin.position.set(index * dims.x * 0.09, 0, dims.z * 0.31);
    group.add(fin);
  }
  const mmcx = cylinder(Math.max(2.2, dims.z * 0.18), 7, palette.connector, 24);
  mmcx.position.set(0, -dims.y * 0.55, 0);
  group.add(mmcx);
}

function addElrsReceiver(group, dims, palette) {
  addBoard(group, dims, palette, "receiver");
  [-1, 1].forEach((side) => addCable(group, [
    { x: side * dims.x * 0.22, y: -dims.y * 0.45, z: 0 },
    { x: side * dims.x * 0.5, y: -dims.y * 0.95, z: 2 },
    { x: side * dims.x * 0.85, y: -dims.y * 1.45, z: 4 },
  ], 0.55, palette.cable));
}

function addRecoveryBeeper(group, dims, palette) {
  const board = roundedBox({ x: dims.x, y: dims.y, z: Math.max(2, dims.z * 0.25) }, palette.pcb, 0.05);
  board.position.z = -dims.z * 0.35;
  group.add(board);
  const buzzer = cylinderZ(Math.min(dims.x, dims.y) * 0.34, dims.z * 0.56, palette.negative, 32);
  buzzer.position.z = dims.z * 0.05;
  group.add(buzzer);
  const opening = cylinderZ(Math.min(dims.x, dims.y) * 0.08, dims.z * 0.62, palette.lens, 20);
  opening.position.z = dims.z * 0.08;
  group.add(opening);
}

function addElectrolyticCapacitor(group, dims, palette) {
  const diameter = Math.min(dims.x, dims.y);
  const can = cylinderZ(diameter / 2, dims.z, palette.motorBand, 36);
  group.add(can);
  const sleeve = cylinderZ(diameter * 0.47, dims.z * 0.92, palette.negative, 36);
  sleeve.position.z = -dims.z * 0.01;
  group.add(sleeve);
  const stripe = regularBox({ x: diameter * 0.12, y: diameter * 1.01, z: dims.z * 0.82 }, palette.batteryLabel);
  stripe.position.set(diameter * 0.36, 0, 0);
  group.add(stripe);
  [-1, 1].forEach((side) => {
    const lead = cylinderZ(0.7, dims.z * 0.55, side > 0 ? palette.wireRed : palette.wireBlack, 12);
    lead.position.set(side * diameter * 0.16, 0, -dims.z * 0.72);
    group.add(lead);
  });
}

function addRfPigtail(group, dims, palette) {
  addCable(group, [
    { x: 0, y: dims.y * 0.45, z: 0 },
    { x: dims.x * 0.25, y: dims.y * 0.15, z: dims.z * 0.16 },
    { x: -dims.x * 0.2, y: -dims.y * 0.18, z: dims.z * 0.08 },
    { x: 0, y: -dims.y * 0.45, z: 0 },
  ], Math.max(0.8, Math.min(dims.x, dims.z) * 0.1), palette.cable);
  [1, -1].forEach((side) => {
    const connector = cylinder(Math.max(2.2, dims.x * 0.22), Math.max(6, dims.y * 0.12), palette.connector, 24);
    connector.position.y = side * dims.y * 0.49;
    group.add(connector);
  });
}

function addLollipopAntenna(group, dims, palette) {
  const stemHeight = dims.z * 0.7;
  const stem = cylinderZ(Math.max(1.5, dims.x * 0.08), stemHeight, palette.cable, 20);
  stem.position.z = -dims.z * 0.12;
  group.add(stem);
  const head = new THREE.Mesh(new THREE.SphereGeometry(Math.min(dims.x, dims.y) * 0.46, 32, 20), palette.negative);
  head.position.z = dims.z * 0.36;
  head.castShadow = true;
  group.add(head);
  const connector = cylinderZ(Math.max(2.4, dims.x * 0.16), dims.z * 0.12, palette.connector, 24);
  connector.position.z = -dims.z * 0.48;
  group.add(connector);
}

function addRadioTransmitterTwin(group, dims, palette) {
  const body = roundedBox(dims, palette.generic, 0.12);
  group.add(body);
  [-1, 1].forEach((side) => {
    const gimbal = cylinder(Math.min(dims.x, dims.z) * 0.12, dims.y * 0.08, palette.negative, 32);
    gimbal.position.set(side * dims.x * 0.23, -dims.y * 0.51, dims.z * 0.06);
    group.add(gimbal);
    const stick = cylinderZ(2.1, dims.z * 0.35, palette.aluminum, 16);
    stick.position.set(side * dims.x * 0.23, -dims.y * 0.56, dims.z * 0.18);
    group.add(stick);
  });
  const display = roundedBox({ x: dims.x * 0.34, y: 2.5, z: dims.z * 0.22 }, palette.screen, 0.05);
  display.position.set(0, -dims.y * 0.51, -dims.z * 0.18);
  group.add(display);
  const antenna = cylinderZ(3, dims.z * 0.75, palette.cable, 18);
  antenna.position.set(0, 0, dims.z * 0.72);
  group.add(antenna);
}

function addGroundMonitorTwin(group, dims, palette) {
  const body = roundedBox(dims, palette.generic, 0.08);
  group.add(body);
  const screen = roundedBox({ x: dims.x * 0.82, y: 2.4, z: dims.z * 0.7 }, palette.screen, 0.03);
  screen.position.y = -dims.y * 0.51;
  group.add(screen);
  [-1, 1].forEach((side) => {
    const antenna = cylinderZ(3, dims.z * 0.65, palette.cable, 18);
    antenna.position.set(side * dims.x * 0.34, 0, dims.z * 0.75);
    antenna.rotation.y = side * 0.16;
    group.add(antenna);
    const lollipop = new THREE.Mesh(new THREE.SphereGeometry(8, 24, 16), palette.negative);
    lollipop.position.set(side * dims.x * 0.34 + side * dims.z * 0.07, 0, dims.z * 1.05);
    group.add(lollipop);
  });
  const stand = roundedBox({ x: dims.x * 0.3, y: dims.y * 0.55, z: 8 }, palette.aluminum, 0.06);
  stand.position.set(0, dims.y * 0.45, -dims.z * 0.48);
  stand.rotation.x = -0.35;
  group.add(stand);
}

function createPartObject(part, palette) {
  const dims = dimensionsOf(part);
  const text = categoryText(part);
  const visualModel = resolvePrototypeVisualModel(part);
  const group = new THREE.Group();
  group.name = part.id;
  group.userData.partId = part.id;
  group.userData.part = part;

  if (visualModel === "raspberry_pi_camera_module_3") addCsiCameraModuleTwin(group, dims, palette, true);
  else if (visualModel === "camera_module") addCsiCameraModuleTwin(group, dims, palette, false);
  else if (visualModel === "raspberry_pi_4_model_b") addSingleBoardComputerTwin(group, dims, palette, true);
  else if (visualModel === "single_board_computer") addSingleBoardComputerTwin(group, dims, palette, false);
  else if (visualModel === "nucleo_f405rg") addDevelopmentBoardTwin(group, dims, palette, true);
  else if (visualModel === "development_board" || visualModel === "computer_module") addDevelopmentBoardTwin(group, dims, palette, false);
  else if (visualModel === "bno085_breakout") addImuBreakoutTwin(group, dims, palette, true);
  else if (visualModel === "imu_breakout") addImuBreakoutTwin(group, dims, palette, false);
  else if (visualModel === "vl53l1x_carrier") addTofModuleTwin(group, dims, palette, true);
  else if (visualModel === "tof_module") addTofModuleTwin(group, dims, palette, false);
  else if (visualModel === "cytron_mdds30") addDualMotorDriverTwin(group, dims, palette, true);
  else if (visualModel === "dual_motor_driver") addDualMotorDriverTwin(group, dims, palette, false);
  else if (visualModel === "albright_sw80") addDcContactorTwin(group, dims, palette, true);
  else if (visualModel === "dc_contactor") addDcContactorTwin(group, dims, palette, false);
  else if (visualModel === "littelfuse_mega_fuse") addBoltDownFuseTwin(group, dims, palette, true);
  else if (visualModel === "bolt_down_fuse") addBoltDownFuseTwin(group, dims, palette, false);
  else if (visualModel === "blue_sea_busbar") addBusbarTwin(group, dims, palette, true);
  else if (visualModel === "busbar") addBusbarTwin(group, dims, palette, false);
  else if (visualModel === "pololu_d24v90f5") addDcDcRegulatorTwin(group, dims, palette, true);
  else if (visualModel === "dc_dc_regulator") addDcDcRegulatorTwin(group, dims, palette, false);
  else if (visualModel === "sparkfun_bob_12009") addLevelTranslatorTwin(group, dims, palette, true);
  else if (visualModel === "logic_level_translator") addLevelTranslatorTwin(group, dims, palette, false);
  else if (visualModel === "payload_box") addPayloadBoxTwin(group, dims, palette);
  else if (visualModel === "enclosure_body") addEnclosureTwin(group, dims, palette);
  else if (visualModel === "structural_frame") addStructuralFrameTwin(group, dims, palette);
  else if (visualModel === "relay_module") addRelayModuleTwin(group, dims, palette);
  else if (visualModel === "connector_module") addConnectorModuleTwin(group, dims, palette);
  else if (visualModel === "litime_lifepo4_battery") addLiFePO4BatteryTwin(group, dims, palette);
  else if (visualModel === "sensor_module") addSensor(group, dims, palette);
  else if (visualModel === "drone_frame") addDroneFrame(group, dims, palette, part);
  else if (visualModel === "tri_blade_propeller") addTriBladePropeller(group, dims, palette, part);
  else if (visualModel === "brushless_motor") addBrushlessMotor(group, dims, palette);
  else if (visualModel === "four_in_one_esc") addFourInOneEsc(group, dims, palette, part);
  else if (visualModel === "flight_controller") addFlightControllerTwin(group, dims, palette, part);
  else if (visualModel === "lipo_battery") addLipoBattery(group, dims, palette);
  else if (visualModel === "battery_strap") addBatteryStrap(group, dims, palette);
  else if (visualModel === "fpv_camera") addFpvCameraTwin(group, dims, palette, part);
  else if (visualModel === "analog_vtx") addAnalogVtx(group, dims, palette);
  else if (visualModel === "elrs_receiver") addElrsReceiver(group, dims, palette);
  else if (visualModel === "elrs_antenna") addElrsAntenna(group, dims, palette);
  else if (visualModel === "antenna_mount") addAntennaMount(group, dims, palette);
  else if (visualModel === "recovery_beeper") addRecoveryBeeper(group, dims, palette);
  else if (visualModel === "electrolytic_capacitor") addElectrolyticCapacitor(group, dims, palette);
  else if (visualModel === "rf_pigtail") addRfPigtail(group, dims, palette);
  else if (visualModel === "lollipop_antenna") addLollipopAntenna(group, dims, palette);
  else if (visualModel === "radio_transmitter") addRadioTransmitterTwin(group, dims, palette);
  else if (visualModel === "ground_monitor") addGroundMonitorTwin(group, dims, palette);
  else if (visualModel === "service_deck") addServiceDeck(group, dims, palette);
  else if (visualModel === "motor_bracket") addMotorBracket(group, dims, palette);
  else if (visualModel === "sensor_rail") addSensorRail(group, dims, palette);
  else if (visualModel === "emergency_stop") addEmergencyStop(group, dims, palette);
  else if (visualModel === "structural_mount") addStructuralMount(group, dims, palette);
  else if (visualModel === "chassis") addChassis(group, dims, palette);
  else if (visualModel === "cargo_tray") addCargoTray(group, dims, palette);
  else if (visualModel === "battery") addBattery(group, dims, palette);
  else if (visualModel === "wheel_hub") addWheelHub(group, dims, palette);
  else if (visualModel === "wheel") addWheel(group, dims, palette);
  else if (visualModel === "geared_motor") addMotor(group, dims, palette);
  else if (visualModel === "sensor") addSensor(group, dims, palette);
  else if (visualModel === "board") addBoard(group, dims, palette, text);
  else if (visualModel === "power_module") addPowerModule(group, dims, palette, text);
  else group.add(roundedBox(dims, palette.generic, 0.08));

  const position = part.transform?.position || {};
  const rotation = part.transform?.rotation || {};
  const scale = part.transform?.scale || {};
  group.position.set(finite(position.x), finite(position.y), finite(position.z));
  group.rotation.set(radians(rotation.x), radians(rotation.y), radians(rotation.z), "XYZ");
  group.scale.set(finite(scale.x, 1), finite(scale.y, 1), finite(scale.z, 1));
  group.traverse((child) => {
    if (child.isMesh) {
      child.userData.partId = part.id;
      child.userData.part = part;
    }
  });
  return group;
}

function createLabelSprite(text) {
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  context.font = "600 28px Inter, system-ui, sans-serif";
  const width = Math.ceil(context.measureText(text).width + 36);
  canvas.width = Math.min(1024, Math.max(180, width));
  canvas.height = 58;
  context.fillStyle = "rgba(8,12,18,.9)";
  context.beginPath();
  context.roundRect(1, 1, canvas.width - 2, canvas.height - 2, 13);
  context.fill();
  context.strokeStyle = "rgba(183,199,220,.32)";
  context.lineWidth = 2;
  context.stroke();
  context.fillStyle = "rgba(240,245,252,.96)";
  context.font = "600 25px Inter, system-ui, sans-serif";
  context.textAlign = "center";
  context.textBaseline = "middle";
  context.fillText(text.length > 34 ? `${text.slice(0, 33)}…` : text, canvas.width / 2, canvas.height / 2 + 1);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const material = new THREE.SpriteMaterial({ map: texture, transparent: true, depthTest: false });
  const sprite = new THREE.Sprite(material);
  sprite.scale.set(canvas.width * 0.38, canvas.height * 0.38, 1);
  sprite.userData.labelTexture = texture;
  return sprite;
}

function cameraPosition(cameraState) {
  const target = cameraState?.target || { x: 0, y: 0, z: 0 };
  const distance = clamp(finite(cameraState?.distance, 800), 40, 10000);
  const yaw = finite(cameraState?.yaw, -0.8);
  const pitch = clamp(finite(cameraState?.pitch, 0.55), -1.45, 1.45);
  const horizontal = Math.cos(pitch) * distance;
  return new THREE.Vector3(
    finite(target.x) + Math.cos(yaw) * horizontal,
    finite(target.y) + Math.sin(yaw) * horizontal,
    finite(target.z) + Math.sin(pitch) * distance,
  );
}

function cameraStateFrom(camera, target) {
  const offset = camera.position.clone().sub(target);
  const distance = Math.max(1, offset.length());
  return {
    yaw: Math.atan2(offset.y, offset.x),
    pitch: Math.asin(clamp(offset.z / distance, -1, 1)),
    distance,
    target: { x: target.x, y: target.y, z: target.z },
    projection: "perspective",
  };
}

function disposeObject(root) {
  root.traverse((object) => {
    if (object.geometry) object.geometry.dispose?.();
    const materials = Array.isArray(object.material) ? object.material : object.material ? [object.material] : [];
    materials.forEach((material) => {
      material.map?.dispose?.();
      material.dispose?.();
    });
    object.userData?.labelTexture?.dispose?.();
  });
}

export default function PrototypeWebGLScene({
  prototype,
  viewState,
  bounds,
  onCameraChange,
  onSelect,
  onFocus,
}) {
  const mountRef = useRef(null);
  const runtimeRef = useRef(null);
  const interactingRef = useRef(false);
  const pointerRef = useRef(null);

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return undefined;

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x060a10);
    scene.fog = new THREE.FogExp2(0x060a10, 0.00028);

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" });
    renderer.setPixelRatio(Math.min(1.5, window.devicePixelRatio || 1));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.05;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    renderer.domElement.className = "prototype-canvas prototype-webgl-canvas";
    renderer.domElement.style.touchAction = "none";
    mount.appendChild(renderer.domElement);

    const camera = new THREE.PerspectiveCamera(38, 1, 1, 30000);
    camera.up.set(0, 0, 1);
    const initialTarget = new THREE.Vector3(
      finite(viewState?.camera?.target?.x),
      finite(viewState?.camera?.target?.y),
      finite(viewState?.camera?.target?.z),
    );
    camera.position.copy(cameraPosition(viewState?.camera));

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.copy(initialTarget);
    controls.enableDamping = true;
    controls.dampingFactor = 0.09;
    controls.rotateSpeed = 0.62;
    controls.panSpeed = 0.72;
    controls.zoomSpeed = 0.85;
    controls.screenSpacePanning = true;
    controls.minDistance = 35;
    controls.maxDistance = 12000;
    controls.mouseButtons.LEFT = viewState?.interactionMode === "pan" ? THREE.MOUSE.PAN : THREE.MOUSE.ROTATE;
    controls.touches.ONE = viewState?.interactionMode === "pan" ? THREE.TOUCH.PAN : THREE.TOUCH.ROTATE;
    controls.touches.TWO = THREE.TOUCH.DOLLY_PAN;

    const ambient = new THREE.HemisphereLight(0xcbd8e8, 0x151b24, 1.72);
    scene.add(ambient);
    const key = new THREE.DirectionalLight(0xffffff, 3.2);
    key.position.set(850, -680, 1200);
    key.castShadow = true;
    key.shadow.mapSize.set(1536, 1536);
    key.shadow.camera.near = 10;
    key.shadow.camera.far = 4000;
    key.shadow.camera.left = -1200;
    key.shadow.camera.right = 1200;
    key.shadow.camera.top = 1200;
    key.shadow.camera.bottom = -1200;
    scene.add(key);
    const rim = new THREE.DirectionalLight(0x7ca7dd, 1.4);
    rim.position.set(-650, 520, 700);
    scene.add(rim);

    const extent = Math.max(700, finite(bounds?.dimensions?.x), finite(bounds?.dimensions?.y)) * 1.8;
    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(extent * 2.4, extent * 2.4),
      new THREE.MeshStandardMaterial({ color: 0x090e15, roughness: 0.88, metalness: 0.04 }),
    );
    floor.position.z = -2;
    floor.receiveShadow = true;
    scene.add(floor);

    const grid = new THREE.GridHelper(extent * 2.2, Math.min(80, Math.max(20, Math.round(extent / 40))), 0x50647c, 0x253243);
    grid.rotation.x = Math.PI / 2;
    grid.position.z = 0;
    grid.material.transparent = true;
    grid.material.opacity = viewState?.showGrid === false ? 0 : 0.34;
    scene.add(grid);

    const palette = createPalette();
    const assembly = new THREE.Group();
    assembly.name = "maverick_virtual_prototype";
    scene.add(assembly);
    const objectByPartId = new Map();
    const selectableObjects = [];

    (prototype?.parts || []).filter((part) => part?.visible !== false).forEach((part) => {
      const object = createPartObject(part, palette);
      assembly.add(object);
      objectByPartId.set(part.id, object);
      object.traverse((child) => { if (child.isMesh) selectableObjects.push(child); });
      if (viewState?.showLabels && (prototype?.parts?.length || 0) <= 45) {
        const label = createLabelSprite(part.name || part.id);
        label.position.z = dimensionsOf(part).z / 2 + 28;
        label.userData.partId = part.id;
        object.add(label);
      }
    });

    if (viewState?.showRegions) {
      (prototype?.functional_regions || []).filter((region) => region?.visible !== false).forEach((region) => {
        const mesh = roundedBox(dimensionsOf(region), palette.region, 0.05);
        const position = region.transform?.position || {};
        mesh.position.set(finite(position.x), finite(position.y), finite(position.z));
        mesh.userData.partId = region.id;
        mesh.userData.region = region;
        assembly.add(mesh);
        selectableObjects.push(mesh);
      });
    }

    if (viewState?.showAssemblyLinks) {
      const positions = new Map((prototype?.parts || []).map((part) => [part.id, part.transform?.position || {}]));
      const linePoints = [];
      (prototype?.parts || []).forEach((part) => {
        const parent = positions.get(part.parent_id);
        const child = positions.get(part.id);
        if (!parent || !child || part.parent_id === "root_assembly") return;
        linePoints.push(
          new THREE.Vector3(finite(parent.x), finite(parent.y), finite(parent.z)),
          new THREE.Vector3(finite(child.x), finite(child.y), finite(child.z)),
        );
      });
      if (linePoints.length) {
        const lineGeometry = new THREE.BufferGeometry().setFromPoints(linePoints);
        const lines = new THREE.LineSegments(lineGeometry, new THREE.LineBasicMaterial({ color: 0x8da4bf, transparent: true, opacity: 0.36 }));
        assembly.add(lines);
      }
    }

    const cog = prototype?.estimates?.estimated_center_of_gravity_mm;
    if (cog) {
      const marker = new THREE.Mesh(new THREE.SphereGeometry(10, 24, 16), new THREE.MeshStandardMaterial({ color: 0xf2b84b, emissive: 0x6b3f00, emissiveIntensity: 0.6 }));
      marker.position.set(finite(cog.x), finite(cog.y), finite(cog.z));
      scene.add(marker);
    }

    let selectionHelper = null;
    const updateSelection = (partId) => {
      if (selectionHelper) {
        scene.remove(selectionHelper);
        selectionHelper.geometry?.dispose?.();
        selectionHelper.material?.dispose?.();
        selectionHelper = null;
      }
      const object = objectByPartId.get(partId);
      if (object) {
        selectionHelper = new THREE.BoxHelper(object, 0xdbeafe);
        selectionHelper.material.transparent = true;
        selectionHelper.material.opacity = 0.9;
        scene.add(selectionHelper);
      }
    };
    updateSelection(viewState?.selectedPartId);

    const render = () => renderer.render(scene, camera);
    let dampingFrame = 0;
    const renderDamped = () => {
      const changed = controls.update();
      render();
      if (interactingRef.current || changed) dampingFrame = requestAnimationFrame(renderDamped);
    };
    const requestRender = () => {
      cancelAnimationFrame(dampingFrame);
      dampingFrame = requestAnimationFrame(renderDamped);
    };

    controls.addEventListener("start", () => {
      interactingRef.current = true;
      requestRender();
    });
    controls.addEventListener("change", render);
    controls.addEventListener("end", () => {
      interactingRef.current = false;
      render();
      onCameraChange?.(cameraStateFrom(camera, controls.target));
    });

    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    const hitAt = (event) => {
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, camera);
      const hit = raycaster.intersectObjects(selectableObjects, false)[0];
      return hit?.object?.userData?.partId || "";
    };
    const pointerDown = (event) => { pointerRef.current = { x: event.clientX, y: event.clientY }; };
    const pointerUp = (event) => {
      const start = pointerRef.current;
      pointerRef.current = null;
      if (!start || Math.hypot(event.clientX - start.x, event.clientY - start.y) > 5) return;
      const partId = hitAt(event);
      updateSelection(partId);
      render();
      onSelect?.(partId);
    };
    const doubleClick = (event) => {
      const partId = hitAt(event);
      if (!partId) return;
      const object = objectByPartId.get(partId);
      if (!object) return;
      const box = new THREE.Box3().setFromObject(object);
      const sphere = box.getBoundingSphere(new THREE.Sphere());
      const direction = camera.position.clone().sub(controls.target).normalize();
      controls.target.copy(sphere.center);
      camera.position.copy(sphere.center.clone().add(direction.multiplyScalar(Math.max(120, sphere.radius * 4.2))));
      controls.update();
      render();
      onFocus?.(partId, cameraStateFrom(camera, controls.target));
    };
    renderer.domElement.addEventListener("pointerdown", pointerDown);
    renderer.domElement.addEventListener("pointerup", pointerUp);
    renderer.domElement.addEventListener("dblclick", doubleClick);
    renderer.domElement.addEventListener("contextmenu", (event) => event.preventDefault());

    const resize = () => {
      const rect = mount.getBoundingClientRect();
      const width = Math.max(1, Math.floor(rect.width));
      const height = Math.max(1, Math.floor(rect.height));
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      render();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(mount);
    resize();
    controls.update();
    render();

    runtimeRef.current = { scene, renderer, camera, controls, objectByPartId, updateSelection, render };
    return () => {
      runtimeRef.current = null;
      cancelAnimationFrame(dampingFrame);
      observer.disconnect();
      controls.dispose();
      renderer.domElement.removeEventListener("pointerdown", pointerDown);
      renderer.domElement.removeEventListener("pointerup", pointerUp);
      renderer.domElement.removeEventListener("dblclick", doubleClick);
      disposeObject(scene);
      renderer.dispose();
      renderer.forceContextLoss?.();
      renderer.domElement.remove();
    };
  }, [prototype, viewState?.hiddenPartIds, viewState?.showGrid, viewState?.showRegions, viewState?.showLabels, viewState?.showAssemblyLinks, bounds, onCameraChange, onSelect, onFocus]);

  useEffect(() => {
    const runtime = runtimeRef.current;
    if (!runtime || interactingRef.current) return;
    runtime.camera.position.copy(cameraPosition(viewState?.camera));
    runtime.controls.target.set(
      finite(viewState?.camera?.target?.x),
      finite(viewState?.camera?.target?.y),
      finite(viewState?.camera?.target?.z),
    );
    runtime.controls.mouseButtons.LEFT = viewState?.interactionMode === "pan" ? THREE.MOUSE.PAN : THREE.MOUSE.ROTATE;
    runtime.controls.touches.ONE = viewState?.interactionMode === "pan" ? THREE.TOUCH.PAN : THREE.TOUCH.ROTATE;
    runtime.controls.update();
    runtime.render();
  }, [viewState?.camera, viewState?.interactionMode]);

  useEffect(() => {
    const runtime = runtimeRef.current;
    if (!runtime) return;
    runtime.updateSelection(viewState?.selectedPartId || "");
    runtime.render();
  }, [viewState?.selectedPartId]);

  return <div ref={mountRef} className="prototype-webgl-host" aria-label="Interactive parametric 3D assembly" />;
}
