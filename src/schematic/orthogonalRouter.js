const EPSILON = 0.001;

const snap = (value, gridSize) => Math.round(Number(value || 0) / gridSize) * gridSize;
const pointKey = (point) => `${point.x},${point.y}`;
const stateKey = (point, direction) => `${point.x},${point.y},${direction}`;

function simplify(points) {
  const cleaned = [];
  for (const raw of points || []) {
    if (!raw || !Number.isFinite(raw.x) || !Number.isFinite(raw.y)) continue;
    const point = { x: raw.x, y: raw.y };
    const previous = cleaned[cleaned.length - 1];
    if (previous && previous.x === point.x && previous.y === point.y) continue;
    cleaned.push(point);
  }

  let changed = true;
  while (changed) {
    changed = false;
    for (let index = 1; index < cleaned.length - 1; index += 1) {
      const a = cleaned[index - 1];
      const b = cleaned[index];
      const c = cleaned[index + 1];
      if ((a.x === b.x && b.x === c.x) || (a.y === b.y && b.y === c.y)) {
        cleaned.splice(index, 1);
        changed = true;
        break;
      }
    }
  }
  return cleaned;
}

function rectBounds(rect) {
  const x = Number(rect?.x) || 0;
  const y = Number(rect?.y) || 0;
  const width = Math.max(0, Number(rect?.width) || 0);
  const height = Math.max(0, Number(rect?.height) || 0);
  return { left: x, right: x + width, top: y, bottom: y + height };
}

export function orthogonalSegmentIntersectsRect(a, b, rect) {
  if (!a || !b || !rect) return false;
  const bounds = rectBounds(rect);
  if (a.y === b.y) {
    const left = Math.min(a.x, b.x);
    const right = Math.max(a.x, b.x);
    return (
      a.y > bounds.top + EPSILON &&
      a.y < bounds.bottom - EPSILON &&
      right > bounds.left + EPSILON &&
      left < bounds.right - EPSILON
    );
  }
  if (a.x === b.x) {
    const top = Math.min(a.y, b.y);
    const bottom = Math.max(a.y, b.y);
    return (
      a.x > bounds.left + EPSILON &&
      a.x < bounds.right - EPSILON &&
      bottom > bounds.top + EPSILON &&
      top < bounds.bottom - EPSILON
    );
  }
  return false;
}


/**
 * Route a generated power/ground net-label stub all the way from its exact
 * component pin to the exact symbol terminal. The marker is deliberately
 * placed outside the endpoint component, so a single outward elbow is both
 * the shortest and clearest deterministic route.
 */
export function routeDirectNetLabelStub(start, end) {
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
  const first = { x: start.x, y: start.y };
  const last = { x: end.x, y: end.y };
  if (first.x === last.x || first.y === last.y) return simplify([first, last]);
  return simplify([first, { x: last.x, y: first.y }, last]);
}

/**
 * Route one segment of an ordered series power chain. The layout engine places
 * adjacent series elements in one row with the upstream output facing the
 * downstream input, so the preferred representation is a short direct wire.
 * A single centered dogleg is retained for small vertical offsets.
 */
export function routeSeriesInline(start, end, { startSide = 1, endSide = -1, gridSize = 16 } = {}) {
  if (
    !start || !end ||
    !Number.isFinite(start.x) || !Number.isFinite(start.y) ||
    !Number.isFinite(end.x) || !Number.isFinite(end.y)
  ) return [];
  const first = { x: start.x, y: start.y };
  const last = { x: end.x, y: end.y };
  if (first.x === last.x || first.y === last.y) return simplify([first, last]);

  const safeGrid = Math.max(1, Number(gridSize) || 16);
  const facing = Math.sign(Number(startSide) || 0) > 0 && Math.sign(Number(endSide) || 0) < 0 && first.x < last.x;
  if (facing) {
    const midX = snap((first.x + last.x) / 2, safeGrid);
    return simplify([first, { x: midX, y: first.y }, { x: midX, y: last.y }, last]);
  }
  const midY = snap((first.y + last.y) / 2, safeGrid);
  return simplify([first, { x: first.x, y: midY }, { x: last.x, y: midY }, last]);
}

