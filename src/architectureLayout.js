import { classifyConnection } from "./architectureVisuals.js";

export const ARCHITECTURE_LAYOUT = Object.freeze({
  baseNodeWidth: 280,
  maxNodeWidth: 360,
  baseNodeHeight: 142,
  horizontalClearance: 180,
  verticalClearance: 96,
  portGap: 22,
  portPadding: 24,
  portExitLength: 42,
  routeNodeMargin: 26,
  routeCornerRadius: 12,
});

const EPSILON = 0.001;
const ZONE_RANK = Object.freeze({
  power: 0,
  input: 0,
  communication: 1,
  center: 2,
  compute: 2,
  other: 2,
  process: 3,
  output: 4,
  structure: 5,
  dependency: 5,
  support: 6,
});

const CONNECTION_ORDER = Object.freeze({
  high_voltage_power: 0,
  positive_power: 1,
  ground: 2,
  i2c: 3,
  spi: 4,
  uart: 5,
  differential: 6,
  analog: 7,
  digital_control: 8,
  wireless: 9,
  fluid: 10,
  mechanical: 11,
  structural: 12,
  unknown: 13,
});

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function stableText(value) {
  return String(value || "").trim();
}

function stableId(value, fallback = "item") {
  return stableText(value || fallback)
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "") || fallback;
}

function stableCompare(left, right) {
  return stableText(left).localeCompare(stableText(right), "en", {
    numeric: true,
    sensitivity: "base",
  });
}

function uniqueSortedNumbers(values) {
  return Array.from(
    new Set(values.filter(Number.isFinite).map((value) => Math.round(value * 1000) / 1000))
  ).sort((a, b) => a - b);
}

function endpointValue(edge, role, field) {
  const prefix = role === "source" ? "from" : "to";
  const alternate = role === "source" ? "source" : "target";
  const camelField = field.replace(/_([a-z])/g, (_, character) => character.toUpperCase());
  return (
    edge?.[`${prefix}_${field}`] ||
    edge?.[`${prefix}${camelField[0]?.toUpperCase() || ""}${camelField.slice(1)}`] ||
    edge?.[`${alternate}_${field}`] ||
    edge?.[`${alternate}${camelField[0]?.toUpperCase() || ""}${camelField.slice(1)}`] ||
    ""
  );
}

function endpointInterfaceId(edge, role) {
  return stableText(endpointValue(edge, role, "interface_id"));
}

function endpointInterfaceName(edge, role) {
  return stableText(endpointValue(edge, role, "interface"));
}

function endpointPin(edge, role) {
  return stableText(endpointValue(edge, role, "pin"));
}

function portLabel(edge, role) {
  return (
    endpointPin(edge, role) ||
    endpointInterfaceName(edge, role) ||
    endpointInterfaceId(edge, role) ||
    stableText(edge.short_label || edge.wire_label || edge.net_name || edge.label) ||
    (role === "source" ? "OUT" : "IN")
  );
}

function sideForEndpoint(edge, role) {
  const connectionClass = classifyConnection(edge);
  if (edge.from === edge.to) return role === "source" ? "right" : "top";
  if (connectionClass === "ground") return "bottom";
  if (connectionClass === "wireless") return "top";
  if (connectionClass === "structural") return "bottom";
  return role === "source" ? "right" : "left";
}

function portIdentity(edge, role) {
  const nodeId = role === "source" ? edge.from : edge.to;
  const endpoint = endpointInterfaceId(edge, role) || endpointPin(edge, role) || endpointInterfaceName(edge, role) || role;
  return `${stableId(nodeId, "node")}::${role}::${stableId(endpoint, role)}::${stableId(edge.id, "edge")}`;
}

function normalizeEdges(rawEdges) {
  const edges = (Array.isArray(rawEdges) ? rawEdges : [])
    .filter((edge) => edge && typeof edge === "object" && edge.from && edge.to)
    .map((edge, index) => {
      const id = stableText(edge.id) || `${stableId(edge.from, "from")}_${stableId(edge.to, "to")}_${index + 1}`;
      const connectionClass = classifyConnection(edge);
      return {
        ...edge,
        id,
        connection_class: connectionClass,
        semantic_connection_class: connectionClass,
      };
    });

  const groups = new Map();
  edges.forEach((edge) => {
    const key = [edge.from, edge.to].sort(stableCompare).join("::");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(edge);
  });
  for (const group of groups.values()) group.sort((a, b) => stableCompare(a.id, b.id));

  return edges.map((edge) => {
    const key = [edge.from, edge.to].sort(stableCompare).join("::");
    const group = groups.get(key) || [edge];
    return {
      ...edge,
      parallelIndex: group.findIndex((candidate) => candidate.id === edge.id),
      parallelTotal: group.length,
      source_port_id: portIdentity(edge, "source"),
      target_port_id: portIdentity(edge, "target"),
    };
  });
}

