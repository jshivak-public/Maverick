import assert from "node:assert/strict";
import test from "node:test";

import {
  createWorkspace,
  hasMeaningfulConnectionProgress,
  loadWorkspaces,
  mergeArchitectureSnapshot,
  normalizeChangeWorkflowMemory,
  saveWorkspaces,
  renameLinkedWorkspaceGroup,
  workspaceSectionCount,
  workspaceSectionState,
} from "./workspacePersistence.js";

function fakeStorage() {
  const values = new Map();
  return {
    getItem(key) {
      return values.has(key) ? values.get(key) : null;
    },
    setItem(key, value) {
      values.set(key, String(value));
    },
    removeItem(key) {
      values.delete(key);
    },
  };
}

test("a chat-linked project reports one connected section before architecture generation", () => {
  const workspace = createWorkspace({ sourceConversationId: "chat-1", title: "Drone" });
  assert.deepEqual(workspaceSectionState(workspace), {
    chat: true,
    architecture: false,
    connections: false,
    virtualPrototype: false,
    softwareWorkspace: false,
  });
  assert.equal(workspaceSectionCount(workspace), 1);
});

test("architecture and connection progress are inferred without product-specific rules", () => {
  const workspace = {
    ...createWorkspace(),
    architecture: { nodes: [{ id: "controller" }], materials: [] },
    connections: { state: { traces: [{ id: "trace-1" }] } },
  };
  assert.deepEqual(workspaceSectionState(workspace), {
    chat: false,
    architecture: true,
    connections: true,
    virtualPrototype: false,
    softwareWorkspace: false,
  });
  assert.equal(workspaceSectionCount(workspace), 2);
});

test("workspace records round-trip through storage", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ title: "Saved project", sourceConversationId: "chat-2" });
  workspace.architecture = { nodes: [{ id: "n1" }], edges: [] };
  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage);
  assert.equal(loaded.length, 1);
  assert.equal(loaded[0].title, "Saved project");
  assert.equal(loaded[0].sourceConversationId, "chat-2");
  assert.equal(loaded[0].sections.architecture, true);
});

test("generated architecture is committed to the workspace before deferred autosave", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ id: "generated-now", title: "Rover" });
  const updated = mergeArchitectureSnapshot(workspace, {
    title: "Indoor delivery rover",
    nodes: [{ id: "controller" }, { id: "motor_driver" }],
    edges: [{ id: "control", from: "controller", to: "motor_driver" }],
    model: { components: [{ id: "controller" }, { id: "motor_driver" }] },
    workflowSteps: [{ order: 1, title: "Power-on test" }],
    assistantMessages: [{ role: "assistant", content: "Generated." }],
  }, { timestamp: 123 });

  saveWorkspaces([updated], storage);
  const loaded = loadWorkspaces(storage);
  assert.equal(loaded.length, 1);
  assert.equal(loaded[0].architecture.nodes.length, 2);
  assert.equal(loaded[0].architecture.edges[0].id, "control");
  assert.equal(loaded[0].architecture.model.components.length, 2);
  assert.equal(loaded[0].updatedAt, 123);
});

test("default schematic state does not create false connection progress", () => {
  assert.equal(
    hasMeaningfulConnectionProgress({
      traces: [],
      strapTraces: [],
      schematicParts: [],
      uploadedComponent: { id: "sensor-1", name: "MPU6050" },
    }),
    false,
  );
});

test("real schematic edits create connection progress", () => {
  assert.equal(hasMeaningfulConnectionProgress({ schematicParts: [{ id: "part-1" }] }), true);
  assert.equal(hasMeaningfulConnectionProgress({ traces: [{ id: "trace-1" }] }), true);
});


test("blank architecture tabs remain ephemeral until the user makes progress", () => {
  const storage = fakeStorage();
  const blank = createWorkspace({ title: "Untouched draft" });
  saveWorkspaces([blank], storage);
  assert.deepEqual(loadWorkspaces(storage), []);
});

test("the first meaningful architecture change makes a tab persistent", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ title: "Edited project" });
  workspace.architecture = { nodes: [{ id: "n1" }], edges: [] };
  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage);
  assert.equal(loaded.length, 1);
  assert.equal(loaded[0].sections.architecture, true);
});


test("a chat link alone does not persist an untouched architecture draft", () => {
  const storage = fakeStorage();
  const linkedDraft = createWorkspace({
    title: "Linked draft",
    sourceConversationId: "chat-draft",
  });
  saveWorkspaces([linkedDraft], storage);
  assert.deepEqual(loadWorkspaces(storage), []);
});