export function shouldUseGeneratedObstacleRouter(
  trace,
  {
    wireless = false,
    autoRouted = false,
    intersectsObstacles = false,
    intersectsOccupied = false,
  } = {},
) {
  return Boolean(
    !wireless &&
    autoRouted &&
    (intersectsObstacles || intersectsOccupied)
  );
}

export function routeIntersectsObstacles(points, obstacles = []) {
  for (let index = 0; index < (points || []).length - 1; index += 1) {
    const a = points[index];
    const b = points[index + 1];
    if (obstacles.some((rect) => orthogonalSegmentIntersectsRect(a, b, rect))) return true;
  }
  return false;
}

function pointBlocked(point, obstacles, allowedKeys) {
  if (allowedKeys.has(pointKey(point))) return false;
  return obstacles.some((rect) => {
    const bounds = rectBounds(rect);
    return (
      point.x >= bounds.left - EPSILON &&
      point.x <= bounds.right + EPSILON &&
      point.y >= bounds.top - EPSILON &&
      point.y <= bounds.bottom + EPSILON
    );
  });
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
    const tail = this.items.pop();
    if (!this.items.length) return root;
    let index = 0;
    while (true) {
      const left = index * 2 + 1;
      const right = left + 1;
      if (left >= this.items.length) break;
      let child = left;
      if (right < this.items.length && this.items[right].priority < this.items[left].priority) {
        child = right;
      }
      if (this.items[child].priority >= tail.priority) break;
      this.items[index] = this.items[child];
      index = child;
    }
    this.items[index] = tail;
    return root;
  }
}


function reconstruct(cameFrom, terminalKey, stateByKey) {
  const output = [];
  let key = terminalKey;
  while (key) {
    const state = stateByKey.get(key);
    if (!state) break;
    output.push({ x: state.x, y: state.y });
    key = cameFrom.get(key) || null;
  }
  return output.reverse();
}

function uniqueSorted(values) {
  return [...new Set((values || []).filter(Number.isFinite))].sort((a, b) => a - b);
}

function sparseSegmentPenalty(a, b, occupiedSegments, gridSize) {
  let penalty = 0;
  const horizontal = a.y === b.y;
  const vertical = a.x === b.x;
  if (!horizontal && !vertical) return 1000000;

  for (const raw of occupiedSegments || []) {
    const c = raw?.a;
    const d = raw?.b;
    if (!c || !d) continue;
    const otherHorizontal = c.y === d.y;
    const otherVertical = c.x === d.x;

    if (horizontal && otherHorizontal && Math.abs(a.y - c.y) < EPSILON) {
      const overlap = Math.min(Math.max(a.x, b.x), Math.max(c.x, d.x)) -
        Math.max(Math.min(a.x, b.x), Math.min(c.x, d.x));
      // Collinear traces are visually indistinguishable and can falsely look
      // like one electrical net. Treat them as a very expensive soft conflict
      // while still allowing a last-resort route when the diagram is boxed in.
      if (overlap > EPSILON) penalty += 500 + (overlap / gridSize) * 4;
      continue;
    }
    if (vertical && otherVertical && Math.abs(a.x - c.x) < EPSILON) {
      const overlap = Math.min(Math.max(a.y, b.y), Math.max(c.y, d.y)) -
        Math.max(Math.min(a.y, b.y), Math.min(c.y, d.y));
      if (overlap > EPSILON) penalty += 500 + (overlap / gridSize) * 4;
      continue;
    }

    if (horizontal && otherVertical) {
      const hitX = c.x;
      const hitY = a.y;
      if (
        hitX > Math.min(a.x, b.x) + EPSILON &&
        hitX < Math.max(a.x, b.x) - EPSILON &&
        hitY > Math.min(c.y, d.y) + EPSILON &&
        hitY < Math.max(c.y, d.y) - EPSILON
      ) penalty += 18;
      continue;
    }
    if (vertical && otherHorizontal) {
      const hitX = a.x;
      const hitY = c.y;
      if (
        hitY > Math.min(a.y, b.y) + EPSILON &&
        hitY < Math.max(a.y, b.y) - EPSILON &&
        hitX > Math.min(c.x, d.x) + EPSILON &&
        hitX < Math.max(c.x, d.x) - EPSILON
      ) penalty += 18;
    }
  }
  return penalty;
}

