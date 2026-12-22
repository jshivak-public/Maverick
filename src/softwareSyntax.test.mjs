import test from "node:test";
import assert from "node:assert/strict";

import { highlightSoftwareCode, softwareLanguageForPath } from "./softwareSyntax.js";

test("software editor detects generated project languages", () => {
  assert.equal(softwareLanguageForPath("src/main.cpp"), "C++");
  assert.equal(softwareLanguageForPath("tools/validate_config.py"), "Python");
  assert.equal(softwareLanguageForPath("maverick-system.json"), "JSON");
  assert.equal(softwareLanguageForPath("README.md"), "Markdown");
});

test("software editor syntax highlighting escapes content and classifies tokens", () => {
  const python = highlightSoftwareCode("import json\nvalue = 24\n# safe <tag>", "tools/check.py");
  assert.match(python, /software-token keyword">import/);
  assert.match(python, /software-token number">24/);
  assert.match(python, /software-token comment"># safe &lt;tag&gt;/);
  assert.doesNotMatch(python, /<tag>/);

  const cpp = highlightSoftwareCode("constexpr float MAX_SPEED_MPS = 1.5f;", "include/limits.h");
  assert.match(cpp, /software-token keyword">constexpr/);
  assert.match(cpp, /software-token type">float/);
  assert.match(cpp, /software-token constant">MAX_SPEED_MPS/);
});
