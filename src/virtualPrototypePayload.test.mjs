import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import {
  compactArchitectureForVirtualPrototype,
  compactExistingVirtualPrototype,
  compactVirtualPrototypeAttachments,
  buildVirtualPrototypeGenerationPayload,
  countJsonValues,
} from "./virtualPrototypePayload.js";

function repeated(count, factory) {
  return Array.from({ length: count }, (_, index) => factory(index));
}

test("virtual prototype request projection removes duplicated artifact workspaces", () => {
  const architecture = {
    title: "5-inch FPV drone",
    architecture_revision: 2,
    components: repeated(40, (index) => ({
      id: `component_${index}`,
      label: `Component ${index}`,
      type: index % 5 === 0 ? "Mechanical Structure" : "Controller",
      layer: index % 5 === 0 ? "mechanical" : "compute",
      quantity: 1,
      dimensions: { x: 20 + index, y: 10, z: 5 },
      interfaces: repeated(12, (interfaceIndex) => ({
        id: `if_${index}_${interfaceIndex}`,
        name: "UART",
        protocol: "serial",
        debug_history: repeated(100, () => ({ status: "checked" })),
      })),
      generated_reasoning: repeated(200, () => ({ text: "not needed by physical generation" })),
    })),
    materials: repeated(50, (index) => ({ id: `part_${index}`, name: `Part ${index}`, dimensions: { x: 20, y: 20, z: 5 } })),
    connections: repeated(120, (index) => ({ id: `connection_${index}`, from: "component_0", to: `component_${index % 40}`, label: "link" })),
    system_map: {
      nodes: repeated(100, (index) => ({ id: `node_${index}`, domain: index % 2 ? "mechanical" : "electrical", related_component_ids: [`component_${index % 40}`], specifications: { clearance_mm: 3 } })),
      relationships: repeated(100, (index) => ({ id: `rel_${index}`, from: `node_${index}`, to: `node_${(index + 1) % 100}`, type: "depends_on" })),
    },
    virtual_prototype: { cad_model: { features: repeated(60000, (index) => ({ id: index, operations: [1, 2, 3] })) } },
    synchronized_artifacts: { schematic: { artifact: { traces: repeated(50000, (index) => ({ id: index })) } } },
    software_workspace: { files: repeated(5000, (index) => ({ path: `src/${index}.cpp`, content: "x".repeat(100) })) },
    auditor: { runs: repeated(10000, (index) => ({ id: index, issues: repeated(10, () => ({ code: "X" })) })) },
  };

  const compact = compactArchitectureForVirtualPrototype(architecture);
  assert.equal(compact.title, architecture.title);
  assert.equal(compact.architecture_revision, 2);
  assert.equal(compact.components.length, 40);
  assert.deepEqual(compact.components[0].dimensions, architecture.components[0].dimensions);
  assert.equal(compact.components[0].interfaces.length, 12);
  assert.equal("debug_history" in compact.components[0].interfaces[0], false);
  assert.equal("virtual_prototype" in compact, false);
  assert.equal("synchronized_artifacts" in compact, false);
  assert.equal("software_workspace" in compact, false);
  assert.equal("auditor" in compact, false);
  assert.ok(countJsonValues(compact) < 20000, `projection remained too large: ${countJsonValues(compact)} values`);
});

test("virtual prototype request remains bounded when retained fields contain huge nested histories", () => {
  const hugeNestedValue = {
    dimensions: { x: 110, y: 35, z: 33 },
    history: repeated(20000, (index) => ({
      index,
      samples: repeated(20, (sample) => ({ sample, evidence: "x".repeat(1000) })),
    })),
  };
  const architecture = {
    title: "Large saved drone project",
    requirements: repeated(500, (index) => ({
      id: `req_${index}`,
      title: `Requirement ${index}`,
      acceptance_criteria: hugeNestedValue,
    })),
    components: repeated(500, (index) => ({
      id: `component_${index}`,
      label: `Component ${index}`,
      constraints: hugeNestedValue,
      assumptions: hugeNestedValue,
      interfaces: repeated(100, (interfaceIndex) => ({ id: `if_${index}_${interfaceIndex}`, protocol: "UART" })),
    })),
    system_map: {
      nodes: repeated(500, (index) => ({ id: `node_${index}`, domain: "mechanical", specifications: hugeNestedValue })),
      relationships: repeated(500, (index) => ({ id: `rel_${index}`, from: "a", to: "b" })),
    },
  };
  const prototype = {
    parts: repeated(200, (index) => ({
      id: `part_${index}`,
      dimensions: { x: 10, y: 10, z: 10 },
      transform: { position: { x: index, y: 0, z: 0 } },
      metadata: { constraint_contract: hugeNestedValue },
      assumptions: hugeNestedValue,
    })),
  };

  const payload = buildVirtualPrototypeGenerationPayload({
    architecture,
    prototype,
    userRequest: "Apply the approved battery update.",
    attachments: [],
  });

  assert.ok(countJsonValues(payload) <= 60000, `request exceeded the hard client budget: ${countJsonValues(payload)} values`);
  assert.ok(JSON.stringify(payload).length < 8 * 1024 * 1024, "request projection should remain comfortably below the route byte limit");
  assert.equal(payload.architecture.title, architecture.title);
  assert.ok(payload.architecture.components.length > 0);
  assert.ok(payload.existing_virtual_prototype.parts.length > 0);
});