test("renaming one linked project renames every linked workspace", () => {
  const first = {
    ...createWorkspace({ id: "workspace-a", sourceConversationId: "chat-rename" }),
    architecture: { nodes: [{ id: "controller" }] },
  };
  const second = {
    ...createWorkspace({ id: "workspace-b", sourceConversationId: "chat-rename" }),
    connections: { state: { traces: [{ id: "trace" }] } },
  };
  const unrelated = {
    ...createWorkspace({ id: "workspace-c", title: "Unrelated" }),
    architecture: { nodes: [{ id: "other" }] },
  };

  const renamed = renameLinkedWorkspaceGroup(
    [first, second, unrelated],
    { workspaceId: "workspace-a", title: "Shared project name", timestamp: 123 },
  );

  assert.equal(renamed[0].title, "Shared project name");
  assert.equal(renamed[1].title, "Shared project name");
  assert.equal(renamed[0].sourceConversationTitle, "Shared project name");
  assert.equal(renamed[1].sourceConversationTitle, "Shared project name");
  assert.equal(renamed[0].architecture.title, "Shared project name");
  assert.equal(renamed[2].title, "Unrelated");
});


test("legacy placeholder-only architecture records are removed as untouched drafts", () => {
  const storage = fakeStorage();
  const legacyBlank = {
    ...createWorkspace({ title: "Untitled architecture" }),
    hasProgress: true,
    sections: { chat: false, architecture: true, connections: false },
    architecture: {
      title: "Untitled architecture",
      nodes: [],
      edges: [],
      materials: [],
      assistantMessages: [{ role: "assistant", content: "Welcome" }],
    },
  };
  saveWorkspaces([legacyBlank], storage);
  assert.deepEqual(loadWorkspaces(storage), []);
});

test("trace-array metadata is converted into JSON-safe point records", async () => {
  const { stripFileReferences } = await import("./workspacePersistence.js");
  const trace = [{ pinId: "a" }, { pinId: "b" }];
  trace.netId = "GND:1";
  trace.sourceArchitectureEdgeId = "edge-1";
  const result = stripFileReferences({ traces: [trace] });
  const roundTrip = JSON.parse(JSON.stringify(result));
  assert.equal(roundTrip.traces[0].netId, "GND:1");
  assert.deepEqual(roundTrip.traces[0].points, [{ pinId: "a" }, { pinId: "b" }]);
});

test("legacy workspaces receive backward-compatible auditor and revision fields", () => {
  const storage = fakeStorage();
  const legacy = {
    ...createWorkspace({ id: "legacy-auditor", title: "Legacy" }),
    version: 3,
    architecture: { nodes: [{ id: "mcu" }], model: { components: [{ id: "mcu" }], architecture_revision: 4 } },
    connections: { state: { traces: [{ id: "t" }], architectureSourceRevision: 3 }, hasProgress: true },
  };
  saveWorkspaces([legacy], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.equal(loaded.version, 7);
  assert.equal(loaded.architecture.architectureRevision, 4);
  assert.equal(loaded.connections.schematicSourceRevision, 3);
  assert.equal(loaded.connections.schematicSyncStatus, "out_of_date");
});

test("auditor history alone counts as meaningful workspace progress", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ title: "Audited" });
  workspace.architecture = { auditor: { runs: [{ auditor_run_id: "audit" }], issues: [] } };
  saveWorkspaces([workspace], storage);
  assert.equal(loadWorkspaces(storage).length, 1);
});