function sparseRouteAttempt({
  start,
  end,
  obstacles,
  occupiedSegments,
  gridSize,
  laneSeed,
  maxExpanded = 120000,
}) {
  const bounds = (obstacles || []).map(rectBounds);
  const clearance = gridSize;
  const xValues = [start.x, end.x];
  const yValues = [start.y, end.y];

  for (const rect of bounds) {
    xValues.push(
      snap(rect.left - clearance, gridSize),
      snap(rect.right + clearance, gridSize),
    );
    yValues.push(
      snap(rect.top - clearance, gridSize),
      snap(rect.bottom + clearance, gridSize),
    );
  }

  const geometryMinX = Math.min(start.x, end.x, ...bounds.map((rect) => rect.left));
  const geometryMaxX = Math.max(start.x, end.x, ...bounds.map((rect) => rect.right));
  const geometryMinY = Math.min(start.y, end.y, ...bounds.map((rect) => rect.top));
  const geometryMaxY = Math.max(start.y, end.y, ...bounds.map((rect) => rect.bottom));
  const outerMargin = gridSize * (6 + (Math.abs(Number(laneSeed) || 0) % 4));

  // Existing traces are soft obstacles, but the visibility graph still needs
  // candidate lanes on either side of them. Without these coordinates the
  // router can recognize an overlap yet have no nearby alternative except a
  // very large perimeter detour. Keep this bounded to the local route region
  // so dense schematics stay responsive.
  const occupiedMargin = outerMargin * 2;
  const nearbyOccupied = (occupiedSegments || [])
    .filter((segment) => {
      const a = segment?.a;
      const b = segment?.b;
      if (!a || !b) return false;
      const left = Math.min(a.x, b.x);
      const right = Math.max(a.x, b.x);
      const top = Math.min(a.y, b.y);
      const bottom = Math.max(a.y, b.y);
      return !(
        right < geometryMinX - occupiedMargin ||
        left > geometryMaxX + occupiedMargin ||
        bottom < geometryMinY - occupiedMargin ||
        top > geometryMaxY + occupiedMargin
      );
    })
    .slice(-96);

  for (const segment of nearbyOccupied) {
    const a = segment.a;
    const b = segment.b;
    if (a.x === b.x) {
      xValues.push(
        snap(a.x - clearance, gridSize),
        snap(a.x + clearance, gridSize),
      );
    }
    if (a.y === b.y) {
      yValues.push(
        snap(a.y - clearance, gridSize),
        snap(a.y + clearance, gridSize),
      );
    }
  }

  xValues.push(
    snap(geometryMinX - outerMargin, gridSize),
    snap(geometryMaxX + outerMargin, gridSize),
  );
  yValues.push(
    snap(geometryMinY - outerMargin, gridSize),
    snap(geometryMaxY + outerMargin, gridSize),
  );

  const xs = uniqueSorted(xValues);
  const ys = uniqueSorted(yValues);
  const allowedKeys = new Set([pointKey(start), pointKey(end)]);
  const points = new Map();
  const rows = new Map();
  const columns = new Map();

  for (const y of ys) {
    for (const x of xs) {
      const point = { x, y };
      if (pointBlocked(point, obstacles, allowedKeys)) continue;
      const key = pointKey(point);
      points.set(key, point);
      if (!rows.has(y)) rows.set(y, []);
      if (!columns.has(x)) columns.set(x, []);
      rows.get(y).push(point);
      columns.get(x).push(point);
    }
  }

  if (!points.has(pointKey(start)) || !points.has(pointKey(end))) return null;

  const adjacency = new Map();
  const connect = (a, b, direction) => {
    if ((obstacles || []).some((rect) => orthogonalSegmentIntersectsRect(a, b, rect))) return;
    const aKey = pointKey(a);
    const bKey = pointKey(b);
    const distance = (Math.abs(a.x - b.x) + Math.abs(a.y - b.y)) / gridSize;
    const occupiedPenalty = sparseSegmentPenalty(a, b, occupiedSegments, gridSize);
    if (!adjacency.has(aKey)) adjacency.set(aKey, []);
    if (!adjacency.has(bKey)) adjacency.set(bKey, []);
    adjacency.get(aKey).push({ point: b, direction, distance, occupiedPenalty });
    adjacency.get(bKey).push({ point: a, direction, distance, occupiedPenalty });
  };

  for (const row of rows.values()) {
    row.sort((a, b) => a.x - b.x);
    for (let index = 0; index < row.length - 1; index += 1) {
      connect(row[index], row[index + 1], "H");
    }
  }
  for (const column of columns.values()) {
    column.sort((a, b) => a.y - b.y);
    for (let index = 0; index < column.length - 1; index += 1) {
      connect(column[index], column[index + 1], "V");
    }
  }

  const queue = new MinHeap();
  const score = new Map();
  const cameFrom = new Map();
  const stateByKey = new Map();
  const startStateKey = stateKey(start, "S");
  const heuristic = (point) =>
    (Math.abs(point.x - end.x) + Math.abs(point.y - end.y)) / gridSize;
  const preferredFirstDirection = Math.abs(Number(laneSeed) || 0) % 2 ? "V" : "H";

  score.set(startStateKey, 0);
  stateByKey.set(startStateKey, { ...start, direction: "S" });
  queue.push({ key: startStateKey, priority: heuristic(start) });

  let expanded = 0;

  while (queue.items.length) {
    expanded += 1;
    if (expanded > Math.max(1000, Number(maxExpanded) || 120000)) break;
    const currentItem = queue.pop();
    if (!currentItem) break;
    const current = stateByKey.get(currentItem.key);
    const currentScore = score.get(currentItem.key);
    if (!current || !Number.isFinite(currentScore)) continue;
    if (current.x === end.x && current.y === end.y) {
      return reconstruct(cameFrom, currentItem.key, stateByKey);
    }

    const neighbors = [...(adjacency.get(pointKey(current)) || [])].sort((a, b) => {
      const aPreferred = a.direction === preferredFirstDirection ? 0 : 1;
      const bPreferred = b.direction === preferredFirstDirection ? 0 : 1;
      if (aPreferred !== bPreferred) return aPreferred - bPreferred;
      if (a.direction !== b.direction) return a.direction.localeCompare(b.direction);
      return pointKey(a.point).localeCompare(pointKey(b.point));
    });

    for (const edge of neighbors) {
      const turnCost = current.direction === "S" || current.direction === edge.direction ? 0 : 0.45;
      const laneBias = edge.direction === preferredFirstDirection ? 0 : 0.0001;
      const tentative = currentScore + edge.distance + turnCost + edge.occupiedPenalty + laneBias;
      const nextKey = stateKey(edge.point, edge.direction);
      if (tentative >= (score.get(nextKey) ?? Number.POSITIVE_INFINITY)) continue;
      score.set(nextKey, tentative);
      cameFrom.set(nextKey, currentItem.key);
      stateByKey.set(nextKey, { ...edge.point, direction: edge.direction });
      queue.push({ key: nextKey, priority: tentative + heuristic(edge.point) });
    }
  }
  return null;
}


