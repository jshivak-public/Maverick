import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { mergeWorkspaceSnapshots, normalizeWorkspace } from './workspacePersistence.js';

const lanesSource = await readFile(new URL('./ArchitectureLanes.jsx', import.meta.url), 'utf8');
const librarySource = await readFile(new URL('./ProjectLibraryWorkspace.jsx', import.meta.url), 'utf8');
const appSource = await readFile(new URL('./App.jsx', import.meta.url), 'utf8');

test('System Map selections no longer mount the legacy right-side inspector', () => {
  assert.doesNotMatch(lanesSource, /<EntityInspector\b/);
  assert.doesNotMatch(lanesSource, /Open full engineering inspector/);
});

test('trackpad gestures pan normally and reserve zoom for pinch gestures', () => {
  assert.match(lanesSource, /event\.ctrlKey \|\| event\.metaKey/);
  assert.match(lanesSource, /x: current\.x - event\.deltaX/);
  assert.match(lanesSource, /y: current\.y - event\.deltaY/);
});

test('Project Library exposes an explicit complete-project save control', () => {
  assert.match(librarySource, /Save active project/);
  assert.match(appSource, /saveCurrentProjectNow/);
  assert.match(appSource, /pagehide/);
  assert.match(appSource, /beforeunload/);
});

test('durable workspace recovery prefers the newest generated snapshot', () => {
  const oldWorkspace = normalizeWorkspace({
    id: 'workspace_drone',
    title: 'Drone',
    createdAt: 1,
    updatedAt: 2,
    architecture: { title: 'Drone', nodes: [{ id: 'battery' }], assistantMessages: [{ role: 'user', content: 'build a drone' }] },
  });
  const recoveredWorkspace = normalizeWorkspace({
    id: 'workspace_drone',
    title: 'Drone',
    createdAt: 1,
    updatedAt: 3,
    architecture: {
      title: 'Drone',
      nodes: [{ id: 'battery' }, { id: 'flight_controller' }],
      assistantMessages: [
        { role: 'user', content: 'build a drone' },
        { role: 'assistant', content: 'Generated the complete architecture.' },
      ],
    },
  });
  const merged = mergeWorkspaceSnapshots([oldWorkspace], [recoveredWorkspace]);
  assert.equal(merged.length, 1);
  assert.equal(merged[0].architecture.nodes.length, 2);
  assert.equal(merged[0].architecture.assistantMessages.length, 2);
});
