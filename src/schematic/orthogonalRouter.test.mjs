import test from "node:test";
import assert from "node:assert/strict";
import {
  routeDirectNetLabelStub,
  routeIntersectsObstacles,
  routeOrthogonalGrid,
  routeSeriesInline,
  shouldUseGeneratedObstacleRouter,
} from "./orthogonalRouter.js";

const isOrthogonal = (points) => points.every((point, index) => {
  if (!index) return true;
  const previous = points[index - 1];
  return previous.x === point.x || previous.y === point.y;
});

test("routes around an unrelated component keepout", () => {
  const obstacles = [{ x: 64, y: -48, width: 96, height: 96 }];
  const route = routeOrthogonalGrid({
    start: { x: 0, y: 0 },
    end: { x: 224, y: 0 },
    startSide: 1,
    endSide: -1,
    obstacles,
    gridSize: 16,
  });
  assert.ok(route.length >= 4);
  assert.ok(isOrthogonal(route));
  assert.equal(routeIntersectsObstacles(route, obstacles), false);
});

test("keeps source and destination component bodies as hard obstacles", () => {
  const sourceBody = { id: "source", x: -96, y: -64, width: 96, height: 128 };
  const middleBody = { id: "middle", x: 80, y: -48, width: 96, height: 96 };
  const targetBody = { id: "target", x: 256, y: -64, width: 96, height: 128 };
  const obstacles = [sourceBody, middleBody, targetBody];
  const route = routeOrthogonalGrid({
    start: { x: 0, y: 0 },
    end: { x: 256, y: 0 },
    startSide: 1,
    endSide: -1,
    obstacles,
    gridSize: 16,
  });
  assert.ok(route.length >= 4);
  assert.deepEqual(route[0], { x: 0, y: 0 });
  assert.deepEqual(route.at(-1), { x: 256, y: 0 });
  assert.equal(routeIntersectsObstacles(route, obstacles), false);
});

test("escapes a dense vertical component stack instead of cutting through it", () => {
  const obstacles = Array.from({ length: 5 }, (_, index) => ({
    x: 128,
    y: -240 + index * 96,
    width: 128,
    height: 72,
  }));
  const route = routeOrthogonalGrid({
    start: { x: 0, y: 0 },
    end: { x: 352, y: 192 },
    startSide: 1,
    endSide: -1,
    obstacles,
    gridSize: 16,
    laneSeed: 7,
  });
  assert.ok(route.length >= 4);
  assert.equal(routeIntersectsObstacles(route, obstacles), false);
});

test("routing is deterministic for the same geometry", () => {
  const input = {
    start: { x: -160, y: -32 },
    end: { x: 240, y: 144 },
    startSide: 1,
    endSide: -1,
    obstacles: [
      { x: -16, y: -96, width: 112, height: 160 },
      { x: 112, y: 80, width: 96, height: 96 },
    ],
    gridSize: 16,
    laneSeed: 3,
  };
  assert.deepEqual(routeOrthogonalGrid(input), routeOrthogonalGrid(input));
});

test("existing occupied segments are soft obstacles that separate parallel routes", () => {
  const first = routeOrthogonalGrid({
    start: { x: 0, y: 0 },
    end: { x: 256, y: 0 },
    startSide: 1,
    endSide: -1,
    obstacles: [{ x: 96, y: -32, width: 64, height: 64 }],
    gridSize: 16,
  });
  const occupiedSegments = first.slice(0, -1).map((point, index) => ({ a: point, b: first[index + 1] }));
  const second = routeOrthogonalGrid({
    start: { x: 0, y: 16 },
    end: { x: 256, y: 16 },
    startSide: 1,
    endSide: -1,
    obstacles: [{ x: 96, y: -32, width: 64, height: 64 }],
    occupiedSegments,
    gridSize: 16,
    laneSeed: 1,
  });
  assert.ok(second.length);
  assert.notDeepEqual(second, first);
  assert.equal(routeIntersectsObstacles(second, [{ x: 96, y: -32, width: 64, height: 64 }]), false);
});


test("direct net-label stubs use the obstacle router only when their local path is blocked", () => {
  assert.equal(
    shouldUseGeneratedObstacleRouter(
      { directNetLabelStub: true },
      { autoRouted: true, intersectsObstacles: true },
    ),
    true,
  );
  assert.equal(
    shouldUseGeneratedObstacleRouter(
      { directNetLabelStub: true },
      { autoRouted: true, intersectsObstacles: false },
    ),
    false,
  );
  assert.equal(
    shouldUseGeneratedObstacleRouter(
      { directNetLabelStub: false },
      { autoRouted: true, intersectsObstacles: true },
    ),
    true,
  );
  assert.equal(
    shouldUseGeneratedObstacleRouter(
      {},
      { autoRouted: true, intersectsOccupied: true },
    ),
    true,
  );
});

