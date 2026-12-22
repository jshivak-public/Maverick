import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { compactSchematicStateForApi } from './architectureToSchematic.js';

const pageSource = await readFile(new URL('../ArduinoNanoPage.jsx', import.meta.url), 'utf8');
const appSource = await readFile(new URL('../App.jsx', import.meta.url), 'utf8');
const compilerSource = await readFile(new URL('../../backend/schematic_generation.py', import.meta.url), 'utf8');

test('schematic pan keeps the detailed graph visible but removes per-segment hit DOM until selection', () => {
  assert.match(pageSource, /classList\.toggle\("is-moving"/);
  assert.match(pageSource, /wholeSelected \? renderedPoints\.slice\(0, -1\) : \[\]/);
  assert.match(pageSource, /useLayoutEffect\(\(\) => \{[\s\S]*pendingHydrationReceiptRef/);
  assert.doesNotMatch(pageSource, /secondFrame = window\.requestAnimationFrame/);
});

test('large validation and evidence requests use a compact schematic contract', () => {
  const compact = compactSchematicStateForApi({
    schematicParts: [{ id: 'p1', pins: [] }],
    traces: [],
    canonicalArchitectureSource: { huge: 'x'.repeat(10000) },
    sourceGraph: {
      nodes: [{ id: 'p1', metadata: 'x'.repeat(10000) }],
      edges: [{ id: 'e1', from: 'p1', to: 'p2', metadata: 'x'.repeat(10000) }],
    },
  });
  assert.equal(compact.canonicalArchitectureSource, undefined);
  assert.deepEqual(compact.sourceGraph.nodes, [{ id: 'p1' }]);
  assert.deepEqual(compact.sourceGraph.edges, [{ id: 'e1', from: 'p1', to: 'p2', conductorIndex: 0 }]);
  assert.match(appSource, /compactSchematicStateForApi\(stripFileReferences\(connectionWorkspaceState/);
});

test('initial schematic generation releases deterministically and queues automatic AI review in the background', () => {
  assert.match(compilerSource, /SCHEMATIC_COMPILER_INDEPENDENT_REVIEW/);
  assert.match(compilerSource, /"false"/);
  assert.match(appSource, /VITE_SCHEMATIC_AUTO_INDEPENDENT_REVIEW/);
  assert.match(appSource, /void runAutomaticIndependentReview\(\)/);
  assert.match(appSource, /reviewQueued: true/);
  assert.match(appSource, /compactSchematicStateForApi\(nextState\)/);
});