function makePortTemplate(edge, role) {
  return {
    id: role === "source" ? edge.source_port_id : edge.target_port_id,
    edge_id: edge.id,
    node_id: role === "source" ? edge.from : edge.to,
    role,
    side: sideForEndpoint(edge, role),
    label: portLabel(edge, role),
    pin: endpointPin(edge, role),
    interface_id: endpointInterfaceId(edge, role),
    interface_name: endpointInterfaceName(edge, role),
    connection_class: edge.connection_class,
  };
}

function comparePorts(left, right) {
  return (
    (CONNECTION_ORDER[left.connection_class] ?? 99) - (CONNECTION_ORDER[right.connection_class] ?? 99) ||
    stableCompare(left.interface_id || left.pin || left.label, right.interface_id || right.pin || right.label) ||
    stableCompare(left.edge_id, right.edge_id) ||
    stableCompare(left.role, right.role)
  );
}

function estimateDimensions(node, ports) {
  const longestText = Math.max(
    stableText(node.label).length,
    stableText(node.exact_part).length,
    stableText(node.part_id).length,
    stableText(node.role).length,
    18
  );
  const width = clamp(
    ARCHITECTURE_LAYOUT.baseNodeWidth + Math.max(0, longestText - 28) * 3.1,
    ARCHITECTURE_LAYOUT.baseNodeWidth,
    ARCHITECTURE_LAYOUT.maxNodeWidth
  );
  const sideCounts = { left: 0, right: 0, top: 0, bottom: 0 };
  ports.forEach((port) => {
    sideCounts[port.side] = (sideCounts[port.side] || 0) + 1;
  });
  const verticalPorts = Math.max(sideCounts.left, sideCounts.right);
  const height = Math.max(
    ARCHITECTURE_LAYOUT.baseNodeHeight + (stableText(node.role).length > 72 ? 20 : 0),
    ARCHITECTURE_LAYOUT.portPadding * 2 + verticalPorts * ARCHITECTURE_LAYOUT.portGap
  );
  return { width: Math.round(width), height: Math.round(height) };
}

function prepareGraph(rawNodes, rawEdges) {
  const edges = normalizeEdges(rawEdges);
  const portsByNode = new Map();
  (Array.isArray(rawNodes) ? rawNodes : []).forEach((node) => portsByNode.set(node.id, []));
  edges.forEach((edge) => {
    if (portsByNode.has(edge.from)) portsByNode.get(edge.from).push(makePortTemplate(edge, "source"));
    if (portsByNode.has(edge.to)) portsByNode.get(edge.to).push(makePortTemplate(edge, "target"));
  });

  const nodes = (Array.isArray(rawNodes) ? rawNodes : []).map((node) => {
    const portTemplates = (portsByNode.get(node.id) || []).sort(comparePorts);
    const dimensions = estimateDimensions(node, portTemplates);
    return {
      ...node,
      layout_width: dimensions.width,
      layout_height: dimensions.height,
      port_templates: portTemplates,
    };
  });
  return { nodes, edges };
}

export function getArchitectureNodeDimensions(node) {
  return {
    width: Number(node?.layout_width || node?.width) || ARCHITECTURE_LAYOUT.baseNodeWidth,
    height: Number(node?.layout_height || node?.height) || ARCHITECTURE_LAYOUT.baseNodeHeight,
  };
}

function nodeZone(node) {
  return stableText(node.layout_zone || node.visual_kind || node.layer || "other").toLowerCase();
}

