import assert from "node:assert/strict";
import test from "node:test";

import { computeAnchoredPopoverPosition } from "./popoverPosition.js";

test("popover flips above an anchor near the bottom of the viewport", () => {
  const result = computeAnchoredPopoverPosition(
    { left: 600, right: 680, top: 710, bottom: 750 },
    { viewportWidth: 800, viewportHeight: 768, menuHeight: 92 },
  );
  assert.equal(result.placement, "top");
  assert.ok(result.top < 710);
  assert.ok(result.top >= 10);
});

test("popover remains inside the viewport near the right edge", () => {
  const result = computeAnchoredPopoverPosition(
    { left: 770, right: 810, top: 20, bottom: 60 },
    { viewportWidth: 800, viewportHeight: 600, menuHeight: 92 },
  );
  assert.ok(result.left >= 10);
  assert.ok(result.left + result.width <= 790);
  assert.equal(result.placement, "bottom");
});

test("popover width shrinks on narrow viewports without horizontal overflow", () => {
  const result = computeAnchoredPopoverPosition(
    { left: 4, right: 44, top: 100, bottom: 130 },
    { viewportWidth: 150, viewportHeight: 300, menuHeight: 92 },
  );
  assert.equal(result.width, 130);
  assert.equal(result.left, 10);
});