test("workspace persistence compacts auditor transaction snapshots before storage", async () => {
  const { compactWorkspaceForPersistence } = await import("./workspacePersistence.js");
  const workspace = createWorkspace({ title: "Audited project" });
  workspace.architecture = {
    nodes: [{ id: "controller" }],
    model: {
      components: [{ id: "controller" }],
      auditor_runs: [{
        auditor_run_id: "audit-large",
        operations: [{
          committed: true,
          operation: { operation_id: "op-1", operation: "connect_pins" },
          architecture: { enormous: "x".repeat(100_000) },
          validation_before: { status: "needs_structural_fix", issues: [{ id: "i1", blocking: true, message: "Missing wire" }] },
          validation_after: { status: "ready", issues: [] },
          diff: [{ path: "/connections", before: 0, after: 1 }],
        }],
      }],
    },
    auditor: {
      runs: [],
      issues: [],
      operationResults: [{
        committed: true,
        operation: { operation_id: "op-1", operation: "connect_pins" },
        architecture: { enormous: "y".repeat(100_000) },
        validation_before: { status: "needs_structural_fix", issues: [{ id: "i1", blocking: true, message: "Missing wire" }] },
        validation_after: { status: "ready", issues: [] },
        diff: [{ path: "/connections", before: 0, after: 1 }],
      }],
    },
  };

  const compact = compactWorkspaceForPersistence(workspace);
  const serialized = JSON.stringify(compact);
  assert.equal(serialized.includes('"enormous"'), false);
  assert.equal(compact.architecture.auditor.operationResults[0].committed, true);
  assert.equal(compact.architecture.auditor.operationResults[0].validation_before.issue_counts.structural_blockers, 1);
  assert.equal(compact.architecture.model.auditor_runs[0].operations[0].operation.operation_id, "op-1");
});

test("quota errors never escape the workspace save effect or erase the last good snapshot", () => {
  const values = new Map([["maverick.workspaces.v1", '[{"id":"previous"}]']]);
  const storage = {
    getItem(key) { return values.get(key) || null; },
    setItem() {
      const error = new Error("full");
      error.name = "QuotaExceededError";
      throw error;
    },
    removeItem(key) { values.delete(key); },
  };
  const workspace = createWorkspace({ title: "Current" });
  workspace.architecture = { nodes: [{ id: "controller" }] };
  const result = saveWorkspaces([workspace], storage);
  assert.equal(result.ok, false);
  assert.equal(result.reason, "quota_exceeded");
  assert.equal(values.get("maverick.workspaces.v1"), '[{"id":"previous"}]');
});

test("schematic connection data is persisted once and remains inside canonical state", async () => {
  const { compactWorkspaceForPersistence } = await import("./workspacePersistence.js");
  const workspace = createWorkspace({ title: "Schematic" });
  const connectionData = { components: [{ id: "part" }], traces: [{ id: "trace" }] };
  workspace.connections = {
    hasProgress: true,
    connectionData,
    state: { schematicParts: [{ id: "part" }], connectionData },
  };
  const compact = compactWorkspaceForPersistence(workspace);
  assert.equal(compact.connections.connectionData, undefined);
  assert.deepEqual(compact.connections.state.connectionData, connectionData);
});

test("serialization failures are contained and preserve the last good workspace snapshot", () => {
  const values = new Map([["maverick.workspaces.v1", '[{"id":"previous"}]']]);
  const storage = {
    getItem(key) { return values.get(key) || null; },
    setItem(key, value) { values.set(key, String(value)); },
    removeItem(key) { values.delete(key); },
  };
  const workspace = createWorkspace({ title: "Circular" });
  workspace.architecture = { nodes: [{ id: "controller" }] };
  workspace.architecture.circular = workspace;
  const result = saveWorkspaces([workspace], storage);
  assert.equal(result.ok, false);
  assert.equal(result.reason, "serialization_or_storage_failed");
  assert.equal(values.get("maverick.workspaces.v1"), '[{"id":"previous"}]');
});

test("workspace persistence keeps uploaded PDF metadata but drops extracted document bodies", async () => {
  const { compactWorkspaceForPersistence } = await import("./workspacePersistence.js");
  const workspace = createWorkspace({ title: "PDF grounded" });
  const attachment = {
    attachment_id: "pdf_123",
    evidence_id: "evidence_123",
    filename: "device.pdf",
    page_count: 12,
    summary: "s".repeat(5000),
    evidence_record: {
      evidence_id: "evidence_123",
      source_type: "user_supplied_document",
      document_text: "secret extracted body".repeat(1000),
      source_references: [{ page: 1, excerpt: "Pinout" }],
    },
  };
  workspace.architecture = {
    nodes: [{ id: "controller" }],
    auditor: { attachments: [attachment], chatMessages: [{ role: "user", content: "Check it", attachments: [attachment] }] },
  };
  workspace.connections = {
    hasProgress: true,
    evidence: { attachments: [attachment], chatMessages: [{ role: "user", content: "Check it", attachments: [attachment] }] },
    state: { schematicParts: [{ id: "controller" }] },
  };
  const compact = compactWorkspaceForPersistence(workspace);
  const serialized = JSON.stringify(compact);
  assert.equal(serialized.includes("secret extracted body"), false);
  assert.equal(compact.architecture.auditor.attachments[0].attachment_id, "pdf_123");
  assert.equal(compact.connections.evidence.attachments[0].filename, "device.pdf");
  assert.ok(compact.architecture.auditor.attachments[0].summary.length <= 1000);
});