function sameZoneDepth(nodes, edges) {
  const nodeById = new Map(nodes.map((node) => [node.id, node]));
  const incoming = new Map(nodes.map((node) => [node.id, 0]));
  const outgoing = new Map(nodes.map((node) => [node.id, []]));
  const depth = new Map(nodes.map((node) => [node.id, 0]));

  edges
    .slice()
    .sort((a, b) => stableCompare(a.id, b.id))
    .forEach((edge) => {
      const source = nodeById.get(edge.from);
      const target = nodeById.get(edge.to);
      if (!source || !target || source.id === target.id || nodeZone(source) !== nodeZone(target)) return;
      outgoing.get(source.id).push(target.id);
      incoming.set(target.id, (incoming.get(target.id) || 0) + 1);
    });

  const queue = nodes
    .filter((node) => (incoming.get(node.id) || 0) === 0)
    .map((node) => node.id)
    .sort(stableCompare);
  while (queue.length) {
    const id = queue.shift();
    const targets = (outgoing.get(id) || []).slice().sort(stableCompare);
    targets.forEach((targetId) => {
      depth.set(targetId, Math.max(depth.get(targetId) || 0, (depth.get(id) || 0) + 1));
      incoming.set(targetId, (incoming.get(targetId) || 0) - 1);
      if (incoming.get(targetId) === 0) {
        queue.push(targetId);
        queue.sort(stableCompare);
      }
    });
  }
  nodes.forEach((node) => {
    const explicit = Number(node.power_stage_order);
    if (Number.isFinite(explicit)) depth.set(node.id, clamp(Math.round(explicit), 0, 5));
  });
  return depth;
}

function assignLayers(nodes, edges) {
  const depth = sameZoneDepth(nodes, edges);
  const ranks = new Map();
  nodes.forEach((node) => {
    const zone = nodeZone(node);
    ranks.set(node.id, (ZONE_RANK[zone] ?? ZONE_RANK.other) + clamp(depth.get(node.id) || 0, 0, 5));
  });
  const mainRanks = nodes
    .filter((node) => !["support", "dependency"].includes(nodeZone(node)))
    .map((node) => ranks.get(node.id));
  const lastMainRank = mainRanks.length ? Math.max(...mainRanks) : 4;
  nodes.forEach((node) => {
    if (["support", "dependency"].includes(nodeZone(node))) ranks.set(node.id, lastMainRank + 1);
  });
  return ranks;
}

function minimizeLayerCrossings(layers, ranks, edges) {
  const neighbors = new Map();
  for (const edge of edges) {
    if (!neighbors.has(edge.from)) neighbors.set(edge.from, []);
    if (!neighbors.has(edge.to)) neighbors.set(edge.to, []);
    neighbors.get(edge.from).push(edge.to);
    neighbors.get(edge.to).push(edge.from);
  }
  const layerKeys = Array.from(layers.keys()).sort((a, b) => a - b);
  const sweep = (keys) => {
    const order = new Map();
    layers.forEach((items) => items.forEach((node, index) => order.set(node.id, index)));
    keys.forEach((rank) => {
      layers.get(rank).sort((left, right) => {
        const score = (node) => {
          const relevant = (neighbors.get(node.id) || []).filter((id) => ranks.get(id) !== rank);
          if (!relevant.length) return Number.POSITIVE_INFINITY;
          return relevant.reduce((sum, id) => sum + (order.get(id) || 0), 0) / relevant.length;
        };
        const leftScore = score(left);
        const rightScore = score(right);
        if (Number.isFinite(leftScore) || Number.isFinite(rightScore)) {
          if (leftScore !== rightScore) return leftScore - rightScore;
        }
        return stableCompare(left.label || left.id, right.label || right.id);
      });
    });
  };
  sweep(layerKeys);
  sweep(layerKeys.slice().reverse());
}