function routeLength(points) {
  let distance = 0;
  for (let index = 0; index < (points || []).length - 1; index += 1) {
    distance += Math.abs(points[index + 1].x - points[index].x) + Math.abs(points[index + 1].y - points[index].y);
  }
  return distance;
}

function perimeterRouteAttempt({ start, end, obstacles, gridSize, laneSeed, startSide, endSide }) {
  const safeObstacles = (obstacles || []).filter((rect) => rect && Number.isFinite(Number(rect.x)) && Number.isFinite(Number(rect.y)));
  const padding = gridSize * (5 + (Math.abs(Number(laneSeed) || 0) % 4));
  const left = snap(Math.min(start.x, end.x, ...safeObstacles.map((rect) => Number(rect.x))) - padding, gridSize);
  const right = snap(Math.max(start.x, end.x, ...safeObstacles.map((rect) => Number(rect.x) + Number(rect.width || 0))) + padding, gridSize);
  const top = snap(Math.min(start.y, end.y, ...safeObstacles.map((rect) => Number(rect.y))) - padding, gridSize);
  const bottom = snap(Math.max(start.y, end.y, ...safeObstacles.map((rect) => Number(rect.y) + Number(rect.height || 0))) + padding, gridSize);
  const startSides = [Math.sign(startSide) || 1, -(Math.sign(startSide) || 1)];
  const endSides = [Math.sign(endSide) || -1, -(Math.sign(endSide) || -1)];
  const candidates = [];

  for (const startDirection of startSides) {
    for (const endDirection of endSides) {
      const startX = startDirection < 0 ? left : right;
      const endX = endDirection < 0 ? left : right;
      for (const outsideY of [top, bottom]) {
        candidates.push(simplify([
          start,
          { x: startX, y: start.y },
          { x: startX, y: outsideY },
          { x: endX, y: outsideY },
          { x: endX, y: end.y },
          end,
        ]));
      }
    }
  }

  // Vertical exits are useful when a pin faces into a crowded horizontal row.
  for (const outsideY of [top, bottom]) {
    for (const outsideX of [left, right]) {
      candidates.push(simplify([
        start,
        { x: start.x, y: outsideY },
        { x: outsideX, y: outsideY },
        { x: outsideX, y: end.y },
        end,
      ]));
      candidates.push(simplify([
        start,
        { x: outsideX, y: start.y },
        { x: outsideX, y: outsideY },
        { x: end.x, y: outsideY },
        end,
      ]));
    }
  }

  return candidates
    .filter((candidate) => candidate.length >= 2 && !routeIntersectsObstacles(candidate, safeObstacles))
    .sort((a, b) => routeLength(a) - routeLength(b))[0] || [];
}

