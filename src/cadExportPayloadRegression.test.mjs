import assert from "node:assert/strict";
import fs from "node:fs";
const source = fs.readFileSync(new URL("./CadWorkspacePanel.jsx", import.meta.url), "utf8");
assert.match(source, /cad\/export", \{ virtual_prototype: prototype \}/);
assert.doesNotMatch(source, /cad\/export", \{ virtual_prototype: prototype, architecture \}/);
console.log("CAD export payload regression passed");