function positionNodes(nodes, edges) {
  const ranks = assignLayers(nodes, edges);
  const layers = new Map();
  nodes.forEach((node) => {
    const rank = ranks.get(node.id);
    if (!layers.has(rank)) layers.set(rank, []);
    layers.get(rank).push(node);
  });
  layers.forEach((items) => items.sort((a, b) => stableCompare(a.label || a.id, b.label || b.id)));
  minimizeLayerCrossings(layers, ranks, edges);

  const degree = new Map(nodes.map((node) => [node.id, 0]));
  edges.forEach((edge) => {
    degree.set(edge.from, (degree.get(edge.from) || 0) + 1);
    degree.set(edge.to, (degree.get(edge.to) || 0) + 1);
  });
  const layerKeys = Array.from(layers.keys()).sort((a, b) => a - b);
  const layerWidths = new Map(
    layerKeys.map((rank) => [rank, Math.max(...layers.get(rank).map((node) => getArchitectureNodeDimensions(node).width))])
  );
  const layerX = new Map();
  layerKeys.forEach((rank, index) => {
    if (index === 0) {
      layerX.set(rank, 0);
      return;
    }
    const previousRank = layerKeys[index - 1];
    layerX.set(
      rank,
      layerX.get(previousRank) +
        layerWidths.get(previousRank) / 2 +
        ARCHITECTURE_LAYOUT.horizontalClearance +
        layerWidths.get(rank) / 2
    );
  });

  layers.forEach((items, rank) => {
    let cursor = 0;
    items.forEach((node, index) => {
      const size = getArchitectureNodeDimensions(node);
      if (index === 0) {
        node.y = size.height / 2;
      } else {
        const previous = items[index - 1];
        const previousSize = getArchitectureNodeDimensions(previous);
        const degreeGap = Math.min(58, ((degree.get(previous.id) || 0) + (degree.get(node.id) || 0)) * 3);
        node.y = cursor + previousSize.height / 2 + ARCHITECTURE_LAYOUT.verticalClearance + degreeGap + size.height / 2;
      }
      cursor = node.y;
      node.x = layerX.get(rank);
      node.layout_rank = rank;
    });
    const top = Math.min(...items.map((node) => node.y - getArchitectureNodeDimensions(node).height / 2));
    const bottom = Math.max(...items.map((node) => node.y + getArchitectureNodeDimensions(node).height / 2));
    const center = (top + bottom) / 2;
    items.forEach((node) => {
      node.y -= center;
      if (["support", "dependency"].includes(nodeZone(node))) node.y += 360;
    });
  });

  const coordinator = nodes.find((node) => node.is_coordinator) || nodes.find((node) => nodeZone(node) === "center");
  const xOffset = coordinator ? coordinator.x : (Math.min(...nodes.map((node) => node.x)) + Math.max(...nodes.map((node) => node.x))) / 2;
  const yOffset = coordinator ? coordinator.y : 0;
  nodes.forEach((node) => {
    node.x = Math.round(node.x - xOffset);
    node.y = Math.round(node.y - yOffset);
  });
  return nodes;
}

function portPoint(node, port, index, total) {
  const { width, height } = getArchitectureNodeDimensions(node);
  const available = Math.max(
    0,
    (port.side === "left" || port.side === "right" ? height : width) - ARCHITECTURE_LAYOUT.portPadding * 2
  );
  const offset = total <= 1 ? 0 : -available / 2 + (available * index) / (total - 1);
  if (port.side === "left") return { x: node.x - width / 2, y: node.y + offset };
  if (port.side === "right") return { x: node.x + width / 2, y: node.y + offset };
  if (port.side === "top") return { x: node.x + offset, y: node.y - height / 2 };
  return { x: node.x + offset, y: node.y + height / 2 };
}

function positionPorts(nodes) {
  return nodes.map((node) => {
    const bySide = { left: [], right: [], top: [], bottom: [] };
    (node.port_templates || []).forEach((port) => bySide[port.side].push(port));
    Object.values(bySide).forEach((ports) => ports.sort(comparePorts));
    const ports = Object.entries(bySide).flatMap(([side, sidePorts]) =>
      sidePorts.map((port, index) => ({
        ...port,
        side,
        ...portPoint(node, { ...port, side }, index, sidePorts.length),
      }))
    );
    return { ...node, ports };
  });
}

function sideNormal(side) {
  if (side === "left") return { x: -1, y: 0 };
  if (side === "right") return { x: 1, y: 0 };
  if (side === "top") return { x: 0, y: -1 };
  return { x: 0, y: 1 };
}

function samePoint(left, right) {
  return Math.abs(left.x - right.x) < EPSILON && Math.abs(left.y - right.y) < EPSILON;
}

export function normalizeRoutePoints(points) {
  const compact = [];
  (Array.isArray(points) ? points : []).forEach((point) => {
    if (!point || !Number.isFinite(point.x) || !Number.isFinite(point.y)) return;
    const normalized = { x: Math.round(point.x * 1000) / 1000, y: Math.round(point.y * 1000) / 1000 };
    if (!compact.length || !samePoint(compact[compact.length - 1], normalized)) compact.push(normalized);
  });
  let index = 1;
  while (index < compact.length - 1) {
    const before = compact[index - 1];
    const current = compact[index];
    const after = compact[index + 1];
    const collinearX = Math.abs(before.x - current.x) < EPSILON && Math.abs(current.x - after.x) < EPSILON;
    const collinearY = Math.abs(before.y - current.y) < EPSILON && Math.abs(current.y - after.y) < EPSILON;
    if (collinearX || collinearY) compact.splice(index, 1);
    else index += 1;
  }
  return compact;
}

function nodeRect(node, margin = 0) {
  const { width, height } = getArchitectureNodeDimensions(node);
  return {
    x: node.x - width / 2 - margin,
    y: node.y - height / 2 - margin,
    width: width + margin * 2,
    height: height + margin * 2,
    node_id: node.id,
  };
}