test("occupied trace coordinates create a nearby non-overlapping lane", () => {
  const occupiedSegments = [{
    a: { x: 32, y: 0 },
    b: { x: 224, y: 0 },
  }];
  const route = routeOrthogonalGrid({
    start: { x: 0, y: 0 },
    end: { x: 256, y: 0 },
    startSide: 1,
    endSide: -1,
    occupiedSegments,
    gridSize: 16,
    laneSeed: 2,
  });
  assert.ok(route.length >= 4);
  assert.ok(route.some((point) => point.y !== 0));
});

test("power and ground net-label stubs terminate at both exact endpoints", () => {
  const start = { x: 144, y: 96 };
  const end = { x: 240, y: 176 };
  const route = routeDirectNetLabelStub(start, end);
  assert.deepEqual(route[0], start);
  assert.deepEqual(route[route.length - 1], end);
  assert.ok(isOrthogonal(route));
  assert.deepEqual(route, [start, { x: 240, y: 96 }, end]);
});

test("aligned net-label stubs remain a single straight segment", () => {
  assert.deepEqual(
    routeDirectNetLabelStub({ x: 64, y: 32 }, { x: 64, y: 160 }),
    [{ x: 64, y: 32 }, { x: 64, y: 160 }],
  );
});

test("large-coordinate routing stays obstacle-safe without canvas-sized search", () => {
  const obstacles = Array.from({ length: 18 }, (_, index) => ({
    x: -7200 + index * 800,
    y: index % 2 === 0 ? -640 : -160,
    width: 480,
    height: 960,
  }));
  const route = routeOrthogonalGrid({
    start: { x: -100000, y: 0 },
    end: { x: 100000, y: 0 },
    startSide: 1,
    endSide: -1,
    obstacles,
    gridSize: 16,
    laneSeed: 11,
  });
  assert.ok(route.length >= 4);
  assert.ok(isOrthogonal(route));
  assert.equal(routeIntersectsObstacles(route, obstacles), false);
});

test("dense routing batch remains deterministic and returns every route", () => {
  const obstacles = Array.from({ length: 20 }, (_, index) => ({
    x: (index % 5) * 320 - 640,
    y: Math.floor(index / 5) * 240 - 360,
    width: 176,
    height: 128,
  }));
  const inputs = Array.from({ length: 48 }, (_, index) => ({
    start: { x: -1600, y: -720 + index * 32 },
    end: { x: 1600, y: 720 - index * 24 },
    startSide: 1,
    endSide: -1,
    obstacles,
    gridSize: 16,
    laneSeed: index,
  }));
  const first = inputs.map(routeOrthogonalGrid);
  const second = inputs.map(routeOrthogonalGrid);
  assert.equal(first.length, inputs.length);
  assert.ok(first.every((route) => route.length >= 2));
  assert.deepEqual(first, second);
  assert.ok(first.every((route) => !routeIntersectsObstacles(route, obstacles)));
});

test("series power segments route directly between facing inline terminals", () => {
  const route = routeSeriesInline(
    { x: 64, y: 96 },
    { x: 256, y: 96 },
    { startSide: 1, endSide: -1, gridSize: 16 },
  );
  assert.deepEqual(route, [{ x: 64, y: 96 }, { x: 256, y: 96 }]);
});

test("series power segments use one centered dogleg for a small vertical offset", () => {
  const route = routeSeriesInline(
    { x: 64, y: 96 },
    { x: 256, y: 128 },
    { startSide: 1, endSide: -1, gridSize: 16 },
  );
  assert.ok(isOrthogonal(route));
  assert.deepEqual(route[0], { x: 64, y: 96 });
  assert.deepEqual(route.at(-1), { x: 256, y: 128 });
  assert.equal(route.length, 4);
});

test("unrelated IC pin terminals act as hard keepouts", () => {
  const pinKeepouts = Array.from({ length: 7 }, (_, index) => ({
    id: `pin-${index}`,
    x: 128 - 7,
    y: -96 + index * 32 - 7,
    width: 14,
    height: 14,
  }));
  const route = routeOrthogonalGrid({
    start: { x: 32, y: 0 },
    end: { x: 256, y: 0 },
    startSide: 1,
    endSide: -1,
    obstacles: pinKeepouts,
    gridSize: 16,
    laneSeed: 4,
  });
  assert.ok(route.length >= 4);
  assert.equal(routeIntersectsObstacles(route, pinKeepouts), false);
  assert.ok(route.some((point) => point.y !== 0));
});