test("schematic patch history persists once with a bounded reversible tail", async () => {
  const { compactWorkspaceForPersistence } = await import("./workspacePersistence.js");
  const workspace = createWorkspace({ title: "Patched schematic" });
  const history = Array.from({ length: 35 }, (_, index) => ({
    patch_id: `patch-${index}`,
    intent_summary: `Change ${index}`,
    base_revision: index + 1,
    committed_revision: index + 2,
    operations: [{ operation_id: `op-${index}`, op: "update_part_property" }],
    inverse_patch: { schema_version: "1.0", command_type: "patch", operations: [{ op: "_restore_fragment", fragment: { parts: [{ id: `p-${index}` }] } }] },
    diff: { parts_added: [], untouched_parts: 3 },
  }));
  workspace.connections = {
    hasProgress: true,
    patchHistory: history,
    state: { schematicParts: [{ id: "p" }], traces: [], schematicPatchHistory: history },
  };
  const compact = compactWorkspaceForPersistence(workspace);
  assert.equal(compact.connections.patchHistory.length, 30);
  assert.equal(compact.connections.patchHistory.at(-1).patch_id, "patch-34");
  assert.ok(compact.connections.patchHistory.at(-1).inverse_patch);
  assert.equal(compact.connections.state.schematicPatchHistory, undefined);
});

test("save and reload preserves the multidisciplinary map and selected architecture view", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ id: "system-map-project", title: "Delivery rover" });
  const systemMap = {
    version: 1,
    nodes: [
      { id: "req", domain: "requirements", kind: "requirement", label: "Two-hour runtime" },
      { id: "battery", domain: "electrical", kind: "power_source", label: "Main battery", related_component_ids: ["main_battery"] },
    ],
    relationships: [
      { id: "runtime", from: "req", to: "battery", type: "selects", label: "Runtime drives capacity" },
    ],
  };
  workspace.architecture = {
    title: "Delivery rover",
    nodes: [{ id: "main_battery" }],
    edges: [],
    model: { components: [{ id: "main_battery" }], system_map: systemMap },
    systemMap,
    architectureViewMode: "system_map",
  };

  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.deepEqual(loaded.architecture.systemMap, systemMap);
  assert.deepEqual(loaded.architecture.model.system_map, systemMap);
  assert.equal(loaded.architecture.architectureViewMode, "system_map");
});

test("canonical system model survives save and reload and owns the workspace revision", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ id: "canonical-system-model", title: "Delivery rover" });
  const systemModel = {
    schema_version: 1,
    project_id: "proj_delivery_rover",
    revision: 9,
    requirements: [{ id: "req_runtime", label: "Two-hour runtime" }],
    functions: [],
    subsystems: [],
    components: [{ id: "main_battery", domain: "electrical", label: "Main battery" }],
    interfaces: [],
    parameters: [],
    relationships: [],
    decisions: [],
    evidence: [],
    verification_items: [],
    artifact_manifests: {},
  };
  workspace.architecture = {
    title: "Delivery rover",
    nodes: [{ id: "main_battery" }],
    edges: [],
    model: { architecture_revision: 3, system_model: systemModel, components: [{ id: "main_battery" }] },
  };

  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.deepEqual(loaded.architecture.systemModel, systemModel);
  assert.deepEqual(loaded.architecture.model.system_model, systemModel);
  assert.equal(loaded.architecture.architectureRevision, 9);
});