function pointInsideRect(point, rect) {
  return (
    point.x > rect.x + EPSILON &&
    point.x < rect.x + rect.width - EPSILON &&
    point.y > rect.y + EPSILON &&
    point.y < rect.y + rect.height - EPSILON
  );
}

function segmentOrientation(a, b) {
  if (Math.abs(a.y - b.y) < EPSILON) return "horizontal";
  if (Math.abs(a.x - b.x) < EPSILON) return "vertical";
  return "diagonal";
}

function segmentIntersectsRectInterior(a, b, rect) {
  const orientation = segmentOrientation(a, b);
  if (orientation === "horizontal") {
    if (a.y <= rect.y + EPSILON || a.y >= rect.y + rect.height - EPSILON) return false;
    return Math.max(Math.min(a.x, b.x), rect.x) < Math.min(Math.max(a.x, b.x), rect.x + rect.width) - EPSILON;
  }
  if (orientation === "vertical") {
    if (a.x <= rect.x + EPSILON || a.x >= rect.x + rect.width - EPSILON) return false;
    return Math.max(Math.min(a.y, b.y), rect.y) < Math.min(Math.max(a.y, b.y), rect.y + rect.height) - EPSILON;
  }
  return true;
}

function segmentClear(a, b, obstacles) {
  return !obstacles.some((rect) => segmentIntersectsRectInterior(a, b, rect));
}

function routeSegments(points) {
  const segments = [];
  for (let index = 0; index < points.length - 1; index += 1) {
    const a = points[index];
    const b = points[index + 1];
    const orientation = segmentOrientation(a, b);
    if (orientation === "diagonal" || samePoint(a, b)) continue;
    segments.push({ a, b, orientation });
  }
  return segments;
}

function overlapLength(left, right) {
  if (left.orientation !== right.orientation) return 0;
  if (left.orientation === "horizontal" && Math.abs(left.a.y - right.a.y) < EPSILON) {
    return Math.max(0, Math.min(Math.max(left.a.x, left.b.x), Math.max(right.a.x, right.b.x)) - Math.max(Math.min(left.a.x, left.b.x), Math.min(right.a.x, right.b.x)));
  }
  if (left.orientation === "vertical" && Math.abs(left.a.x - right.a.x) < EPSILON) {
    return Math.max(0, Math.min(Math.max(left.a.y, left.b.y), Math.max(right.a.y, right.b.y)) - Math.max(Math.min(left.a.y, left.b.y), Math.min(right.a.y, right.b.y)));
  }
  return 0;
}

function segmentsCross(left, right) {
  if (left.orientation === right.orientation) return false;
  const horizontal = left.orientation === "horizontal" ? left : right;
  const vertical = left.orientation === "vertical" ? left : right;
  const minX = Math.min(horizontal.a.x, horizontal.b.x);
  const maxX = Math.max(horizontal.a.x, horizontal.b.x);
  const minY = Math.min(vertical.a.y, vertical.b.y);
  const maxY = Math.max(vertical.a.y, vertical.b.y);
  return vertical.a.x > minX + EPSILON && vertical.a.x < maxX - EPSILON && horizontal.a.y > minY + EPSILON && horizontal.a.y < maxY - EPSILON;
}

function routePenalty(a, b, occupied, netKey) {
  const candidate = { a, b, orientation: segmentOrientation(a, b) };
  let penalty = 0;
  occupied.forEach((entry) => {
    if (entry.netKey && netKey && entry.netKey === netKey) return;
    const overlap = overlapLength(candidate, entry);
    if (overlap > EPSILON) penalty += 520 + overlap * 2;
    else if (segmentsCross(candidate, entry)) penalty += 84;
  });
  return penalty;
}

/**
 * Deterministic last-resort Manhattan route. The normal grid search should
 * find a clear corridor, but unusually dense inputs must never degrade to a
 * diagonal segment.
 */
