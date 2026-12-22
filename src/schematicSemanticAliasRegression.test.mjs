import assert from "node:assert/strict";
import fs from "node:fs";
const source = fs.readFileSync(new URL("./schematic/architectureToSchematic.js", import.meta.url), "utf8");
assert.match(source, /const pinAliases = new Map\(\)/);
assert.match(source, /semanticIds\.forEach\(\(semanticId\) => aliases\.add/);
console.log("schematic semantic alias regression passed");
