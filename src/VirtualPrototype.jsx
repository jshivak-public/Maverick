import { Component, lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box,
  ChevronDown,
  ChevronRight,
  Crosshair,
  Eye,
  EyeOff,
  Focus,
  Grid3X3,
  LocateFixed,
  Maximize2,
  Minus,
  Move3d,
  Monitor,
  Orbit,
  Plus,
  Radio,
  Rocket,
  RotateCcw,
  ScanLine,
  Tag,
} from "lucide-react";
const PrototypeWebGLScene = lazy(() => import("./PrototypeWebGLScene.jsx"));

class PrototypeSceneBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { failed: false };
  }

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error) {
    console.error("Maverick Virtual Prototype WebGL renderer failed; using the safe canvas renderer.", error);
    this.props.onError?.(error);
  }

  render() {
    if (this.state.failed) return <div className="prototype-webgl-loading">Recovering the prototype renderer…</div>;
    return this.props.children;
  }
}

function browserSupportsWebGL() {
  if (typeof document === "undefined") return false;
  try {
    const canvas = document.createElement("canvas");
    const context = canvas.getContext("webgl2", { failIfMajorPerformanceCaveat: true })
      || canvas.getContext("webgl", { failIfMajorPerformanceCaveat: true });
    context?.getExtension?.("WEBGL_lose_context")?.loseContext?.();
    return Boolean(context);
  } catch {
    return false;
  }
}
import {
  defaultPrototypeViewState,
  fittedPrototypeCamera,
  mergePrototypeWithOverrides,
  normalizeVirtualPrototype,
  prototypeBounds,
  prototypeSceneProfile,
  preparePrototypePartsForRendering,
  resolvePrototypeHierarchy,
} from "./virtualPrototype.js";

const CATEGORY_COLORS = {
  structure: [104, 114, 128],
  carbon: [38, 44, 53],
  enclosure: [98, 109, 123],
  electronics: [105, 119, 132],
  power: [123, 119, 108],
  battery: [123, 119, 108],
  motor: [116, 112, 108],
  actuator: [116, 112, 108],
  wheel: [84, 92, 104],
  board: [101, 116, 128],
  sensor: [112, 123, 132],
  communication: [101, 116, 128],
  rf_interconnect: [111, 118, 126],
  connector: [120, 118, 113],
  mechanical_load: [94, 103, 116],
  ground_equipment: [108, 117, 130],
  placeholder: [94, 102, 114],
};

const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const deg = (value) => (Number(value || 0) * Math.PI) / 180;

function shade(color, amount = 1, alpha = 1) {
  const source = color || CATEGORY_COLORS.placeholder;
  return `rgba(${source.map((channel) => Math.round(clamp(channel * amount, 0, 255))).join(",")},${alpha})`;
}

function rotatePoint(point, rotation) {
  let { x, y, z } = point;
  const rx = deg(rotation?.x);
  const ry = deg(rotation?.y);
  const rz = deg(rotation?.z);
  if (rx) {
    const c = Math.cos(rx); const s = Math.sin(rx);
    [y, z] = [y * c - z * s, y * s + z * c];
  }
  if (ry) {
    const c = Math.cos(ry); const s = Math.sin(ry);
    [x, z] = [x * c + z * s, -x * s + z * c];
  }
  if (rz) {
    const c = Math.cos(rz); const s = Math.sin(rz);
    [x, y] = [x * c - y * s, x * s + y * c];
  }
  return { x, y, z };
}

function localToWorld(part, point) {
  const scale = part.transform?.scale || { x: 1, y: 1, z: 1 };
  const scaled = {
    x: point.x * Number(scale.x || 1),
    y: point.y * Number(scale.y || 1),
    z: point.z * Number(scale.z || 1),
  };
  const rotated = rotatePoint(scaled, part.transform?.rotation);
  const position = part.transform?.position || { x: 0, y: 0, z: 0 };
  return { x: rotated.x + position.x, y: rotated.y + position.y, z: rotated.z + position.z };
}

function partCorners(part) {
  const d = part.dimensions;
  const hx = d.x / 2;
  const hy = d.y / 2;
  const hz = d.z / 2;
  return [
    [-hx, -hy, -hz], [hx, -hy, -hz], [hx, hy, -hz], [-hx, hy, -hz],
    [-hx, -hy, hz], [hx, -hy, hz], [hx, hy, hz], [-hx, hy, hz],
  ].map(([x, y, z]) => localToWorld(part, { x, y, z }));
}

function createProjector(camera, width, height) {
  const yaw = camera.yaw;
  const pitch = camera.pitch;
  const cy = Math.cos(yaw); const sy = Math.sin(yaw);
  const cp = Math.cos(pitch); const sp = Math.sin(pitch);
  const target = camera.target || { x: 0, y: 0, z: 0 };
  const focal = Math.max(440, Math.min(width, height) * 1.06);
  const orthographicScale = focal / Math.max(150, camera.distance * 0.72);
  return (point) => {
    const dx = point.x - target.x;
    const dy = point.y - target.y;
    const dz = point.z - target.z;
    const x1 = dx * cy - dy * sy;
    const y1 = dx * sy + dy * cy;
    const y2 = y1 * cp - dz * sp;
    const z2 = y1 * sp + dz * cp;
    const depth = Math.max(40, camera.distance + y2);
    const scale = camera.projection === "orthographic" ? orthographicScale : focal / depth;
    return {
      x: width / 2 + x1 * scale,
      y: height / 2 - z2 * scale,
      depth,
      scale,
    };
  };
}

const BOX_FACES = [
  [0, 1, 2, 3], [4, 7, 6, 5], [0, 4, 5, 1], [1, 5, 6, 2], [2, 6, 7, 3], [3, 7, 4, 0],
];
const BOX_EDGES = [
  [0, 1], [1, 2], [2, 3], [3, 0],
  [4, 5], [5, 6], [6, 7], [7, 4],
  [0, 4], [1, 5], [2, 6], [3, 7],
];

function polygonPath(ctx, points, close = true) {
  if (!points.length) return;
  ctx.beginPath();
  ctx.moveTo(points[0].x, points[0].y);
  points.slice(1).forEach((point) => ctx.lineTo(point.x, point.y));
  if (close) ctx.closePath();
}

function screenBounds(points, anchor = null) {
  const xs = points.map((point) => point.x);
  const ys = points.map((point) => point.y);
  return {
    left: Math.min(...xs),
    right: Math.max(...xs),
    top: Math.min(...ys),
    bottom: Math.max(...ys),
    anchor: anchor || { x: (Math.min(...xs) + Math.max(...xs)) / 2, y: Math.min(...ys) },
  };
}

function drawPolyline(ctx, points, { stroke, width = 1, dash = [], glow = 0 } = {}) {
  if (!points.length) return;
  ctx.save();
  polygonPath(ctx, points, false);
  ctx.strokeStyle = stroke;
  ctx.lineWidth = width;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.setLineDash(dash);
  if (glow) {
    ctx.shadowColor = stroke;
    ctx.shadowBlur = glow;
  }
  ctx.stroke();
  ctx.restore();
}

function drawSceneBackground(ctx, width, height) {
  const base = ctx.createLinearGradient(0, 0, 0, height);
  base.addColorStop(0, "#060a10");
  base.addColorStop(0.38, "#080c13");
  base.addColorStop(0.72, "#06090f");
  base.addColorStop(1, "#03060a");
  ctx.fillStyle = base;
  ctx.fillRect(0, 0, width, height);

  const upperBloom = ctx.createRadialGradient(width * 0.52, height * 0.14, 0, width * 0.52, height * 0.14, width * 0.56);
  upperBloom.addColorStop(0, "rgba(78,98,124,.12)");
  upperBloom.addColorStop(0.5, "rgba(30,44,62,.04)");
  upperBloom.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = upperBloom;
  ctx.fillRect(0, 0, width, height);

  const ambient = ctx.createRadialGradient(width * 0.54, height * 0.58, 0, width * 0.54, height * 0.58, Math.max(width, height) * 0.78);
  ambient.addColorStop(0, "rgba(84,105,133,.18)");
  ambient.addColorStop(0.42, "rgba(36,49,70,.075)");
  ambient.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = ambient;
  ctx.fillRect(0, 0, width, height);

  ctx.save();
  for (let i = 0; i < 110; i += 1) {
    const x = ((i * 137.508) % 100) / 100 * width;
    const y = ((i * 73.173 + 17) % 100) / 100 * height;
    const alpha = 0.015 + ((i * 19) % 11) / 1000;
    ctx.fillStyle = `rgba(220,230,244,${alpha})`;
    ctx.fillRect(x, y, 1, 1);
  }
  ctx.restore();

  const horizon = ctx.createLinearGradient(0, height * 0.2, 0, height * 0.82);
  horizon.addColorStop(0, "rgba(103,128,159,.08)");
  horizon.addColorStop(0.32, "rgba(103,128,159,0)");
  horizon.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = horizon;
  ctx.fillRect(0, 0, width, height);

  const vignette = ctx.createRadialGradient(width / 2, height / 2, Math.min(width, height) * 0.22, width / 2, height / 2, Math.max(width, height) * 0.78);
  vignette.addColorStop(0, "rgba(0,0,0,0)");
  vignette.addColorStop(1, "rgba(0,0,0,.46)");
  ctx.fillStyle = vignette;
  ctx.fillRect(0, 0, width, height);
}