export function orthogonalFallbackRoute(start, end, obstacles = [], outerPadding = 100) {
  if (
    !start ||
    !end ||
    !Number.isFinite(start.x) ||
    !Number.isFinite(start.y) ||
    !Number.isFinite(end.x) ||
    !Number.isFinite(end.y)
  ) {
    return [];
  }

  const safeObstacles = Array.isArray(obstacles) ? obstacles : [];
  const left = Math.min(start.x, end.x, ...safeObstacles.map((rect) => rect.x)) - outerPadding;
  const right = Math.max(start.x, end.x, ...safeObstacles.map((rect) => rect.x + rect.width)) + outerPadding;
  const top = Math.min(start.y, end.y, ...safeObstacles.map((rect) => rect.y)) - outerPadding;
  const bottom = Math.max(start.y, end.y, ...safeObstacles.map((rect) => rect.y + rect.height)) + outerPadding;
  const candidates = [];
  const addCandidate = (points) => {
    const route = normalizeRoutePoints(points);
    if (route.length < 2) return;
    if (routeSegments(route).every((segment) => segment.orientation !== "diagonal")) {
      candidates.push(route);
    }
  };

  if (Math.abs(start.x - end.x) < EPSILON || Math.abs(start.y - end.y) < EPSILON) {
    addCandidate([start, end]);
  }
  addCandidate([start, { x: end.x, y: start.y }, end]);
  addCandidate([start, { x: start.x, y: end.y }, end]);
  [left, right].forEach((x) => {
    addCandidate([start, { x, y: start.y }, { x, y: end.y }, end]);
  });
  [top, bottom].forEach((y) => {
    addCandidate([start, { x: start.x, y }, { x: end.x, y }, end]);
  });
  [left, right].forEach((x) => {
    [top, bottom].forEach((y) => {
      addCandidate([start, { x: start.x, y }, { x, y }, { x, y: end.y }, end]);
      addCandidate([start, { x, y: start.y }, { x, y }, { x: end.x, y }, end]);
    });
  });

  const scored = candidates.map((route) => {
    const segments = routeSegments(route);
    const obstacleHits = segments.reduce(
      (total, segment) =>
        total + safeObstacles.filter((rect) =>
          segmentIntersectsRectInterior(segment.a, segment.b, rect)
        ).length,
      0
    );
    const length = segments.reduce(
      (total, segment) =>
        total + Math.abs(segment.a.x - segment.b.x) + Math.abs(segment.a.y - segment.b.y),
      0
    );
    return {
      route,
      obstacleHits,
      length,
      bends: Math.max(0, segments.length - 1),
      key: route.map((point) => `${point.x},${point.y}`).join(";"),
    };
  });
  scored.sort(
    (leftScore, rightScore) =>
      leftScore.obstacleHits - rightScore.obstacleHits ||
      leftScore.length - rightScore.length ||
      leftScore.bends - rightScore.bends ||
      stableCompare(leftScore.key, rightScore.key)
  );
  return scored[0]?.route || [start, { x: end.x, y: start.y }, end];
}

class MinHeap {
  constructor() {
    this.items = [];
  }

  push(item) {
    this.items.push(item);
    let index = this.items.length - 1;
    while (index > 0) {
      const parent = Math.floor((index - 1) / 2);
      if (this.items[parent].priority <= item.priority) break;
      this.items[index] = this.items[parent];
      index = parent;
    }
    this.items[index] = item;
  }

  pop() {
    if (!this.items.length) return null;
    const root = this.items[0];
    const last = this.items.pop();
    if (this.items.length && last) {
      let index = 0;
      while (true) {
        const left = index * 2 + 1;
        const right = left + 1;
        if (left >= this.items.length) break;
        const child = right < this.items.length && this.items[right].priority < this.items[left].priority ? right : left;
        if (this.items[child].priority >= last.priority) break;
        this.items[index] = this.items[child];
        index = child;
      }
      this.items[index] = last;
    }
    return root;
  }

  get size() {
    return this.items.length;
  }
}

function netKey(edge) {
  return stableText(edge.net_id || edge.bus_id || edge.net_name || edge.wire_label || edge.short_label).toLowerCase();
}

