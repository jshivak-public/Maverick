import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const source = fs.readFileSync(new URL("./ArchitectureLanes.jsx", import.meta.url), "utf8");
const css = fs.readFileSync(new URL("./styles.css", import.meta.url), "utf8");

test("architecture canvas paints pan and zoom imperatively instead of rerendering the graph per pointer event", () => {
  assert.match(source, /worldRef\.current\.style\.transform = `translate\(/);
  assert.match(source, /requestAnimationFrame\(paint\)/);
  assert.match(source, /dragRef\.current/);
  assert.doesNotMatch(source, /const pointerMove =[^;]+setOffset/s);
  assert.doesNotMatch(source, /onViewportPointerDown=.*zoom=.*offset=/s);
});

test("architecture movement keeps the detailed graph visible without a blurred canvas overlay", () => {
  assert.doesNotMatch(source, /engineering-map-motion-canvas/);
  assert.doesNotMatch(source, /drawMotionPreview\(/);
  assert.doesNotMatch(source, /paintMotionCanvas/);
});

test("idle graph avoids giant promoted layers and unnecessary SVG hit testing", () => {
  assert.match(css, /\.engineering-graph-world[\s\S]*will-change:\s*auto/);
  assert.match(css, /\.engineering-map-node[\s\S]*content-visibility:\s*auto/);
  assert.match(css, /\.engineering-map-edge,[\s\S]*pointer-events:\s*none/);
  assert.doesNotMatch(css.slice(css.lastIndexOf("Architecture motion preview")), /transition:\s*transform/);
});


test("architecture pan stays crisp without transform easing or 3d text rasterization", () => {
  assert.match(source, /const crispX = Math\.round\(x \* deviceScale\) \/ deviceScale/);
  assert.match(source, /const crispY = Math\.round\(y \* deviceScale\) \/ deviceScale/);
  assert.doesNotMatch(source, /translate3d\(/);
  assert.match(css, /\.engineering-graph-world[\s\S]*transition:\s*none/);
});