function drawGrid(ctx, project, bounds, width, height) {
  const extent = Math.max(700, bounds.dimensions.x * 1.58, bounds.dimensions.y * 1.58);
  const step = extent > 2000 ? 200 : extent > 1000 ? 100 : 50;
  ctx.save();
  for (let value = -extent; value <= extent; value += step) {
    const major = value === 0 || value % (step * 5) === 0;
    const alpha = major ? 0.11 : 0.033;
    const horizontal = [project({ x: -extent, y: value, z: 0 }), project({ x: extent, y: value, z: 0 })];
    const vertical = [project({ x: value, y: -extent, z: 0 }), project({ x: value, y: extent, z: 0 })];
    drawPolyline(ctx, horizontal, { stroke: `rgba(146,167,196,${alpha})`, width: major ? 1.05 : 0.65 });
    drawPolyline(ctx, vertical, { stroke: `rgba(146,167,196,${alpha})`, width: major ? 1.05 : 0.65 });
  }

  drawPolyline(ctx, [project({ x: -extent, y: 0, z: 0 }), project({ x: extent, y: 0, z: 0 })], { stroke: "rgba(208,223,243,.18)", width: 1.15, glow: 4 });
  drawPolyline(ctx, [project({ x: 0, y: -extent, z: 0 }), project({ x: 0, y: extent, z: 0 })], { stroke: "rgba(208,223,243,.18)", width: 1.15, glow: 4 });

  const dotExtent = Math.min(extent, step * 10);
  ctx.fillStyle = "rgba(177,194,215,.08)";
  for (let x = -dotExtent; x <= dotExtent; x += step) {
    for (let y = -dotExtent; y <= dotExtent; y += step) {
      const point = project({ x, y, z: 0 });
      if (point.x < -5 || point.x > width + 5 || point.y < -5 || point.y > height + 5) continue;
      ctx.beginPath(); ctx.arc(point.x, point.y, 0.7, 0, Math.PI * 2); ctx.fill();
    }
  }

  const origin = project({ x: 0, y: 0, z: 0 });
  ctx.fillStyle = "rgba(226,232,240,.56)";
  ctx.beginPath(); ctx.arc(origin.x, origin.y, 2.2, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
}

function drawContactShadow(ctx, part, project, sizeHint = 1) {
  const position = part.transform?.position || { x: 0, y: 0, z: 0 };
  const ground = project({ x: position.x, y: position.y, z: 0 });
  const center = project(position);
  const dimensions = part.dimensions || { x: 40, y: 40, z: 40 };
  const footprint = Math.max(dimensions.x, dimensions.y) * Math.max(0.12, center.scale) * sizeHint;
  const radiusX = clamp(footprint * 0.36, 5, 118);
  const radiusY = clamp(radiusX * 0.24, 2.5, 21);
  ctx.save();
  ctx.filter = "blur(10px)";
  ctx.fillStyle = "rgba(0,0,0,.22)";
  ctx.beginPath();
  ctx.ellipse(ground.x + radiusX * 0.08, ground.y + 3, radiusX * 1.08, radiusY * 1.16, -0.08, 0, Math.PI * 2);
  ctx.fill();
  ctx.filter = "blur(5px)";
  ctx.fillStyle = "rgba(0,0,0,.18)";
  ctx.beginPath();
  ctx.ellipse(ground.x, ground.y + 1.5, radiusX * 0.74, radiusY * 0.72, 0, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

function makeFaceGradient(ctx, points, color, factor, alpha) {
  const xs = points.map((point) => point.x);
  const ys = points.map((point) => point.y);
  const gradient = ctx.createLinearGradient(Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys));
  gradient.addColorStop(0, shade(color, factor * 1.18, alpha));
  gradient.addColorStop(0.52, shade(color, factor, alpha));
  gradient.addColorStop(1, shade(color, factor * 0.72, alpha));
  return gradient;
}

function drawProjectedCircle(ctx, points, { fill, stroke, width = 1, glow = 0 } = {}) {
  polygonPath(ctx, points);
  if (fill) { ctx.fillStyle = fill; ctx.fill(); }
  if (stroke) {
    ctx.strokeStyle = stroke;
    ctx.lineWidth = width;
    if (glow) { ctx.shadowColor = stroke; ctx.shadowBlur = glow; }
    ctx.stroke();
  }
}

function projectedRing(part, project, axis, offset, radiusA, radiusB, segments = 30) {
  const points = [];
  for (let index = 0; index < segments; index += 1) {
    const angle = (index / segments) * Math.PI * 2;
    const local = axis === "x"
      ? { x: offset, y: Math.cos(angle) * radiusA, z: Math.sin(angle) * radiusB }
      : axis === "y"
        ? { x: Math.cos(angle) * radiusA, y: offset, z: Math.sin(angle) * radiusB }
        : { x: Math.cos(angle) * radiusA, y: Math.sin(angle) * radiusB, z: offset };
    points.push(project(localToWorld(part, local)));
  }
  return points;
}

function drawBoxDetails(ctx, part, project, selected) {
  const name = String(part.name || "").toLowerCase();
  const d = part.dimensions;
  const hx = d.x / 2; const hy = d.y / 2; const hz = d.z / 2;
  const edge = selected ? "rgba(255,255,255,.86)" : "rgba(226,235,246,.28)";

  if (["board", "sensor"].includes(part.primitive) || ["electronics", "board"].includes(part.category)) {
    const topZ = hz + 0.12;
    const chip = [
      { x: -hx * 0.26, y: -hy * 0.24, z: topZ }, { x: hx * 0.27, y: -hy * 0.24, z: topZ },
      { x: hx * 0.27, y: hy * 0.24, z: topZ }, { x: -hx * 0.26, y: hy * 0.24, z: topZ },
    ].map((point) => project(localToWorld(part, point)));
    polygonPath(ctx, chip);
    ctx.fillStyle = "rgba(7,11,16,.62)";
    ctx.fill();
    ctx.strokeStyle = edge;
    ctx.lineWidth = 0.8;
    ctx.stroke();
    [[-0.36, -0.34], [0.36, -0.34], [0.36, 0.34], [-0.36, 0.34]].forEach(([x, y]) => {
      const point = project(localToWorld(part, { x: hx * x, y: hy * y, z: topZ }));
      ctx.fillStyle = "rgba(8,11,15,.84)";
      ctx.beginPath(); ctx.arc(point.x, point.y, clamp(point.scale * 1.7, 0.8, 2.1), 0, Math.PI * 2); ctx.fill();
    });
  }

  if (/monitor|display/.test(name)) {
    const negativeFace = [
      { x: -hx * 0.83, y: -hy - 0.15, z: -hz * 0.69 }, { x: hx * 0.83, y: -hy - 0.15, z: -hz * 0.69 },
      { x: hx * 0.83, y: -hy - 0.15, z: hz * 0.69 }, { x: -hx * 0.83, y: -hy - 0.15, z: hz * 0.69 },
    ];
    const positiveFace = negativeFace.map((point) => ({ ...point, y: hy + 0.15 }));
    const negativeProjected = negativeFace.map((point) => project(localToWorld(part, point)));
    const positiveProjected = positiveFace.map((point) => project(localToWorld(part, point)));
    const screen = negativeProjected.reduce((sum, point) => sum + point.depth, 0) < positiveProjected.reduce((sum, point) => sum + point.depth, 0)
      ? negativeProjected : positiveProjected;
    polygonPath(ctx, screen);
    const gradient = ctx.createLinearGradient(screen[0].x, screen[0].y, screen[2].x, screen[2].y);
    gradient.addColorStop(0, "rgba(16,24,34,.94)");
    gradient.addColorStop(0.55, "rgba(5,9,14,.98)");
    gradient.addColorStop(1, "rgba(30,42,56,.76)");
    ctx.fillStyle = gradient;
    ctx.fill();
    ctx.strokeStyle = selected ? "rgba(255,255,255,.76)" : "rgba(191,207,226,.32)";
    ctx.lineWidth = 1;
    ctx.stroke();
    drawPolyline(ctx, [screen[0], screen[2]], { stroke: "rgba(210,228,248,.055)", width: 0.8 });
  }

  if (/battery|lipo/.test(name)) {
    [-0.23, 0.23].forEach((x) => {
      const line = [
        project(localToWorld(part, { x: hx * x, y: -hy - 0.1, z: -hz * 0.86 })),
        project(localToWorld(part, { x: hx * x, y: -hy - 0.1, z: hz * 0.86 })),
      ];
      drawPolyline(ctx, line, { stroke: "rgba(221,229,240,.22)", width: 1 });
    });
  }

  if (/radio|transmitter|controller/.test(name) && part.category === "ground_equipment") {
    const topZ = hz + 0.18;
    [-0.27, 0.27].forEach((x) => {
      const center = { x: hx * x, y: -hy * 0.05, z: topZ };
      const ring = [];
      for (let i = 0; i < 18; i += 1) {
        const a = i / 18 * Math.PI * 2;
        ring.push(project(localToWorld(part, { x: center.x + Math.cos(a) * hx * 0.1, y: center.y + Math.sin(a) * hy * 0.15, z: topZ })));
      }
      drawProjectedCircle(ctx, ring, { fill: "rgba(7,10,14,.7)", stroke: edge, width: 0.8 });
    });
  }

  if (/camera/.test(name)) {
    const ring = [];
    for (let i = 0; i < 24; i += 1) {
      const a = i / 24 * Math.PI * 2;
      ring.push(project(localToWorld(part, { x: hx + 0.25, y: Math.cos(a) * hy * 0.45, z: Math.sin(a) * hz * 0.45 })));
    }
    drawProjectedCircle(ctx, ring, { fill: "rgba(3,7,12,.9)", stroke: selected ? "rgba(255,255,255,.9)" : "rgba(191,211,234,.4)", width: 1.1, glow: selected ? 8 : 0 });
  }

  if (part.primitive === "rounded_box" || /enclosure|housing|case|cabinet/.test(name)) {
    [-0.38, -0.14, 0.1, 0.34].forEach((offset) => {
      const vent = [
        project(localToWorld(part, { x: -hx * 0.52, y: hy + 0.14, z: hz * offset })),
        project(localToWorld(part, { x: hx * 0.52, y: hy + 0.14, z: hz * offset })),
      ];
      drawPolyline(ctx, vent, { stroke: "rgba(226,235,246,.14)", width: 0.8 });
    });
  }

  if (part.primitive === "plate") {
    const border = [
      { x: -hx * 0.92, y: -hy * 0.92, z: hz + 0.08 },
      { x: hx * 0.92, y: -hy * 0.92, z: hz + 0.08 },
      { x: hx * 0.92, y: hy * 0.92, z: hz + 0.08 },
      { x: -hx * 0.92, y: hy * 0.92, z: hz + 0.08 },
    ].map((point) => project(localToWorld(part, point)));
    drawPolyline(ctx, [...border, border[0]], { stroke: selected ? "rgba(255,255,255,.56)" : "rgba(230,237,246,.12)", width: 0.8 });
  }
}


function drawBoxPart(ctx, part, project, selected) {
  if (isRotorLikePart(part) && ["plate", "box", "rounded_box", "placeholder"].includes(part.primitive)) return drawPropellerPart(ctx, part, project, selected);
  const corners = partCorners(part);
  const projected = corners.map(project);
  const color = CATEGORY_COLORS[part.category] || CATEGORY_COLORS[part.primitive] || CATEGORY_COLORS.placeholder;
  const primitive = String(part.primitive || "box");
  if (!part.metadata?.suppressShadow) drawContactShadow(ctx, part, project, primitive === "plate" ? 0.92 : 1);
  const faces = BOX_FACES.map((indices, faceIndex) => {
    const points = indices.map((index) => projected[index]);
    return { points, depth: points.reduce((sum, point) => sum + point.depth, 0) / points.length, faceIndex };
  }).sort((a, b) => b.depth - a.depth);

  ctx.save();
  if (selected) {
    ctx.shadowColor = "rgba(220,235,255,.52)";
    ctx.shadowBlur = 18;
  }
  faces.forEach((face) => {
    polygonPath(ctx, face.points);
    let factor = [0.62, 1.12, 0.8, 0.96, 0.72, 0.88][face.faceIndex] || 0.86;
    let alpha = primitive === "placeholder" ? 0.68 : 0.9;
    if (primitive === "plate") {
      factor += face.faceIndex === 1 ? 0.2 : 0.03;
      alpha = 0.94;
    }
    if (primitive === "rounded_box") {
      factor += face.faceIndex === 1 ? 0.08 : 0;
      alpha = 0.92;
    }
    if (primitive === "board") {
      factor += face.faceIndex === 1 ? 0.12 : -0.02;
      alpha = 0.95;
    }
    ctx.fillStyle = makeFaceGradient(ctx, face.points, color, factor, alpha);
    ctx.fill();
    ctx.strokeStyle = selected ? "rgba(247,251,255,.94)" : primitive === "board" ? "rgba(228,236,245,.28)" : "rgba(216,227,240,.22)";
    ctx.lineWidth = selected ? 1.65 : primitive === "plate" ? 0.8 : 0.72;
    ctx.stroke();
  });
  ctx.restore();

  const top = [4, 7, 6, 5].map((index) => projected[index]);
  const topAnchor = top[0];
  const inset = top.map((point) => ({
    x: point.x * 0.92 + topAnchor.x * 0.08,
    y: point.y * 0.92 + topAnchor.y * 0.08,
  }));
  drawPolyline(ctx, [...inset, inset[0]], { stroke: selected ? "rgba(255,255,255,.62)" : "rgba(230,237,246,.12)", width: primitive === "plate" ? 0.7 : 0.8 });
  if (primitive !== "plate") {
    const sheen = ctx.createLinearGradient(top[0].x, top[0].y, top[2].x, top[2].y);
    sheen.addColorStop(0, "rgba(255,255,255,.1)");
    sheen.addColorStop(1, "rgba(255,255,255,0)");
    polygonPath(ctx, inset);
    ctx.fillStyle = sheen;
    ctx.fill();
  }
  if (!part.metadata?.suppressDetails) drawBoxDetails(ctx, part, project, selected);
  return screenBounds(projected, project(part.transform.position));
}

function drawCylinderPart(ctx, part, project, selected) {
  if (isRotorLikePart(part)) return drawPropellerPart(ctx, part, project, selected);
  const d = part.dimensions;
  const axis = part.category === "wheel" ? "y" : "z";
  const half = axis === "x" ? d.x / 2 : axis === "y" ? d.y / 2 : d.z / 2;
  const radiusA = axis === "x" ? d.y / 2 : d.x / 2;
  const radiusB = axis === "z" ? d.y / 2 : d.z / 2;
  const segments = 28;
  const frontRadius = part.primitive === "cone" ? 0.28 : 1;
  const backRing = projectedRing(part, project, axis, -half, radiusA, radiusB, segments);
  const frontRing = projectedRing(part, project, axis, half, radiusA * frontRadius, radiusB * frontRadius, segments);
  const allPoints = [...backRing, ...frontRing];
  const color = CATEGORY_COLORS[part.category] || CATEGORY_COLORS.placeholder;
  drawContactShadow(ctx, part, project, part.category === "wheel" ? 0.92 : 0.82);

  const backDepth = backRing.reduce((sum, point) => sum + point.depth, 0) / segments;
  const frontDepth = frontRing.reduce((sum, point) => sum + point.depth, 0) / segments;
  const farRing = backDepth > frontDepth ? backRing : frontRing;
  const nearRing = backDepth > frontDepth ? frontRing : backRing;

  ctx.save();
  if (selected) { ctx.shadowColor = "rgba(220,235,255,.55)"; ctx.shadowBlur = 18; }
  drawProjectedCircle(ctx, farRing, { fill: shade(color, part.category === "wheel" ? 0.44 : 0.58, 0.92), stroke: "rgba(219,229,241,.18)", width: 0.7 });
  const sides = [];
  for (let index = 0; index < segments; index += 1) {
    const next = (index + 1) % segments;
    const points = [backRing[index], backRing[next], frontRing[next], frontRing[index]];
    sides.push({ points, depth: points.reduce((sum, point) => sum + point.depth, 0) / 4, index });
  }
  sides.sort((a, b) => b.depth - a.depth).forEach((side) => {
    polygonPath(ctx, side.points);
    const light = (part.category === "wheel" ? 0.56 : 0.72) + Math.max(0, Math.cos((side.index / segments) * Math.PI * 2 - 0.8)) * (part.category === "wheel" ? 0.24 : 0.34);
    ctx.fillStyle = makeFaceGradient(ctx, side.points, color, light, 0.92);
    ctx.fill();
    ctx.strokeStyle = selected ? "rgba(248,252,255,.72)" : "rgba(221,230,241,.12)";
    ctx.lineWidth = selected ? 1.2 : 0.55;
    ctx.stroke();
  });
  const nearFill = part.primitive === "ring" ? "rgba(10,14,20,.12)" : makeFaceGradient(ctx, nearRing, color, part.category === "wheel" ? 0.92 : 1.08, 0.94);
  drawProjectedCircle(ctx, nearRing, { fill: nearFill, stroke: selected ? "rgba(255,255,255,.94)" : "rgba(226,235,246,.34)", width: selected ? 1.55 : 0.85 });
  if (part.primitive === "ring" || part.category === "wheel") {
    const innerScale = part.category === "wheel" ? 0.48 : 0.6;
    const inner = nearRing.map((point) => ({
      x: point.x * innerScale + project(part.transform.position).x * (1 - innerScale),
      y: point.y * innerScale + project(part.transform.position).y * (1 - innerScale),
    }));
    drawProjectedCircle(ctx, inner, { fill: part.category === "wheel" ? "rgba(22,28,35,.98)" : "rgba(5,8,12,.88)", stroke: "rgba(226,235,246,.2)", width: 0.7 });
    if (part.category === "wheel") {
      for (let spoke = 0; spoke < 6; spoke += 1) {
        const start = project(part.transform.position);
        const edge = nearRing[Math.floor(spoke / 6 * nearRing.length)];
        drawPolyline(ctx, [start, edge], { stroke: "rgba(218,229,241,.18)", width: 0.75 });
      }
    }
  }
  ctx.restore();
  return screenBounds(allPoints, project(part.transform.position));
}

function rotate2d(point, angle) {
  const c = Math.cos(angle); const s = Math.sin(angle);
  return { x: point.x * c - point.y * s, y: point.x * s + point.y * c };
}

function isRotorLikePart(part) {
  const name = [part?.name, part?.category, part?.primitive].filter(Boolean).join(" ").toLowerCase();
  const dimensions = part?.dimensions || { x: 0, y: 0, z: 0 };
  const span = Math.max(dimensions.x || 0, dimensions.y || 0);
  const thickness = Math.max(1, dimensions.z || 1);
  if (/\b(prop(?:eller)?|rotor|fan|impeller)\b/.test(name)) return true;
  return part?.category === "actuator" && span >= 60 && span / thickness >= 2.6;
}

function isDroneFramePart(part) {
  const text = [part?.id, part?.name, part?.category, part?.primitive, part?.metadata?.role]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  if (part?.primitive === "drone_frame") return true;
  if (part?.category !== "structure") return false;
  return /airframe|carbon frame|quadcopter frame|drone frame|5[ -]?inch frame|master 5|source one/.test(text);
}

function makeSceneSolid({ id, name, category = "carbon", primitive = "rounded_box", position, rotation = { x: 0, y: 0, z: 0 }, dimensions }) {
  return {
    id,
    name,
    category,
    primitive,
    transform: { position, rotation, scale: { x: 1, y: 1, z: 1 } },
    dimensions,
    metadata: { suppressShadow: true, suppressDetails: true },
  };
}

function beamBetween(id, start, end, width, height, zOffset = 0) {
  const dx = end.x - start.x;
  const dy = end.y - start.y;
  const length = Math.max(1, Math.hypot(dx, dy));
  return makeSceneSolid({
    id,
    name: "Carbon arm",
    position: { x: (start.x + end.x) / 2, y: (start.y + end.y) / 2, z: (start.z + end.z) / 2 + zOffset },
    rotation: { x: 0, y: 0, z: Math.atan2(dy, dx) * 180 / Math.PI },
    dimensions: { x: length, y: width, z: height },
  });
}

function drawDroneFramePart(ctx, part, project, selected, sceneParts = []) {
  const center = part.transform?.position || { x: 0, y: 0, z: 0 };
  const frameSpan = Math.max(150, Math.min(320, Math.max(part.dimensions?.x || 230, part.dimensions?.y || 230)));
  const nearbyMotors = sceneParts
    .filter((candidate) => /\bmotor\b/.test(`${candidate?.id || ""} ${candidate?.name || ""}`.toLowerCase()))
    .filter((candidate) => {
      const position = candidate?.transform?.position;
      if (!position) return false;
      const radial = Math.hypot(position.x - center.x, position.y - center.y);
      return radial > frameSpan * 0.18 && radial < frameSpan * 0.82;
    })
    .sort((a, b) => project(b.transform.position).depth - project(a.transform.position).depth)
    .slice(0, 4);
  const fallbackRadius = frameSpan * 0.36;
  const motorPositions = nearbyMotors.length >= 4
    ? nearbyMotors.map((motor) => motor.transform.position)
    : [
        { x: center.x + fallbackRadius, y: center.y + fallbackRadius, z: center.z + 7 },
        { x: center.x + fallbackRadius, y: center.y - fallbackRadius, z: center.z + 7 },
        { x: center.x - fallbackRadius, y: center.y - fallbackRadius, z: center.z + 7 },
        { x: center.x - fallbackRadius, y: center.y + fallbackRadius, z: center.z + 7 },
      ];

  const armStartRadius = Math.max(20, frameSpan * 0.115);
  const armEndInset = Math.max(10, frameSpan * 0.055);
  const solids = [];
  motorPositions.forEach((motor, index) => {
    const dx = motor.x - center.x;
    const dy = motor.y - center.y;
    const radial = Math.hypot(dx, dy) || 1;
    const direction = { x: dx / radial, y: dy / radial };
    const start = { x: center.x + direction.x * armStartRadius, y: center.y + direction.y * armStartRadius, z: center.z + 7 };
    const end = { x: motor.x - direction.x * armEndInset, y: motor.y - direction.y * armEndInset, z: center.z + 7 };
    solids.push(beamBetween(`frame_arm_${index + 1}`, start, end, Math.max(12, frameSpan * 0.058), 5.5));
    solids.push(makeSceneSolid({
      id: `frame_motor_pad_${index + 1}`,
      name: "Motor pad",
      primitive: "cylinder",
      position: { x: motor.x, y: motor.y, z: center.z + 7.5 },
      dimensions: { x: 34, y: 34, z: 5.5 },
    }));
  });

  const lowerPlate = makeSceneSolid({
    id: "frame_lower_plate",
    name: "Lower carbon plate",
    primitive: "plate",
    position: { x: center.x, y: center.y, z: center.z + 7 },
    rotation: { x: 0, y: 0, z: 45 },
    dimensions: { x: Math.max(70, frameSpan * 0.34), y: Math.max(58, frameSpan * 0.27), z: 4.5 },
  });
  const upperPlate = makeSceneSolid({
    id: "frame_upper_plate",
    name: "Top carbon plate",
    primitive: "plate",
    position: { x: center.x, y: center.y, z: center.z + 24 },
    rotation: { x: 0, y: 0, z: 45 },
    dimensions: { x: Math.max(76, frameSpan * 0.36), y: Math.max(48, frameSpan * 0.23), z: 3.2 },
  });
  solids.push(lowerPlate);

  const standoffX = Math.max(22, frameSpan * 0.105);
  const standoffY = Math.max(17, frameSpan * 0.08);
  [[-1, -1], [1, -1], [1, 1], [-1, 1]].forEach(([sx, sy], index) => {
    solids.push(makeSceneSolid({
      id: `frame_standoff_${index + 1}`,
      name: "Stack standoff",
      category: "connector",
      primitive: "cylinder",
      position: { x: center.x + sx * standoffX, y: center.y + sy * standoffY, z: center.z + 15.5 },
      dimensions: { x: 5.2, y: 5.2, z: 18 },
    }));
  });

  const frontY = Math.max(...motorPositions.map((position) => position.y));
  const cameraY = center.y + (frontY - center.y) * 0.42;
  [-1, 1].forEach((side, index) => {
    solids.push(makeSceneSolid({
      id: `frame_camera_side_${index + 1}`,
      name: "Camera side plate",
      primitive: "plate",
      position: { x: center.x + side * 19, y: cameraY, z: center.z + 20 },
      rotation: { x: 90, y: 0, z: 0 },
      dimensions: { x: 5, y: 34, z: 26 },
    }));
  });

  drawContactShadow(ctx, { ...part, dimensions: { x: frameSpan * 0.78, y: frameSpan * 0.78, z: 12 } }, project, 1.04);
  const screens = [];
  solids.sort((a, b) => project(b.transform.position).depth - project(a.transform.position).depth).forEach((solid) => {
    const screen = solid.primitive === "cylinder"
      ? drawCylinderPart(ctx, solid, project, selected)
      : drawBoxPart(ctx, solid, project, selected);
    screens.push(screen);
  });
  screens.push(drawBoxPart(ctx, upperPlate, project, selected));

  const points = screens.flatMap((screen) => [
    { x: screen.left, y: screen.top }, { x: screen.right, y: screen.top },
    { x: screen.right, y: screen.bottom }, { x: screen.left, y: screen.bottom },
  ]);
  return screenBounds(points, project({ x: center.x, y: center.y, z: center.z + 18 }));
}

function anchorTowardPart(part, target) {
  const position = part.transform?.position || { x: 0, y: 0, z: 0 };
  const dimensions = part.dimensions || { x: 1, y: 1, z: 1 };
  const dx = (target.x || 0) - position.x;
  const dy = (target.y || 0) - position.y;
  const dz = (target.z || 0) - position.z;
  const length = Math.hypot(dx, dy, dz) || 1;
  const direction = { x: dx / length, y: dy / length, z: dz / length };
  return {
    x: position.x + direction.x * (dimensions.x / 2) * 0.68,
    y: position.y + direction.y * (dimensions.y / 2) * 0.68,
    z: position.z + direction.z * (dimensions.z / 2) * 0.55,
  };
}

function assemblyRoleRank(part) {
  const category = String(part?.category || "");
  if (category === "structure") return 6;
  if (category === "enclosure") return 5;
  if (category === "motor" || category === "wheel") return 4;
  if (category === "battery" || category === "board") return 3;
  if (category === "sensor" || category === "connector") return 2;
  return 1;
}

function computeAssemblyLinks(parts) {
  const visible = (parts || []).filter((part) => part?.visible !== false);
  if (visible.length < 2) return [];
  const structureHosts = visible.filter((part) => ["structure", "enclosure"].includes(part.category));
  const genericHosts = visible.filter((part) => !["sensor", "connector"].includes(part.category));
  const used = new Set();
  const links = [];

  visible.forEach((part) => {
    const position = part.transform?.position;
    if (!position) return;
    const explicitParent = part.parent_id && part.parent_id !== "root_assembly"
      ? visible.find((candidate) => candidate.id === part.parent_id)
      : null;
    if (explicitParent) {
      const target = explicitParent.transform?.position;
      if (target) {
        const distance = Math.hypot(target.x - position.x, target.y - position.y, target.z - position.z);
        const a = part.id < explicitParent.id ? part.id : explicitParent.id;
        const b = part.id < explicitParent.id ? explicitParent.id : part.id;
        const key = `${a}::${b}`;
        if (!used.has(key)) {
          used.add(key);
          links.push({ id: key, sourceId: part.id, targetId: explicitParent.id, emphasis: isRotorLikePart(part) ? "primary" : "standard", distance });
        }
      }
      return;
    }
    const pool = isRotorLikePart(part)
      ? (structureHosts.length ? structureHosts : genericHosts)
      : ["board", "battery", "sensor", "connector", "actuator", "motor", "wheel", "placeholder"].includes(part.category)
        ? (structureHosts.length ? structureHosts : genericHosts)
        : genericHosts;
    const candidates = pool.filter((candidate) => candidate.id !== part.id);
    if (!candidates.length) return;
    let best = null;
    candidates.forEach((candidate) => {
      const target = candidate.transform?.position;
      if (!target) return;
      const dx = target.x - position.x;
      const dy = target.y - position.y;
      const dz = target.z - position.z;
      const distance = Math.hypot(dx, dy, dz);
      if (!distance || distance > 520) return;
      const preferred = assemblyRoleRank(candidate) * 18;
      const verticalPenalty = Math.abs(dz) * 0.35;
      const score = distance - preferred + verticalPenalty;
      if (!best || score < best.score) best = { candidate, distance, score };
    });
    if (!best) return;
    const a = part.id < best.candidate.id ? part.id : best.candidate.id;
    const b = part.id < best.candidate.id ? best.candidate.id : part.id;
    const key = `${a}::${b}`;
    if (used.has(key)) return;
    used.add(key);
    links.push({
      id: key,
      sourceId: part.id,
      targetId: best.candidate.id,
      emphasis: isRotorLikePart(part) || isRotorLikePart(best.candidate) ? "primary" : part.category === "sensor" ? "light" : "standard",
      distance: best.distance,
    });
  });

  return links;
}

function drawAssemblyLink(ctx, link, partMap, project, selected = false) {
  const source = partMap.get(link.sourceId);
  const target = partMap.get(link.targetId);
  if (!source || !target) return;
  const start = anchorTowardPart(source, target.transform?.position || { x: 0, y: 0, z: 0 });
  const end = anchorTowardPart(target, source.transform?.position || { x: 0, y: 0, z: 0 });
  const dx = end.x - start.x;
  const dy = end.y - start.y;
  const dz = end.z - start.z;
  const planar = Math.hypot(dx, dy);
  const lift = planar > 140 ? Math.min(18, planar * 0.06) : Math.min(8, Math.abs(dz) * 0.35);
  const path3d = planar > 80
    ? [
        start,
        { x: start.x + dx * 0.32, y: start.y + dy * 0.32, z: Math.max(start.z, end.z) + lift },
        { x: start.x + dx * 0.68, y: start.y + dy * 0.68, z: Math.max(start.z, end.z) + lift * 0.85 },
        end,
      ]
    : [start, end];
  const points = path3d.map(project);
  const outer = selected ? "rgba(239,247,255,.34)" : link.emphasis === "primary" ? "rgba(216,229,244,.24)" : "rgba(174,193,217,.18)";
  const inner = selected ? "rgba(255,255,255,.88)" : link.emphasis === "primary" ? "rgba(228,237,247,.78)" : "rgba(206,221,239,.52)";
  const width = selected ? 3.4 : link.emphasis === "primary" ? 2.8 : link.emphasis === "light" ? 1.55 : 2.15;

  drawPolyline(ctx, points, { stroke: outer, width: width + 2.2, glow: selected ? 9 : 0 });
  drawPolyline(ctx, points, { stroke: inner, width, dash: link.emphasis === "light" ? [4, 4] : undefined });

  [points[0], points[points.length - 1]].forEach((point) => {
    ctx.save();
    ctx.fillStyle = selected ? "rgba(255,255,255,.92)" : "rgba(224,233,244,.7)";
    ctx.beginPath();
    ctx.arc(point.x, point.y, selected ? 2.4 : 1.8, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  });
}

function drawPropellerPart(ctx, part, project, selected) {
  const d = part.dimensions || { x: 120, y: 120, z: 12 };
  const radius = Math.max(d.x, d.y) / 2;
  const thickness = Math.max(3, d.z || Math.max(4, radius * 0.08));
  const z = 0;
  const disc = projectedRing(part, project, "z", z, radius, radius, 44);
  drawContactShadow(ctx, part, project, 0.95);
  ctx.save();

  const sweep = projectedRing(part, project, "z", z, radius * 1.01, radius * 1.01, 48);
  drawProjectedCircle(ctx, sweep, {
    fill: "rgba(125,145,170,.012)",
    stroke: selected ? "rgba(242,249,255,.52)" : "rgba(192,210,232,.1)",
    width: selected ? 1.15 : 0.6,
  });

  const bladeCount = radius > 74 ? 4 : 3;
  const bladeLift = Math.max(1.2, thickness * 0.22);
  const bladeSurfaces = [];
  for (let index = 0; index < bladeCount; index += 1) {
    const angle = index / bladeCount * Math.PI * 2 + 0.14;
    const profileTop = [
      { x: radius * 0.1, y: -radius * 0.08, z: bladeLift },
      { x: radius * 0.26, y: -radius * 0.13, z: bladeLift * 1.15 },
      { x: radius * 0.72, y: -radius * 0.1, z: bladeLift * 0.7 },
      { x: radius * 0.98, y: -radius * 0.02, z: 0 },
      { x: radius * 0.76, y: radius * 0.07, z: -bladeLift * 0.55 },
      { x: radius * 0.28, y: radius * 0.105, z: -bladeLift * 0.9 },
      { x: radius * 0.11, y: radius * 0.06, z: -bladeLift * 0.38 },
    ].map((point) => {
      const rotated = rotate2d(point, angle);
      return project(localToWorld(part, { x: rotated.x, y: rotated.y, z: point.z }));
    });
    bladeSurfaces.push({ points: profileTop, depth: profileTop.reduce((sum, point) => sum + point.depth, 0) / profileTop.length });
  }

  bladeSurfaces.sort((a, b) => b.depth - a.depth).forEach(({ points }) => {
    polygonPath(ctx, points);
    const gradient = ctx.createLinearGradient(points[0].x, points[0].y, points[3].x, points[3].y);
    gradient.addColorStop(0, selected ? "rgba(238,244,250,.92)" : "rgba(197,208,222,.86)");
    gradient.addColorStop(0.42, selected ? "rgba(191,206,223,.88)" : "rgba(132,149,170,.84)");
    gradient.addColorStop(1, selected ? "rgba(86,103,126,.9)" : "rgba(58,72,89,.88)");
    ctx.fillStyle = gradient;
    ctx.fill();
    ctx.strokeStyle = selected ? "rgba(255,255,255,.88)" : "rgba(223,233,244,.22)";
    ctx.lineWidth = selected ? 1.1 : 0.65;
    ctx.stroke();
  });

  const hubOuter = projectedRing(part, project, "z", z + thickness * 0.16, Math.max(8, radius * 0.12), Math.max(8, radius * 0.12), 28);
  drawProjectedCircle(ctx, hubOuter, {
    fill: selected ? "rgba(44,54,68,.98)" : "rgba(28,35,45,.98)",
    stroke: selected ? "rgba(255,255,255,.9)" : "rgba(218,229,242,.3)",
    width: 1,
  });
  const hubInner = projectedRing(part, project, "z", z + thickness * 0.2, Math.max(4, radius * 0.046), Math.max(4, radius * 0.046), 24);
  drawProjectedCircle(ctx, hubInner, {
    fill: "rgba(9,14,20,.96)",
    stroke: selected ? "rgba(243,248,253,.72)" : "rgba(188,203,222,.22)",
    width: 0.8,
  });

  for (let spoke = 0; spoke < bladeCount; spoke += 1) {
    const a = spoke / bladeCount * Math.PI * 2 + 0.14;
    const root = rotate2d({ x: radius * 0.16, y: 0 }, a);
    const rootPoint = project(localToWorld(part, { x: root.x, y: root.y, z: 0 }));
    drawPolyline(ctx, [project(part.transform.position), rootPoint], {
      stroke: selected ? "rgba(248,252,255,.52)" : "rgba(201,215,234,.18)",
      width: 0.8,
    });
  }

  ctx.restore();
  return screenBounds(disc, project(part.transform.position));
}

function drawRegion(ctx, region, project, selected) {
  const pseudo = {
    ...region,
    category: "sensor",
    primitive: "box",
    transform: {
      position: region.transform?.position || { x: 0, y: 0, z: 0 },
      rotation: region.transform?.rotation || { x: 0, y: 0, z: 0 },
      scale: { x: 1, y: 1, z: 1 },
    },
  };
  const corners = partCorners(pseudo).map(project);
  ctx.save();
  if (selected) { ctx.shadowColor = "rgba(206,225,247,.35)"; ctx.shadowBlur = 12; }
  BOX_EDGES.forEach(([from, to], index) => {
    drawPolyline(ctx, [corners[from], corners[to]], {
      stroke: selected ? "rgba(226,239,255,.6)" : "rgba(151,173,201,.23)",
      width: selected ? 1.35 : 0.82,
      dash: index < 4 ? [6, 5] : [5, 5],
    });
  });
  const floor = [0, 1, 2, 3].map((index) => corners[index]);
  polygonPath(ctx, floor);
  ctx.fillStyle = selected ? "rgba(142,171,207,.04)" : "rgba(115,143,177,.018)";
  ctx.fill();
  const topCorners = [4, 5, 6, 7];
  topCorners.forEach((index) => {
    ctx.fillStyle = selected ? "rgba(235,245,255,.72)" : "rgba(188,207,229,.28)";
    ctx.beginPath(); ctx.arc(corners[index].x, corners[index].y, selected ? 1.8 : 1.25, 0, Math.PI * 2); ctx.fill();
  });
  ctx.restore();
  return screenBounds(corners, project(pseudo.transform.position));
}

function drawCog(ctx, point) {
  if (!point) return;
  ctx.save();
  ctx.strokeStyle = "rgba(242,248,255,.88)";
  ctx.fillStyle = "rgba(10,15,22,.8)";
  ctx.lineWidth = 1.4;
  ctx.shadowColor = "rgba(206,228,255,.48)";
  ctx.shadowBlur = 10;
  ctx.beginPath(); ctx.arc(point.x, point.y, 8, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
  ctx.shadowBlur = 0;
  ctx.beginPath();
  ctx.moveTo(point.x - 14, point.y); ctx.lineTo(point.x - 5, point.y);
  ctx.moveTo(point.x + 5, point.y); ctx.lineTo(point.x + 14, point.y);
  ctx.moveTo(point.x, point.y - 14); ctx.lineTo(point.x, point.y - 5);
  ctx.moveTo(point.x, point.y + 5); ctx.lineTo(point.x, point.y + 14);
  ctx.stroke();
  ctx.restore();
}

function formatDimensions(dimensions) {
  if (!dimensions) return "Unknown";
  return `${Math.round(dimensions.x)} × ${Math.round(dimensions.y)} × ${Math.round(dimensions.z)} mm`;
}

function formatMass(value) {
  return Number.isFinite(Number(value)) ? `${Number(value).toFixed(Number(value) >= 10 ? 1 : 2)} kg` : "Incomplete";
}

export function PrototypeTree({ prototype, selectedId, onSelect, hiddenIds, onToggleHidden }) {
  const [regionsOpen, setRegionsOpen] = useState(true);
  const groups = useMemo(() => {
    const output = new Map();
    prototype.parts.forEach((part) => {
      const key = part.category || "other";
      output.set(key, [...(output.get(key) || []), part]);
    });
    return [...output.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [prototype.parts]);
  return (
    <aside className="prototype-tree-panel">
      <div className="prototype-panel-heading">
        <div><span>Assembly</span><strong>{prototype.assembly.name}</strong></div>
        <span>{prototype.parts.length}</span>
      </div>
      <div className="prototype-tree-scroll">
        {groups.map(([category, parts]) => (
          <div className="prototype-tree-group" key={category}>
            <div className="prototype-tree-group-title">{category.replaceAll("_", " ")}</div>
            {parts.map((part) => {
              const hidden = hiddenIds.has(part.id);
              return (
                <div key={part.id} className={`prototype-tree-item ${selectedId === part.id ? "selected" : ""}`}>
                  <button type="button" className="prototype-tree-select" onClick={() => onSelect(part.id)}>
                    <Box size={14} /><span>{part.name}</span>
                  </button>
                  <button type="button" className="prototype-tree-visibility" aria-label={`${hidden ? "Show" : "Hide"} ${part.name}`} onClick={() => onToggleHidden(part.id)}>
                    {hidden ? <EyeOff size={13} /> : <Eye size={13} />}
                  </button>
                </div>
              );
            })}
          </div>
        ))}
        {prototype.functional_regions.length ? (
          <div className="prototype-tree-group">
            <button type="button" className="prototype-tree-group-toggle" onClick={() => setRegionsOpen((open) => !open)}>
              {regionsOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />} Functional regions
            </button>
            {regionsOpen ? prototype.functional_regions.map((region) => (
              <button key={region.id} type="button" className={`prototype-tree-select prototype-region-row ${selectedId === region.id ? "selected" : ""}`} onClick={() => onSelect(region.id)}>
                <ScanLine size={14} /><span>{region.label}</span>
              </button>
            )) : null}
          </div>
        ) : null}
      </div>
    </aside>
  );
}

export function PrototypeInspector({ item, onLocateArchitecture, onLocateSchematic, onResetPlacement }) {
  if (!item) {
    return <aside className="prototype-inspector-panel prototype-empty-inspector"><Crosshair size={20} /><strong>Select a component</strong><p>Choose an item in the assembly or click it in the viewport.</p></aside>;
  }
  const sourceComponentId = item.source_component_ids?.[0] || "";
  return (
    <aside className="prototype-inspector-panel">
      <div className="prototype-inspector-heading"><span>{item.kind ? "Functional region" : item.category}</span><strong>{item.name || item.label}</strong></div>
      <dl className="prototype-inspector-grid">
        <div><dt>Dimensions</dt><dd>{formatDimensions(item.dimensions)}</dd></div>
        <div><dt>Position</dt><dd>{Math.round(item.transform?.position?.x || 0)}, {Math.round(item.transform?.position?.y || 0)}, {Math.round(item.transform?.position?.z || 0)} mm</dd></div>
        <div><dt>Rotation</dt><dd>{Math.round(item.transform?.rotation?.x || 0)}°, {Math.round(item.transform?.rotation?.y || 0)}°, {Math.round(item.transform?.rotation?.z || 0)}°</dd></div>
        {!item.kind ? <div><dt>Estimated mass</dt><dd>{formatMass(item.estimated_mass_kg)}</dd></div> : null}
        <div><dt>Placement</dt><dd>{item.placement_mode || "estimated"}</dd></div>
        <div><dt>Confidence</dt><dd>{Math.round(Number(item.confidence || 0) * 100)}%</dd></div>
        <div><dt>Status</dt><dd>{item.verification_status || "requires review"}</dd></div>
      </dl>
      {sourceComponentId ? <div className="prototype-trace-card"><Tag size={14} /><div><span>Canonical component</span><strong>{sourceComponentId}</strong></div></div> : null}
      {item.source_node_ids?.length ? <div className="prototype-trace-card"><LocateFixed size={14} /><div><span>Architecture nodes</span><strong>{item.source_node_ids.join(", ")}</strong></div></div> : null}
      {(item.requirement_ids?.length || item.source_requirement_ids?.length) ? <div className="prototype-trace-card"><Crosshair size={14} /><div><span>Requirements</span><strong>{[...(item.requirement_ids || []), ...(item.source_requirement_ids || [])].filter((value, index, values) => values.indexOf(value) === index).join(", ")}</strong></div></div> : null}
      {item.metadata?.specifications && Object.keys(item.metadata.specifications).length ? (
        <div className="prototype-specifications">
          <span>Source specifications</span>
          {Object.entries(item.metadata.specifications).slice(0, 8).map(([key, value]) => (
            <div key={key}><small>{key.replaceAll("_", " ")}</small><strong>{typeof value === "object" ? JSON.stringify(value) : String(value)}</strong></div>
          ))}
        </div>
      ) : null}
      {item.assumptions?.length ? <div className="prototype-assumptions"><span>Assumptions</span>{item.assumptions.map((assumption) => <p key={assumption}>{assumption}</p>)}</div> : null}
      <div className="prototype-inspector-actions">
        {item.source_node_ids?.length || sourceComponentId ? <button type="button" onClick={() => onLocateArchitecture?.(item)}>Locate in Architecture</button> : null}
        {sourceComponentId ? <button type="button" onClick={() => onLocateSchematic?.(sourceComponentId)}>Locate in Schematic</button> : null}
        {!item.kind ? <button type="button" onClick={() => onResetPlacement?.(item.id)}>Reset placement</button> : null}
      </div>
    </aside>
  );
}

export function PrototypeOverviewPanel({ prototype }) {
  const estimates = prototype.estimates || {};
  const mass = estimates.mass || {};
  const energy = estimates.energy || {};
  const unresolved = prototype.parts.filter((part) => part.placement_mode === "unresolved" || part.dimension_source === "estimated").length;
  return (
    <section className="prototype-overview-panel">
      <div className="prototype-overview-header">
        <span>Assembly overview</span>
        <strong>{prototype.assembly?.name || "Virtual prototype"}</strong>
        <small>{prototype.parts.length} physical parts · {prototype.functional_regions.length} functional regions</small>
      </div>
      <div className="prototype-summary-card">
        <div><span>Overall</span><strong>{formatDimensions(estimates.overall_dimensions_mm || prototype.assembly.dimensions)}</strong></div>
        <div><span>Mass</span><strong>{formatMass(mass.total_mass_kg || prototype.assembly.estimated_mass_kg)}</strong><small>{mass.missing_mass_parts ? `${mass.missing_mass_parts} missing` : "estimated total"}</small></div>
        <div><span>Center of gravity</span><strong>{estimates.estimated_center_of_gravity_mm ? `${Math.round(estimates.estimated_center_of_gravity_mm.x)}, ${Math.round(estimates.estimated_center_of_gravity_mm.y)}, ${Math.round(estimates.estimated_center_of_gravity_mm.z)} mm` : "Insufficient mass data"}</strong><small>{estimates.center_of_gravity_status || "partial"}</small></div>
        <div><span>Runtime</span><strong>{energy.estimated_runtime_hours ? `${Number(energy.estimated_runtime_hours).toFixed(1)} h` : "Insufficient data"}</strong><small>{energy.status || "insufficient_data"}</small></div>
        <div><span>Open assumptions</span><strong>{unresolved + (prototype.verification_items?.length || 0)}</strong><small>{Math.round(Number(prototype.completeness?.confidence || 0) * 100)}% prototype confidence</small></div>
      </div>
    </section>
  );
}


export default function VirtualPrototype({
  architecture,
  prototype: rawPrototype,
  viewState: rawViewState,
  onViewStateChange,
  onLocateArchitecture,
  onLocateSchematic,
  command = null,
  generationActive = false,
}) {
  const canvasRef = useRef(null);
  const containerRef = useRef(null);
  const dragRef = useRef(null);
  const pointerMapRef = useRef(new Map());
  const hitTargetsRef = useRef([]);
  const frameRef = useRef(0);
  const inertiaFrameRef = useRef(0);
  const notifyTimerRef = useRef(0);
  const lastNotifiedRef = useRef(null);
  const interactingRef = useRef(false);
  const [viewState, setViewState] = useState(() => defaultPrototypeViewState(rawViewState));
  const [webglFailure, setWebglFailure] = useState("");
  const webglSupported = useMemo(browserSupportsWebGL, []);
  const useCanvasFallback = !webglSupported || Boolean(webglFailure);
  const normalized = useMemo(() => normalizeVirtualPrototype(rawPrototype, architecture, { deriveFallback: false }), [rawPrototype, architecture]);
  const hiddenIds = useMemo(() => new Set(viewState.hiddenPartIds), [viewState.hiddenPartIds]);
  // Camera/orbit updates must not rebuild the entire WebGL scene.  Only
  // placement and visibility overrides change physical prototype geometry.
  const geometryOverrides = useMemo(() => ({
    hiddenPartIds: viewState.hiddenPartIds,
    placementOverrides: viewState.placementOverrides,
  }), [viewState.hiddenPartIds, viewState.placementOverrides]);
  const overriddenPrototype = useMemo(
    () => mergePrototypeWithOverrides(normalized, geometryOverrides),
    [normalized, geometryOverrides],
  );
  const prototype = useMemo(() => ({
    ...overriddenPrototype,
    parts: preparePrototypePartsForRendering(resolvePrototypeHierarchy(overriddenPrototype.parts)),
  }), [overriddenPrototype]);
  const bounds = useMemo(() => prototypeBounds(prototype.parts, prototype.functional_regions), [prototype.parts, prototype.functional_regions]);
  const selectedItem = useMemo(() => prototype.parts.find((part) => part.id === viewState.selectedPartId) || prototype.functional_regions.find((region) => region.id === viewState.selectedPartId) || null, [prototype, viewState.selectedPartId]);
  const sceneProfile = useMemo(() => prototypeSceneProfile(prototype), [prototype]);

  const viewStateRef = useRef(viewState);
  useEffect(() => { viewStateRef.current = viewState; }, [viewState]);

  const notifyParent = useCallback((next, immediate = false) => {
    if (!onViewStateChange) return;
    window.clearTimeout(notifyTimerRef.current);
    const send = () => { lastNotifiedRef.current = next; onViewStateChange(next); };
    if (immediate) send();
    else notifyTimerRef.current = window.setTimeout(send, 110);
  }, [onViewStateChange]);

  const updateView = useCallback((updater, { immediate = false } = {}) => {
    setViewState((current) => {
      const next = typeof updater === "function" ? updater(current) : { ...current, ...updater };
      viewStateRef.current = next;
      notifyParent(next, immediate);
      return next;
    });
  }, [notifyParent]);

  useEffect(() => {
    if (rawViewState === lastNotifiedRef.current || interactingRef.current) return;
    const next = defaultPrototypeViewState(rawViewState);
    viewStateRef.current = next;
    setViewState(next);
  }, [rawViewState]);

  useEffect(() => () => {
    window.clearTimeout(notifyTimerRef.current);
    cancelAnimationFrame(inertiaFrameRef.current);
  }, []);

  const fitView = useCallback(() => {
    updateView((current) => ({
      ...current,
      camera: fittedPrototypeCamera(bounds, current.camera),
    }), { immediate: true });
  }, [bounds, updateView]);

  const resetView = useCallback(() => {
    updateView((current) => ({
      ...current,
      camera: fittedPrototypeCamera(bounds, current.camera, { resetOrientation: true }),
    }), { immediate: true });
  }, [bounds, updateView]);

  const focusScene = useCallback((scene) => {
    if (!sceneProfile) return;
    const focusIds = scene === "ground" ? sceneProfile.groundPartIds : scene === "aircraft" ? sceneProfile.aircraftPartIds : sceneProfile.allPartIds;
    const hiddenIds = scene === "ground" ? sceneProfile.aircraftPartIds : scene === "aircraft" ? sceneProfile.groundPartIds : [];
    const focusSet = new Set(focusIds);
    const focusParts = prototype.parts.filter((part) => focusSet.has(part.id)).map((part) => ({ ...part, visible: true }));
    const focusBounds = prototypeBounds(focusParts, []);
    const extent = Math.max(focusBounds.dimensions.x, focusBounds.dimensions.y, focusBounds.dimensions.z, 160);
    updateView((current) => ({
      ...current,
      activeScene: scene,
      hiddenPartIds: hiddenIds,
      selectedPartId: "",
      camera: {
        ...current.camera,
        distance: clamp(extent * (scene === "aircraft" ? 1.52 : 1.72), 260, 4200),
        target: {
          x: (focusBounds.min.x + focusBounds.max.x) / 2,
          y: (focusBounds.min.y + focusBounds.max.y) / 2,
          z: (focusBounds.min.z + focusBounds.max.z) / 2 + focusBounds.dimensions.z * 0.05,
        },
      },
    }), { immediate: true });
  }, [prototype.parts, sceneProfile, updateView]);

  useEffect(() => {
    if (!command?.id) return;
    if (command.type === "fit") fitView();
    if (command.type === "reset") resetView();
  }, [command, fitView, resetView]);

  const render = useCallback(() => {
    const canvas = canvasRef.current;
    const container = containerRef.current;
    if (!canvas || !container) return;
    const rect = container.getBoundingClientRect();
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const width = Math.max(1, Math.floor(rect.width));
    const height = Math.max(1, Math.floor(rect.height));
    if (canvas.width !== Math.floor(width * dpr) || canvas.height !== Math.floor(height * dpr)) {
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    drawSceneBackground(ctx, width, height);
    const project = createProjector(viewState.camera, width, height);
    if (viewState.showGrid) drawGrid(ctx, project, bounds, width, height);
    const hits = [];
    if (viewState.showRegions) {
      prototype.functional_regions.filter((region) => region.visible !== false).forEach((region) => {
        const screen = drawRegion(ctx, region, project, viewState.selectedPartId === region.id);
        hits.push({ id: region.id, depth: project(region.transform.position).depth, ...screen });
      });
    }
    const drawable = prototype.parts.filter((part) => part.visible !== false).map((part) => ({ part, depth: project(part.transform.position).depth })).sort((a, b) => b.depth - a.depth);
    const partMap = new Map(drawable.map(({ part }) => [part.id, part]));
    if (viewState.showAssemblyLinks) {
      const assemblyLinks = computeAssemblyLinks(drawable.map(({ part }) => part));
      assemblyLinks.forEach((link) => {
        const selected = viewState.selectedPartId && (viewState.selectedPartId === link.sourceId || viewState.selectedPartId === link.targetId);
        drawAssemblyLink(ctx, link, partMap, project, selected);
      });
    }
    drawable.forEach(({ part }) => {
      const selected = viewState.selectedPartId === part.id;
      const screen = isDroneFramePart(part)
        ? drawDroneFramePart(ctx, part, project, selected, prototype.parts)
        : ["cylinder", "capsule", "ring", "cone", "sphere"].includes(part.primitive)
          ? drawCylinderPart(ctx, part, project, selected)
          : drawBoxPart(ctx, part, project, selected);
      hits.push({ id: part.id, depth: project(part.transform.position).depth, ...screen });
      if (viewState.showLabels) {
        const anchor = screen.anchor;
        ctx.save();
        ctx.font = selected ? "600 12px Inter, system-ui" : "500 11px Inter, system-ui";
        const label = part.name.length > 28 ? `${part.name.slice(0, 27)}…` : part.name;
        const tw = ctx.measureText(label).width;
        ctx.fillStyle = selected ? "rgba(5,8,12,.94)" : "rgba(5,8,12,.78)";
        ctx.strokeStyle = selected ? "rgba(255,255,255,.35)" : "rgba(148,163,184,.15)";
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.roundRect(anchor.x - tw / 2 - 6, anchor.y - 25, tw + 12, 20, 6); ctx.fill(); ctx.stroke();
        ctx.fillStyle = selected ? "rgba(255,255,255,.96)" : "rgba(226,232,240,.72)";
        ctx.textAlign = "center"; ctx.fillText(label, anchor.x, anchor.y - 11);
        ctx.restore();
      }
    });
    const cog = prototype.estimates?.estimated_center_of_gravity_mm;
    if (cog) drawCog(ctx, project(cog));
    hitTargetsRef.current = hits.sort((a, b) => a.depth - b.depth);
  }, [bounds, prototype, viewState]);

  useEffect(() => {
    cancelAnimationFrame(frameRef.current);
    frameRef.current = requestAnimationFrame(render);
    return () => cancelAnimationFrame(frameRef.current);
  }, [render, useCanvasFallback]);

  useEffect(() => {
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frameRef.current);
      frameRef.current = requestAnimationFrame(render);
    });
    if (containerRef.current) observer.observe(containerRef.current);
    return () => observer.disconnect();
  }, [render]);

  useEffect(() => {
    if (!prototype.parts.length) return;
    const hasSavedScene = ["aircraft", "ground", "all"].includes(rawViewState?.activeScene);
    if (sceneProfile && !hasSavedScene && !(rawViewState?.hiddenPartIds || []).length) {
      requestAnimationFrame(() => focusScene("aircraft"));
      return;
    }
    if (!rawViewState?.camera) requestAnimationFrame(fitView);
  }, [prototype.parts.length, sceneProfile?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const localPoint = (event) => {
    const rect = canvasRef.current.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  };

  const cameraDistanceLimits = useMemo(() => {
    const extent = Math.max(bounds.dimensions.x, bounds.dimensions.y, bounds.dimensions.z, 160);
    return { min: Math.max(35, extent * 0.12), max: Math.max(1600, extent * 10) };
  }, [bounds]);

  const applyPan = useCallback((dx, dy, scaleMultiplier = 1) => {
    const current = viewStateRef.current;
    const camera = current.camera;
    const scale = currentPanScale(camera.distance, canvasRef.current?.clientHeight || 600) * scaleMultiplier;
    const cy = Math.cos(camera.yaw);
    const sy = Math.sin(camera.yaw);
    updateView((state) => ({
      ...state,
      camera: {
        ...state.camera,
        target: {
          x: state.camera.target.x - dx * scale * cy - dy * scale * sy * 0.35,
          y: state.camera.target.y + dx * scale * sy - dy * scale * cy * 0.35,
          z: state.camera.target.z + dy * scale * 0.82,
        },
      },
    }));
  }, [updateView]);

  const applyOrbit = useCallback((dx, dy) => {
    updateView((current) => ({
      ...current,
      camera: {
        ...current.camera,
        yaw: current.camera.yaw + dx * 0.0085,
        pitch: clamp(current.camera.pitch + dy * 0.0075, -1.42, 1.42),
      },
    }));
  }, [updateView]);

  const startInertia = useCallback((gesture) => {
    cancelAnimationFrame(inertiaFrameRef.current);
    if (!gesture || Math.hypot(gesture.vx || 0, gesture.vy || 0) < 0.08) return;
    let vx = gesture.vx || 0;
    let vy = gesture.vy || 0;
    const mode = gesture.mode;
    const tick = () => {
      vx *= 0.88;
      vy *= 0.88;
      if (Math.hypot(vx, vy) < 0.06 || interactingRef.current) return;
      if (mode === "orbit") applyOrbit(vx, vy);
      else applyPan(vx, vy);
      inertiaFrameRef.current = requestAnimationFrame(tick);
    };
    inertiaFrameRef.current = requestAnimationFrame(tick);
  }, [applyOrbit, applyPan]);

  const pointerCentroid = () => {
    const points = [...pointerMapRef.current.values()];
    if (!points.length) return { x: 0, y: 0 };
    return { x: points.reduce((sum, point) => sum + point.x, 0) / points.length, y: points.reduce((sum, point) => sum + point.y, 0) / points.length };
  };

  const pointerDistance = () => {
    const points = [...pointerMapRef.current.values()];
    return points.length < 2 ? 0 : Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y);
  };

  const onPointerDown = (event) => {
    event.preventDefault();
    event.stopPropagation();
    cancelAnimationFrame(inertiaFrameRef.current);
    const point = localPoint(event);
    pointerMapRef.current.set(event.pointerId, point);
    interactingRef.current = true;
    canvasRef.current.setPointerCapture?.(event.pointerId);
    const selectedMode = viewStateRef.current.interactionMode === "pan" ? "pan" : "orbit";
    const mode = event.button === 1 || event.button === 2 || event.shiftKey ? "pan" : selectedMode;
    dragRef.current = {
      x: point.x, y: point.y, startX: point.x, startY: point.y,
      centroid: pointerCentroid(), distance: pointerDistance(), mode,
      pointerId: event.pointerId, moved: false, vx: 0, vy: 0, lastAt: performance.now(),
    };
  };

  const onPointerMove = (event) => {
    if (!pointerMapRef.current.has(event.pointerId)) return;
    event.preventDefault();
    event.stopPropagation();
    const point = localPoint(event);
    pointerMapRef.current.set(event.pointerId, point);
    const drag = dragRef.current;
    if (!drag) return;
    const now = performance.now();
    const dt = Math.max(8, now - drag.lastAt);
    if (pointerMapRef.current.size >= 2) {
      const centroid = pointerCentroid();
      const distance = pointerDistance();
      const dx = centroid.x - drag.centroid.x;
      const dy = centroid.y - drag.centroid.y;
      applyPan(dx, dy, 0.8);
      if (drag.distance > 0 && distance > 0) {
        const ratio = drag.distance / distance;
        updateView((current) => ({ ...current, camera: { ...current.camera, distance: clamp(current.camera.distance * ratio, cameraDistanceLimits.min, cameraDistanceLimits.max) } }));
      }
      drag.centroid = centroid;
      drag.distance = distance;
      drag.moved = true;
      drag.vx = dx * (16 / dt); drag.vy = dy * (16 / dt); drag.lastAt = now;
      return;
    }
    const dx = point.x - drag.x;
    const dy = point.y - drag.y;
    drag.x = point.x; drag.y = point.y;
    drag.moved = drag.moved || Math.hypot(point.x - drag.startX, point.y - drag.startY) > 5;
    drag.vx = dx * (16 / dt); drag.vy = dy * (16 / dt); drag.lastAt = now;
    if (drag.mode === "orbit") applyOrbit(dx, dy);
    else applyPan(dx, dy);
  };

  const onPointerUp = (event) => {
    event.preventDefault();
    event.stopPropagation();
    const drag = dragRef.current;
    const point = localPoint(event);
    pointerMapRef.current.delete(event.pointerId);
    canvasRef.current.releasePointerCapture?.(event.pointerId);
    if (pointerMapRef.current.size) {
      if (drag) { drag.centroid = pointerCentroid(); drag.distance = pointerDistance(); }
      return;
    }
    dragRef.current = null;
    interactingRef.current = false;
    if (!drag) return;
    if (!drag.moved && Math.hypot(point.x - drag.startX, point.y - drag.startY) <= 5) {
      const hit = hitTargetsRef.current.find((target) => point.x >= target.left && point.x <= target.right && point.y >= target.top && point.y <= target.bottom);
      updateView((current) => ({ ...current, selectedPartId: hit?.id || "" }), { immediate: true });
      return;
    }
    startInertia(drag);
    notifyParent(viewStateRef.current, true);
  };

  const zoomBy = useCallback((factor) => {
    updateView((current) => ({
      ...current,
      camera: {
        ...current.camera,
        distance: clamp(current.camera.distance * factor, cameraDistanceLimits.min, cameraDistanceLimits.max),
      },
    }));
  }, [cameraDistanceLimits, updateView]);

  const onWheel = (event) => {
    event.preventDefault();
    event.stopPropagation();
    const factor = Math.exp(clamp(event.deltaY, -180, 180) * 0.00145);
    zoomBy(factor);
  };

  const onDoubleClick = (event) => {
    event.preventDefault();
    const point = localPoint(event);
    const hit = hitTargetsRef.current.find((target) => point.x >= target.left && point.x <= target.right && point.y >= target.top && point.y <= target.bottom);
    if (!hit) { fitView(); return; }
    const item = prototype.parts.find((part) => part.id === hit.id) || prototype.functional_regions.find((region) => region.id === hit.id);
    if (!item) return;
    const position = item.transform?.position || { x: 0, y: 0, z: 0 };
    const dimensions = item.dimensions || { x: 100, y: 100, z: 100 };
    const extent = Math.max(dimensions.x, dimensions.y, dimensions.z, 60);
    updateView((current) => ({ ...current, selectedPartId: hit.id, camera: { ...current.camera, target: { ...position }, distance: clamp(extent * 4.2, cameraDistanceLimits.min, cameraDistanceLimits.max) } }), { immediate: true });
  };

  const toggleHidden = (partId) => updateView((current) => {
    const hidden = new Set(current.hiddenPartIds);
    if (hidden.has(partId)) hidden.delete(partId); else hidden.add(partId);
    return { ...current, hiddenPartIds: [...hidden] };
  });

  const resetPlacement = (partId) => updateView((current) => {
    const placementOverrides = { ...current.placementOverrides };
    delete placementOverrides[partId];
    return { ...current, placementOverrides };
  });

  const handleWebGLCameraChange = useCallback((camera) => {
    updateView((current) => ({ ...current, camera }), { immediate: true });
  }, [updateView]);
  const handleWebGLSelect = useCallback((partId) => {
    updateView((current) => ({ ...current, selectedPartId: partId || "" }), { immediate: true });
  }, [updateView]);
  const handleWebGLFocus = useCallback((partId, camera) => {
    updateView((current) => ({ ...current, selectedPartId: partId || "", camera }), { immediate: true });
  }, [updateView]);

  if (!prototype.parts.length) {
    if (generationActive) {
      return (
        <section className="virtual-prototype-page is-generating-empty" aria-label="Virtual Prototype workspace">
          <div className="prototype-viewport-shell">
            <div className="prototype-generation-blank-grid" aria-hidden="true" />
          </div>
        </section>
      );
    }
    return (
      <section className="virtual-prototype-empty">
        <Box size={34} />
        <h2>No physical assembly is available yet.</h2>
        <p>Convert the current architecture or open the Virtual Prototype Agent to create a mechanical system representation.</p>
      </section>
    );
  }

  return (
    <section className="virtual-prototype-page">
      <div className="prototype-viewport-shell" ref={containerRef}>
        {useCanvasFallback ? (
          <>
            <canvas
              ref={canvasRef}
              className={`prototype-canvas interaction-${viewState.interactionMode}`}
              onPointerDown={onPointerDown}
              onPointerMove={onPointerMove}
              onPointerUp={onPointerUp}
              onPointerCancel={onPointerUp}
              onWheel={onWheel}
              onDoubleClick={onDoubleClick}
              onContextMenu={(event) => event.preventDefault()}
              aria-label="Interactive constrained assembly fallback"
            />
            <div className="prototype-renderer-fallback-note" role="status">
              Safe renderer active{webglFailure ? ` · ${webglFailure}` : " · WebGL unavailable"}
              {webglSupported ? <button type="button" onClick={() => setWebglFailure("")}>Retry WebGL</button> : null}
            </div>
          </>
        ) : (
          <PrototypeSceneBoundary onError={(error) => setWebglFailure(String(error?.message || "WebGL initialization failed"))}>
            <Suspense fallback={<div className="prototype-webgl-loading">Loading parametric 3D scene…</div>}>
              <PrototypeWebGLScene
                prototype={prototype}
                viewState={viewState}
                bounds={bounds}
                onCameraChange={handleWebGLCameraChange}
                onSelect={handleWebGLSelect}
                onFocus={handleWebGLFocus}
              />
            </Suspense>
          </PrototypeSceneBoundary>
        )}
        <div className="prototype-navigation-controls" aria-label="Virtual Prototype navigation controls">
          <div className="prototype-interaction-modes" role="group" aria-label="Drag behavior">
            <button
              type="button"
              className={viewState.interactionMode === "orbit" ? "active" : ""}
              onClick={() => updateView((current) => ({ ...current, interactionMode: "orbit" }), { immediate: true })}
              aria-pressed={viewState.interactionMode === "orbit"}
              title="Rotate view with left drag"
            >
              <Orbit size={16} /><span>Rotate</span>
            </button>
            <button
              type="button"
              className={viewState.interactionMode === "pan" ? "active" : ""}
              onClick={() => updateView((current) => ({ ...current, interactionMode: "pan" }), { immediate: true })}
              aria-pressed={viewState.interactionMode === "pan"}
              title="Move view with left drag"
            >
              <Move3d size={16} /><span>Move</span>
            </button>
          </div>
          <span className="prototype-controls-divider" />
          <button type="button" onClick={() => zoomBy(1.16)} title="Zoom out" aria-label="Zoom out"><Minus size={16} /></button>
          <button type="button" onClick={() => zoomBy(0.86)} title="Zoom in" aria-label="Zoom in"><Plus size={16} /></button>
          <button type="button" onClick={fitView} title="Fit assembly" aria-label="Fit assembly"><Maximize2 size={16} /></button>
          <button type="button" onClick={resetView} title="Reset view" aria-label="Reset view"><RotateCcw size={16} /></button>
          <button
            type="button"
            className={viewState.camera.projection === "orthographic" ? "active" : ""}
            onClick={() => updateView((current) => ({
              ...current,
              camera: {
                ...current.camera,
                projection: current.camera.projection === "orthographic" ? "perspective" : "orthographic",
              },
            }))}
            title="Toggle orthographic projection"
            aria-label="Toggle orthographic projection"
          ><Focus size={16} /></button>
          <button type="button" className={viewState.showGrid ? "active" : ""} onClick={() => updateView((current) => ({ ...current, showGrid: !current.showGrid }))} title="Toggle grid" aria-label="Toggle grid"><Grid3X3 size={16} /></button>
          <button type="button" className={viewState.showLabels ? "active" : ""} onClick={() => updateView((current) => ({ ...current, showLabels: !current.showLabels }))} title="Toggle labels" aria-label="Toggle labels"><Tag size={16} /></button>
        </div>
        <div className="prototype-help">Rotate or Move · Wheel zoom · Right drag pans · Double-click focuses · Projection toggle for CAD-style views</div>
      </div>
    </section>
  );
}

function currentPanScale(distance, height) {
  return Math.max(0.1, distance / Math.max(250, height) * 0.85);
}