function findOrthogonalPath(start, end, obstacles, occupied, edge) {
  const outerPadding = 100 + (edge.parallelIndex || 0) * 18;
  const left =
    Math.min(start.x, end.x, ...obstacles.map((rect) => rect.x)) -
    outerPadding;
  const right =
    Math.max(
      start.x,
      end.x,
      ...obstacles.map((rect) => rect.x + rect.width),
    ) + outerPadding;
  const top =
    Math.min(start.y, end.y, ...obstacles.map((rect) => rect.y)) -
    outerPadding;
  const bottom =
    Math.max(
      start.y,
      end.y,
      ...obstacles.map((rect) => rect.y + rect.height),
    ) + outerPadding;

  const xs = uniqueSortedNumbers([
    start.x,
    end.x,
    (start.x + end.x) / 2,
    left,
    right,
    ...obstacles.flatMap((rect) => [rect.x, rect.x + rect.width]),
  ]);

  const ys = uniqueSortedNumbers([
    start.y,
    end.y,
    (start.y + end.y) / 2,
    top,
    bottom,
    ...obstacles.flatMap((rect) => [rect.y, rect.y + rect.height]),
  ]);

  const xIndex = new Map(xs.map((value, index) => [value, index]));
  const yIndex = new Map(ys.map((value, index) => [value, index]));

  const startIndex = {
    x: xIndex.get(start.x),
    y: yIndex.get(start.y),
  };

  const endIndex = {
    x: xIndex.get(end.x),
    y: yIndex.get(end.y),
  };

  const key = (x, y, direction) => `${x}:${y}:${direction}`;
  const heap = new MinHeap();
  const startKey = key(startIndex.x, startIndex.y, 0);
  const distance = new Map([[startKey, 0]]);
  const parent = new Map();

  heap.push({
    x: startIndex.x,
    y: startIndex.y,
    direction: 0,
    distance: 0,
    priority: 0,
    stateKey: startKey,
  });

  let finalKey = null;
  const candidateNet = netKey(edge);

  // Prevent dense connection graphs from freezing the browser.
  const maxExpansions = Math.max(256, xs.length * ys.length * 16);
  let expansions = 0;

  while (heap.size) {
    const current = heap.pop();
    const currentDistance = distance.get(current.stateKey);

    if (currentDistance == null) continue;

    // Ignore old heap entries that were replaced by a shorter route.
    if (current.distance > currentDistance + EPSILON) continue;

    expansions += 1;

    // Fall back to a simple route instead of locking the UI.
    if (expansions > maxExpansions) {
      return orthogonalFallbackRoute(
        start,
        end,
        obstacles,
        outerPadding,
      );
    }

    if (
      current.x === endIndex.x &&
      current.y === endIndex.y
    ) {
      finalKey = current.stateKey;
      break;
    }

    const moves = [
      [current.x - 1, current.y, 1],
      [current.x + 1, current.y, 1],
      [current.x, current.y - 1, 2],
      [current.x, current.y + 1, 2],
    ];

    for (const [nextX, nextY, direction] of moves) {
      if (
        nextX < 0 ||
        nextY < 0 ||
        nextX >= xs.length ||
        nextY >= ys.length
      ) {
        continue;
      }

      const a = {
        x: xs[current.x],
        y: ys[current.y],
      };

      const b = {
        x: xs[nextX],
        y: ys[nextY],
      };

      if (
        obstacles.some((rect) => pointInsideRect(b, rect)) ||
        !segmentClear(a, b, obstacles)
      ) {
        continue;
      }

      const length =
        Math.abs(a.x - b.x) + Math.abs(a.y - b.y);

      const bend =
        current.direction &&
        current.direction !== direction
          ? 34
          : 0;

      const nextDistance =
        currentDistance +
        length +
        bend +
        routePenalty(a, b, occupied, candidateNet);

      const nextKey = key(nextX, nextY, direction);

      if (
        nextDistance >=
        (distance.get(nextKey) ??
          Number.POSITIVE_INFINITY) -
          EPSILON
      ) {
        continue;
      }

      distance.set(nextKey, nextDistance);
      parent.set(nextKey, current.stateKey);

      const heuristic =
        Math.abs(xs[nextX] - end.x) +
        Math.abs(ys[nextY] - end.y);

      heap.push({
        x: nextX,
        y: nextY,
        direction,
        distance: nextDistance,
        priority: nextDistance + heuristic,
        stateKey: nextKey,
      });
    }
  }

  if (!finalKey) {
    return orthogonalFallbackRoute(
      start,
      end,
      obstacles,
      outerPadding,
    );
  }

  const reversed = [];
  let cursor = finalKey;

  while (cursor) {
    const [x, y] = cursor.split(":").map(Number);

    reversed.push({
      x: xs[x],
      y: ys[y],
    });

    if (cursor === startKey) break;

    cursor = parent.get(cursor);
  }

  return normalizeRoutePoints(reversed.reverse());
}