function normalizeSide(side, start, end, isStart) {
  const numeric = Math.sign(Number(side) || 0);
  if (numeric) return numeric;
  if (start.x === end.x) return isStart ? -1 : 1;
  return isStart ? Math.sign(end.x - start.x) || 1 : Math.sign(start.x - end.x) || -1;
}

/**
 * Deterministic Manhattan router for generated schematic traces.
 * Component keepouts are hard constraints. Existing wires are soft constraints,
 * so the router can cross a wire when necessary but will never route through a
 * non-endpoint component body.
 */
export function routeOrthogonalGrid({
  start,
  end,
  startSide = 0,
  endSide = 0,
  obstacles = [],
  occupiedSegments = [],
  gridSize = 16,
  laneSeed = 0,
  stemCells = 2,
  maxExpanded = 120000,
} = {}) {
  if (!start || !end || !Number.isFinite(start.x) || !Number.isFinite(start.y) || !Number.isFinite(end.x) || !Number.isFinite(end.y)) {
    return [];
  }
  const safeGrid = Math.max(1, Number(gridSize) || 16);
  const snappedStart = { x: snap(start.x, safeGrid), y: snap(start.y, safeGrid) };
  const snappedEnd = { x: snap(end.x, safeGrid), y: snap(end.y, safeGrid) };
  if (snappedStart.x === snappedEnd.x && snappedStart.y === snappedEnd.y) return [snappedStart];

  const resolvedStartSide = normalizeSide(startSide, snappedStart, snappedEnd, true);
  const resolvedEndSide = normalizeSide(endSide, snappedStart, snappedEnd, false);
  const stem = safeGrid * Math.max(1, Number(stemCells) || 2);
  const startStub = { x: snappedStart.x + resolvedStartSide * stem, y: snappedStart.y };
  const endStub = { x: snappedEnd.x + resolvedEndSide * stem, y: snappedEnd.y };
  const normalizedObstacles = (obstacles || []).filter((rect) => rect && Number(rect.width) >= 0 && Number(rect.height) >= 0);

  // A coordinate-compressed visibility graph scales with obstacle count rather
  // than canvas area. The prior cell-by-cell A* could expand hundreds of
  // thousands of states for each wire and freeze the Schematic view.
  const middle = sparseRouteAttempt({
    start: startStub,
    end: endStub,
    obstacles: normalizedObstacles,
    occupiedSegments,
    gridSize: safeGrid,
    laneSeed,
    maxExpanded,
  });
  if (middle?.length) {
    const route = simplify([
      snappedStart,
      startStub,
      ...middle.slice(1, -1),
      endStub,
      snappedEnd,
    ]);
    if (!routeIntersectsObstacles(route, normalizedObstacles)) return route;
  }

  // The sparse graph can be trapped by dense local keepouts. A bounded
  // perimeter fallback guarantees that a valid logical connection is either
  // routed around every component or explicitly suppressed by validation; it
  // never falls back to drawing through a body or ending in empty canvas.
  return perimeterRouteAttempt({
    start: snappedStart,
    end: snappedEnd,
    obstacles: normalizedObstacles,
    gridSize: safeGrid,
    laneSeed,
    startSide: resolvedStartSide,
    endSide: resolvedEndSide,
  });
}