test("older saved projects without a system map still load in Electrical Detail", () => {
  const storage = fakeStorage();
  const legacy = {
    ...createWorkspace({ id: "legacy-no-map", title: "Legacy circuit" }),
    architecture: {
      title: "Legacy circuit",
      nodes: [{ id: "controller" }],
      edges: [],
      model: { components: [{ id: "controller" }] },
    },
  };
  saveWorkspaces([legacy], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.equal(loaded.architecture.systemMap, null);
  assert.equal(loaded.architecture.architectureViewMode, "electrical_detail");
  assert.equal(loaded.architecture.nodes[0].id, "controller");
});


test("applied multidisciplinary patches and artifact statuses survive save and reload", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ id: "system-patch-project", title: "Delivery rover" });
  workspace.architecture = {
    title: "Delivery rover",
    nodes: [{ id: "main_battery", x: 120, y: 80 }],
    edges: [],
    architectureRevision: 13,
    model: {
      architecture_revision: 13,
      components: [{ id: "main_battery" }],
      artifact_statuses: {
        architecture: { status: "updated", reason: "Payload requirement changed." },
        schematic: { status: "requires_review", reason: "Motor-current ratings changed." },
      },
      verification_items: [{ id: "verify_payload_40lb", status: "requires_prototype" }],
      system_patch_history: [{
        patch_id: "patch-payload-40",
        user_request: "Increase payload to 40 lb while keeping runtime.",
        base_revision: 12,
        new_revision: 13,
        operations: [{ op: "update_requirement", requirement_id: "req_payload" }],
        artifacts_changed: [{ artifact: "schematic", status: "requires_review" }],
        timestamp: "2026-07-15T20:00:00Z",
        undone: false,
        before_fragments: { planning_contract: { requirements: [{ id: "req_payload", minimum_payload_lb: 20 }] } },
      }],
    },
  };

  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.equal(loaded.architecture.architectureRevision, 13);
  assert.equal(loaded.architecture.model.artifact_statuses.schematic.status, "requires_review");
  assert.equal(loaded.architecture.model.verification_items[0].status, "requires_prototype");
  assert.equal(loaded.architecture.model.system_patch_history[0].patch_id, "patch-payload-40");
  assert.equal(
    loaded.architecture.model.system_patch_history[0].before_fragments.planning_contract.requirements[0].minimum_payload_lb,
    20,
  );
});

test("older projects without system patch metadata remain backward compatible", () => {
  const storage = fakeStorage();
  const legacy = {
    ...createWorkspace({ id: "legacy-no-system-patches", title: "Legacy rover" }),
    version: 4,
    architecture: {
      title: "Legacy rover",
      nodes: [{ id: "controller" }],
      edges: [],
      model: { architecture_revision: 3, components: [{ id: "controller" }] },
    },
  };
  saveWorkspaces([legacy], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.equal(loaded.version, 7);
  assert.equal(loaded.architecture.model.system_patch_history.length, 0);
  assert.equal(loaded.architecture.model.components[0].id, "controller");
});

test("system patch persistence bounds history while retaining recent undo data", async () => {
  const { compactWorkspaceForPersistence } = await import("./workspacePersistence.js");
  const workspace = createWorkspace({ title: "Long patch history" });
  workspace.architecture = {
    nodes: [{ id: "controller" }],
    model: {
      components: [{ id: "controller" }],
      system_patch_history: Array.from({ length: 18 }, (_, index) => ({
        patch_id: `system-${index}`,
        base_revision: index + 1,
        new_revision: index + 2,
        operations: [{ op: "update_system_node", node_id: "controller" }],
        before_fragments: { system_map: { nodes: [{ id: `snapshot-${index}` }] } },
      })),
    },
  };
  const compact = compactWorkspaceForPersistence(workspace);
  const history = compact.architecture.model.system_patch_history;
  assert.equal(history.length, 12);
  assert.equal(history.at(-1).patch_id, "system-17");
  assert.equal(history[0].before_fragments, null);
  assert.ok(history.at(-1).before_fragments);
});


test("save and reload preserves Virtual Prototype geometry, view state, and System Design subpage", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ id: "prototype-project", title: "Embedded instrument" });
  const prototype = {
    version: 1,
    units: "mm",
    assembly: { id: "root_assembly", name: "Embedded instrument", dimensions: { x: 200, y: 120, z: 70 } },
    parts: [{
      id: "prototype_controller",
      source_component_ids: ["controller"],
      source_node_ids: ["electrical_control"],
      name: "Controller",
      category: "board",
      primitive: "board",
      transform: { position: { x: 10, y: 5, z: 20 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
      dimensions: { x: 70, y: 45, z: 8 },
      confidence: 0.8,
    }],
    functional_regions: [],
    estimates: {},
    assumptions: [],
    verification_items: [],
  };
  const prototypeViewState = {
    camera: { yaw: 0.4, pitch: 0.2, distance: 900, target: { x: 1, y: 2, z: 3 }, projection: "perspective" },
    showGrid: false,
    showLabels: true,
    showRegions: true,
    selectedPartId: "prototype_controller",
    hiddenPartIds: [],
    placementOverrides: { prototype_controller: { position: { x: 22, y: 11, z: 7 } } },
  };
  workspace.architecture = {
    title: "Embedded instrument",
    nodes: [{ id: "controller" }],
    edges: [],
    model: { components: [{ id: "controller" }], virtual_prototype: prototype },
    virtualPrototype: prototype,
    prototypeViewState,
    activeSection: "virtual_prototype",
  };

  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.deepEqual(loaded.virtualPrototype, prototype);
  assert.deepEqual(loaded.architecture.virtualPrototype, prototype);
  assert.deepEqual(loaded.prototypeViewState, prototypeViewState);
  assert.equal(loaded.activeSection, "virtual_prototype");
  assert.equal(loaded.architecture.nodes[0].id, "controller");
});