function routePreparedGraph(nodes, edges) {
  const nodeById = new Map(nodes.map((node) => [node.id, node]));
  const portById = new Map();
  nodes.forEach((node) => (node.ports || []).forEach((port) => portById.set(port.id, port)));
  const obstacles = nodes.map((node) => nodeRect(node, ARCHITECTURE_LAYOUT.routeNodeMargin));
  const occupied = [];
  const routedById = new Map();

  edges
    .slice()
    .sort((a, b) => stableCompare(a.id, b.id))
    .forEach((edge) => {
      const sourcePort = portById.get(edge.source_port_id);
      const targetPort = portById.get(edge.target_port_id);
      if (!sourcePort || !targetPort || !nodeById.has(edge.from) || !nodeById.has(edge.to)) {
        routedById.set(edge.id, edge);
        return;
      }
      const sourceNormal = sideNormal(sourcePort.side);
      const targetNormal = sideNormal(targetPort.side);
      const sourceExit = {
        x: sourcePort.x + sourceNormal.x * ARCHITECTURE_LAYOUT.portExitLength,
        y: sourcePort.y + sourceNormal.y * ARCHITECTURE_LAYOUT.portExitLength,
      };
      const targetExit = {
        x: targetPort.x + targetNormal.x * ARCHITECTURE_LAYOUT.portExitLength,
        y: targetPort.y + targetNormal.y * ARCHITECTURE_LAYOUT.portExitLength,
      };
      const middle = findOrthogonalPath(sourceExit, targetExit, obstacles, occupied, edge);
      const routePoints = normalizeRoutePoints([sourcePort, sourceExit, ...middle, targetExit, targetPort]);
      const routed = {
        ...edge,
        source_port: { ...sourcePort },
        target_port: { ...targetPort },
        route_points: routePoints,
      };
      routedById.set(edge.id, routed);
      occupied.push(
        ...routeSegments(routePoints).map((segment) => ({ ...segment, netKey: netKey(edge), edgeId: edge.id }))
      );
    });

  return edges.map((edge) => routedById.get(edge.id) || edge);
}

/** Recompute exact ports and routes while preserving the caller's node positions. */
export function routeArchitectureEdges(rawNodes, rawEdges) {
  const prepared = prepareGraph(rawNodes, rawEdges);
  const sourceById = new Map(rawNodes.map((node) => [node.id, node]));
  const positioned = prepared.nodes.map((node) => ({
    ...node,
    x: Number(sourceById.get(node.id)?.x) || 0,
    y: Number(sourceById.get(node.id)?.y) || 0,
  }));
  const nodes = positionPorts(positioned);
  return { nodes, edges: routePreparedGraph(nodes, prepared.edges) };
}

/** Deterministic layered placement followed by exact port-based orthogonal routing. */
export function layoutArchitectureGraph(rawNodes, rawEdges) {
  if (!Array.isArray(rawNodes) || rawNodes.length === 0) return { nodes: [], edges: [] };
  const prepared = prepareGraph(rawNodes, rawEdges);
  const placed = positionNodes(prepared.nodes, prepared.edges);
  const nodes = positionPorts(placed);
  return { nodes, edges: routePreparedGraph(nodes, prepared.edges) };
}

export function routeIntersectsNode(routePoints, node, margin = 0) {
  const rect = nodeRect(node, margin);
  return routeSegments(routePoints || []).some((segment) => segmentIntersectsRectInterior(segment.a, segment.b, rect));
}

export function routeEndpointMatchesPort(edge, role) {
  const route = edge?.route_points || [];
  const endpoint = role === "source" ? route[0] : route[route.length - 1];
  const port = role === "source" ? edge?.source_port : edge?.target_port;
  return Boolean(endpoint && port && samePoint(endpoint, port));
}

export function pointsToRoundedPath(points, radius = ARCHITECTURE_LAYOUT.routeCornerRadius) {
  const route = normalizeRoutePoints(points);
  if (!route.length) return "";
  if (route.length === 1) return `M ${route[0].x} ${route[0].y}`;
  let path = `M ${route[0].x} ${route[0].y}`;
  for (let index = 1; index < route.length - 1; index += 1) {
    const previous = route[index - 1];
    const current = route[index];
    const next = route[index + 1];
    const incomingLength = Math.abs(current.x - previous.x) + Math.abs(current.y - previous.y);
    const outgoingLength = Math.abs(next.x - current.x) + Math.abs(next.y - current.y);
    const corner = Math.min(radius, incomingLength / 2, outgoingLength / 2);
    const before = {
      x: current.x + Math.sign(previous.x - current.x) * corner,
      y: current.y + Math.sign(previous.y - current.y) * corner,
    };
    const after = {
      x: current.x + Math.sign(next.x - current.x) * corner,
      y: current.y + Math.sign(next.y - current.y) * corner,
    };
    path += ` L ${before.x} ${before.y} Q ${current.x} ${current.y} ${after.x} ${after.y}`;
  }
  const last = route[route.length - 1];
  return `${path} L ${last.x} ${last.y}`;
}
