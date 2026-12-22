import assert from "node:assert/strict";
import fs from "node:fs";

const sourceUrl = new URL("./ArtifactGenerationGate.jsx", import.meta.url);
assert.equal(fs.existsSync(sourceUrl), true, "ArtifactGenerationGate.jsx must exist with import-compatible casing");
const source = fs.readFileSync(sourceUrl, "utf8");
assert.match(source, /Ready to generate/);
assert.match(source, /Complete System Architecture first/);
assert.match(source, /Generate \$\{copy\.label\}/);
assert.match(source, /Go to System Design/);
assert.match(source, /Virtual Prototype Agent/);
assert.match(source, /will not substitute a canned artifact/);
assert.match(source, /aria-busy="true"/);
console.log("artifact generation gate tests passed");