test("older projects without Virtual Prototype data remain intact", () => {
  const storage = fakeStorage();
  const legacy = {
    ...createWorkspace({ id: "legacy-prototype-project", title: "Legacy device" }),
    architecture: {
      title: "Legacy device",
      nodes: [{ id: "sensor" }],
      edges: [],
      model: { components: [{ id: "sensor", label: "Sensor" }] },
    },
  };
  saveWorkspaces([legacy], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.equal(loaded.architecture.virtualPrototype, null);
  assert.deepEqual(loaded.architecture.prototypeViewState, {});
  assert.equal(loaded.architecture.nodes[0].id, "sensor");
  assert.equal(loaded.architecture.model.components[0].id, "sensor");
});

test("Three.js-style runtime objects are removed while serializable camera state survives", async () => {
  const { compactWorkspaceForPersistence } = await import("./workspacePersistence.js");
  const workspace = createWorkspace({ id: "runtime-clean", title: "Runtime clean" });
  const scene = { type: "Scene" };
  scene.self = scene;
  workspace.architecture = { title: "Runtime clean", nodes: [{ id: "frame" }], edges: [], model: { components: [{ id: "frame" }] } };
  workspace.virtualPrototype = { version: 1, parts: [{ id: "frame-part" }] };
  workspace.prototypeViewState = {
    camera: { position: { x: 1, y: 2, z: 3 }, target: { x: 0, y: 0, z: 0 }, projection: "perspective" },
    scene,
    controls: { runtime: true },
  };
  const compact = compactWorkspaceForPersistence(workspace);
  assert.deepEqual(compact.prototypeViewState.camera.position, { x: 1, y: 2, z: 3 });
  assert.equal(compact.prototypeViewState.scene, undefined);
  assert.equal(compact.prototypeViewState.controls, undefined);
  assert.doesNotThrow(() => JSON.stringify(compact));
});

test("save and reload preserves Software Workspace files, linked variables, patch history, and active subpage", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ id: "software-workspace", title: "Rover" });
  workspace.architecture = { title: "Rover", nodes: [{ id: "controller" }], edges: [] };
  workspace.activeSection = "software_workspace";
  workspace.softwareWorkspace = {
    project_name: "rover-firmware",
    files: {
      "platformio.ini": "[env:esp32dev]\n",
      "include/safety_limits.h": "inline constexpr float MAX_ACCELERATION_MPS2 = 0.7f;\n",
    },
    bindings: [{ variable: "MAX_ACCELERATION_MPS2", path: "include/safety_limits.h", value: 0.7 }],
    patch_history: [{ patch_id: "patch-1", request: "Make it safer", edits: [], inverse_edits: [] }],
    chat_messages: [{ id: "m1", role: "assistant", content: "Patch ready." }],
    ui_state: {
      sidebar_view: "requirements",
      sidebar_collapsed: true,
      workspace_mode: "assistant",
      open_folders: ["include"],
      open_paths: ["include/safety_limits.h"],
      agent_input: "Add a watchdog",
    },
  };
  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.equal(loaded.activeSection, "software_workspace");
  assert.equal(loaded.sections.softwareWorkspace, true);
  assert.equal(loaded.softwareWorkspace.project_name, "rover-firmware");
  assert.match(loaded.softwareWorkspace.files["include/safety_limits.h"], /0\.7f/);
  assert.equal(loaded.softwareWorkspace.patch_history[0].patch_id, "patch-1");
  assert.equal(loaded.softwareWorkspace.ui_state.sidebar_view, "requirements");
  assert.equal(loaded.softwareWorkspace.ui_state.sidebar_collapsed, true);
  assert.deepEqual(loaded.softwareWorkspace.ui_state.open_paths, ["include/safety_limits.h"]);
  assert.equal(loaded.softwareWorkspace.ui_state.agent_input, "Add a watchdog");
});


