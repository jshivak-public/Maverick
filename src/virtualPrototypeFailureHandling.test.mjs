import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const source = fs.readFileSync(new URL("./VirtualPrototypeAssistant.jsx", import.meta.url), "utf8");

test("failed final packets surface the backend error instead of reporting review complete", () => {
  assert.match(source, /String\(final\.status \|\| ""\)\.toLowerCase\(\) === "failed" \|\| final\.error/);
  assert.match(source, /throw new Error\(final\.error \|\| final\.message/);
});
