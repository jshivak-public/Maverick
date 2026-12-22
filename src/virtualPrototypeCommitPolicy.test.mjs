import test from "node:test";
import assert from "node:assert/strict";
import { shouldApplyGeneratedPrototype, shouldDisplayGeneratedPrototype } from "./virtualPrototypeCommitPolicy.js";

const prototype = { parts: [{ id: "prototype_chassis" }] };

test("commits an explicitly approved partial prototype with only architecture gaps", () => {
  const result = {
    status: "partial",
    can_commit: true,
    can_preview: true,
    virtual_prototype: prototype,
    validation: { errors: [] },
    blockers: [{ code: "ARCH.BATTERY_RESTRAINT_MISSING" }],
  };
  assert.equal(shouldApplyGeneratedPrototype(result), true);
  assert.equal(shouldDisplayGeneratedPrototype(result), true);
});

test("loads an explicitly safe preview without claiming it was committed", () => {
  const result = {
    status: "partial",
    can_commit: false,
    can_preview: true,
    virtual_prototype: prototype,
    validation: { errors: [] },
    blockers: [{ code: "VP.REVIEW_PENDING" }],
  };
  assert.equal(shouldApplyGeneratedPrototype(result), false);
  assert.equal(shouldDisplayGeneratedPrototype(result), true);
});

test("displays backend-approved invalid geometry as a preview but never commits it", () => {
  const invalid = {
    status: "partial",
    can_commit: true,
    can_preview: true,
    virtual_prototype: prototype,
    validation: { errors: [{ code: "PROTOTYPE.MISSING_PARENT" }] },
  };
  assert.equal(shouldApplyGeneratedPrototype(invalid), false);
  assert.equal(shouldDisplayGeneratedPrototype(invalid), true);

  const failed = {
    status: "failed",
    can_commit: true,
    can_preview: true,
    virtual_prototype: prototype,
    validation: { errors: [] },
  };
  assert.equal(shouldApplyGeneratedPrototype(failed), false);
  assert.equal(shouldDisplayGeneratedPrototype(failed), false);
});

test("Virtual Prototype assistant applies a safe preview so completed generation cannot return to the empty gate", async () => {
  const fs = await import("node:fs");
  const source = fs.readFileSync(new URL("./VirtualPrototypeAssistant.jsx", import.meta.url), "utf8");
  assert.match(source, /const prototypeDisplayed = shouldDisplayGeneratedPrototype\(final\)/);
  assert.match(source, /if \(prototypeDisplayed\) \{\s*onApplyPrototype\?\.\(final\.virtual_prototype/);
  assert.match(source, /preview_only: !prototypeCommitted/);
  assert.match(source, /System-architecture validation and physical-layout validation are separate gates/);
  assert.match(source, /function completedElapsedSeconds\(startedAt\)/);
  assert.match(source, /Math\.max\(1, Math\.ceil/);
});