test("virtual prototype compact payload preserves canonical downstream release authority", () => {
  const completeGate = {
    blocker_count: 0,
    error_count: 0,
    warning_count: 2,
    all_must_requirements_have_implementation: true,
    all_must_requirements_have_verification: true,
    canonical_model_schema_valid: true,
    complete: true,
  };
  const architecture = {
    title: "Released robot",
    architecture_revision: 4,
    system_revision_id: "robot:system_revision:4:def",
    lifecycle_state: "buildable_unverified",
    commit_allowed: true,
    downstream_generation_allowed: true,
    buildable: true,
    blocked: false,
    structural_blockers: [],
    components: [{ id: "chassis", label: "Chassis", layer: "mechanical" }],
    connections: [{ id: "mount", from: "chassis", to: "compute", kind: "mechanical_mount" }],
    canonical_model: {
      schema_version: "7.0",
      project_id: "robot",
      revision: 4,
      system_revision_id: "robot:system_revision:4:def",
      status: "complete",
      completion_gate: completeGate,
      projection_metadata: {
        canonical_revision: 4,
        validation_status: "complete",
        downstream_generation_allowed: true,
      },
    },
    canonical_completion_gate: completeGate,
  };

  const payload = buildVirtualPrototypeGenerationPayload({
    architecture,
    prototype: null,
    userRequest: "Generate physical integration",
    attachments: [],
  });

  assert.equal(payload.architecture.canonical_model, undefined);
  assert.equal(payload.architecture.canonical_release_contract.contract_version, "1.0");
  assert.equal(payload.architecture.canonical_release_contract.system_revision_id, architecture.system_revision_id);
  assert.equal(payload.architecture.canonical_release_contract.completion_gate.complete, true);
  assert.equal(payload.architecture.downstream_generation_allowed, true);
});

test("existing prototype projection keeps placements but drops CAD and render histories", () => {
  const prototype = {
    version: 1,
    units: "mm",
    architecture_revision: 2,
    assembly: { id: "root", name: "Drone" },
    parts: repeated(12, (index) => ({
      id: `part_${index}`,
      source_component_ids: [`component_${index}`],
      primitive: "box",
      transform_space: "world",
      transform: { position: { x: index, y: 0, z: 0 }, rotation: { x: 0, y: 0, z: 0 }, scale: { x: 1, y: 1, z: 1 } },
      dimensions: { x: 10, y: 10, z: 10 },
      metadata: {
        visual_profile: "battery",
        station: `station_${index}`,
        render_cache: repeated(2000, () => ({ triangle: [1, 2, 3] })),
      },
    })),
    cad_model: { features: repeated(60000, (index) => ({ id: index, operation: "extrude" })) },
    validation_history: repeated(5000, (index) => ({ id: index })),
    render_projection: { cache: repeated(5000, (index) => index) },
  };

  const compact = compactExistingVirtualPrototype(prototype);
  assert.equal(compact.parts.length, 12);
  assert.deepEqual(compact.parts[3].transform, prototype.parts[3].transform);
  assert.equal(compact.parts[3].metadata.visual_profile, "battery");
  assert.equal("render_cache" in compact.parts[3].metadata, false);
  assert.equal("cad_model" in compact, false);
  assert.equal("validation_history" in compact, false);
  assert.equal("render_projection" in compact, false);
  assert.ok(countJsonValues(compact) < 3000, `prototype projection remained too large: ${countJsonValues(compact)} values`);
});

test("attachment projection sends document identities instead of duplicated evidence", () => {
  const attachments = [{
    attachment_id: "att_1",
    filename: "battery.pdf",
    page_count: 12,
    evidence_record: { chunks: repeated(10000, (index) => ({ index, text: "datasheet text" })) },
  }];
  assert.deepEqual(compactVirtualPrototypeAttachments(attachments), [{
    attachment_id: "att_1",
    filename: "battery.pdf",
    page_count: 12,
  }]);
});

test("VirtualPrototypeAssistant uses compact request projections before stringify", async () => {
  const source = await readFile(new URL("./VirtualPrototypeAssistant.jsx", import.meta.url), "utf8");
  assert.match(source, /buildVirtualPrototypeGenerationPayload\(\{/);
  assert.match(source, /architecture: stripFileReferences\(architecture \|\| \{\}\)/);
  assert.match(source, /prototype: stripFileReferences\(prototype\)/);
  assert.match(source, /attachments: stripFileReferences\(pendingAttachments\)/);
});