test("controlled-change settings and completion survive project memory reload", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ id: "change-memory", title: "FPV drone" });
  workspace.architecture = {
    title: "FPV drone",
    nodes: [{ id: "battery" }],
    edges: [],
    architectureRevision: 2,
    model: { architecture_revision: 2, components: [{ id: "battery" }] },
  };
  workspace.changeWorkflow = normalizeChangeWorkflowMemory({
    projectChangeMode: "change",
    projectWorkflowView: "update",
    systemPatchPreview: null,
    lastSystemPatchResult: {
      ok: true,
      status: "complete",
      design_revision_after: 2,
      user_request: "Replace the 1800 mAh battery with a 2200 mAh battery.",
      affected_artifacts: [{ artifact: "virtual_prototype", status: "current" }],
      architecture: { duplicated: "must not be persisted" },
    },
  });

  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.equal(loaded.changeWorkflow.projectChangeMode, "change");
  assert.equal(loaded.changeWorkflow.projectWorkflowView, "update");
  assert.equal(loaded.changeWorkflow.lastSystemPatchResult.status, "complete");
  assert.equal(loaded.changeWorkflow.lastSystemPatchResult.design_revision_after, 2);
  assert.equal(loaded.changeWorkflow.lastSystemPatchResult.architecture, undefined);
});

test("pending system update remains approval-ready after project memory reload", () => {
  const storage = fakeStorage();
  const workspace = createWorkspace({ id: "pending-change-memory", title: "FPV drone" });
  workspace.architecture = {
    title: "FPV drone",
    nodes: [{ id: "battery" }],
    edges: [],
    architectureRevision: 2,
    model: { architecture_revision: 2, components: [{ id: "battery" }] },
  };
  // Simulate a preview saved by the older persistence format, which omitted
  // the normalized status even though it contained a valid pending patch.
  workspace.changeWorkflow = {
    projectChangeMode: "change",
    projectWorkflowView: "update",
    systemPatchPreview: {
      ok: true,
      handled: true,
      action: "impact_preview",
      impact_analysis: {
        base_revision: 2,
        request: { summary: "Replace the battery." },
        affected_artifacts: [{ artifact: "virtual_prototype", status: "requires_regeneration" }],
      },
      system_patch: {
        base_revision: 2,
        operations: [{ op: "replace_component", target_id: "battery" }],
      },
    },
  };

  saveWorkspaces([workspace], storage);
  const loaded = loadWorkspaces(storage)[0];
  assert.equal(loaded.changeWorkflow.systemPatchPreview.status, "awaiting_approval");
  assert.equal(loaded.changeWorkflow.systemPatchPreview.ok, true);
  assert.equal(loaded.changeWorkflow.systemPatchPreview.system_patch.operations.length, 1);
});

test("architecture recovery snapshots are not duplicated into browser project memory", async () => {
  const { compactWorkspaceForPersistence } = await import("./workspacePersistence.js");
  const workspace = createWorkspace({ title: "Recovery candidate" });
  const recoveryOperation = {
    operation_id: "recover-1",
    operation: "replace_architecture_snapshot",
    candidate_architecture: {
      components: Array.from({ length: 100 }, (_, index) => ({ id: `component-${index}`, payload: "x".repeat(1000) })),
    },
    candidate_digest: "digest",
    base_fingerprint: "fingerprint",
  };
  workspace.architecture = {
    nodes: [{ id: "controller" }],
    auditor: {
      pendingDecision: {
        title: "Architecture recovery required",
        options: [{ id: "recovery", operation: recoveryOperation }],
      },
      operationResults: [{ committed: true, operation: recoveryOperation }],
    },
  };

  const compact = compactWorkspaceForPersistence(workspace);
  const auditor = compact.architecture.auditor;
  assert.equal(auditor.pendingDecision, null);
  assert.equal(auditor.recoveryReplanRequired, true);
  assert.equal(auditor.operationResults[0].operation.candidate_architecture, undefined);
  assert.equal(auditor.operationResults[0].operation.recovery_snapshot_omitted, true);
  assert.equal(JSON.stringify(compact).includes('"payload"'), false);
});
