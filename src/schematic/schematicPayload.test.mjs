import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import {
  buildSchematicGenerationPayload,
  compactArchitectureForSchematicRequest,
} from "./schematicPayload.js";

test("schematic generation sends a compact revision-bound electrical projection", () => {
  const architecture = {
    title: "Indoor delivery robot",
    architecture_revision: 14,
    system_revision_id: "sysrev_14_deadbeef",
    components: [
      {
        id: "battery",
        label: "25.6 V battery",
        type: "Power Source",
        capabilities: ["provides_power"],
        pins: ["BAT+", "BAT-"],
        typed_interfaces: [
          { id: "battery_positive", component_id: "battery", pin: "BAT+", interface_kind: "power_source", direction: "output", voltage_domain: 25.6 },
        ],
        evidence: [{ excerpt: "x".repeat(500000) }],
      },
      {
        id: "buck_5v",
        label: "5 V regulator",
        type: "Regulator",
        input_voltage_min_v: 9,
        input_voltage_max_v: 36,
        output_voltage_v: 5,
        pins: ["VIN+", "VIN-", "VOUT+", "VOUT-"],
      },
    ],
    connections: [
      { id: "c1", from: "battery", to: "buck_5v", from_pin: "BAT+", to_pin: "VIN+", classification: "positive_power" },
    ],
    materials: [{ id: "battery_bom", name: "Battery", quantity: 1 }],
    auditor: { runs: Array.from({ length: 100 }, () => ({ raw_prompt: "p".repeat(100000) })) },
    artifact_revision_history: Array.from({ length: 100 }, () => ({ payload: "h".repeat(100000) })),
    assistantMessages: Array.from({ length: 100 }, () => ({ content: "m".repeat(100000) })),
  };

  const compact = compactArchitectureForSchematicRequest(architecture);
  const payload = buildSchematicGenerationPayload({
    requestId: "req_1",
    workspaceId: "workspace_1",
    userRequest: "Create the complete editable schematic.",
    architecture,
  });
  const serialized = JSON.stringify(payload);

  assert.equal(compact.architecture_revision, 14);
  assert.equal(compact.system_revision_id, "sysrev_14_deadbeef");
  assert.equal(compact.components.length, 2);
  assert.equal(compact.connections.length, 1);
  assert.equal(compact.components[0].typed_interfaces[0].pin, "BAT+");
  assert.equal(compact.components[1].input_voltage_max_v, 36);
  assert.equal("auditor" in compact, false);
  assert.equal("artifact_revision_history" in compact, false);
  assert.equal("assistantMessages" in compact, false);
  assert.equal("evidence" in compact.components[0], false);
  assert.equal(payload.payload_profile, "schematic_generation_compact_v1");
  assert.ok(serialized.length < 100_000, `payload remained unexpectedly large: ${serialized.length}`);
});


test("schematic compact payload preserves canonical downstream release authority", () => {
  const completeGate = {
    blocker_count: 0,
    error_count: 0,
    warning_count: 4,
    all_must_requirements_have_implementation: true,
    all_must_requirements_have_verification: true,
    canonical_model_schema_valid: true,
    complete: true,
  };
  const architecture = {
    title: "Released FPV architecture",
    architecture_revision: 3,
    system_revision_id: "project:system_revision:3:abc",
    lifecycle_state: "buildable_unverified",
    commit_allowed: true,
    downstream_generation_allowed: true,
    buildable: true,
    blocked: false,
    structural_blockers: [],
    components: [{ id: "fc", label: "Flight controller" }],
    connections: [{ id: "power", from: "battery", to: "fc" }],
    materials: [{ id: "fc_bom", name: "Flight controller" }],
    canonical_model: {
      schema_version: "7.0",
      project_id: "project",
      revision: 3,
      system_revision_id: "project:system_revision:3:abc",
      status: "complete",
      completion_gate: completeGate,
      projection_metadata: {
        canonical_revision: 3,
        validation_status: "complete",
        downstream_generation_allowed: true,
        source_of_truth: "canonical_system_model",
      },
      validation_issues: [],
    },
    canonical_completion_gate: completeGate,
  };

  const payload = buildSchematicGenerationPayload({
    requestId: "req_release",
    workspaceId: "workspace_release",
    userRequest: "Generate schematic",
    architecture,
  });

  assert.equal(payload.architecture.canonical_model, undefined);
  assert.equal(payload.architecture.canonical_release_contract.contract_version, "1.0");
  assert.equal(payload.architecture.canonical_release_contract.canonical_model_schema_version, "7.0");
  assert.equal(payload.architecture.canonical_release_contract.system_revision_id, architecture.system_revision_id);
  assert.equal(payload.architecture.canonical_release_contract.completion_gate.complete, true);
  assert.equal(payload.architecture.downstream_generation_allowed, true);
  assert.deepEqual(payload.architecture.structural_blockers, []);
});

test("queued architecture conversion keeps the detailed instruction internal", async () => {
  const assistant = await readFile(new URL("../ArchitectureAssistant.jsx", import.meta.url), "utf8");
  const app = await readFile(new URL("../App.jsx", import.meta.url), "utf8");

  assert.match(assistant, /buildSchematicGenerationPayload/);
  assert.match(assistant, /displayText: queuedPrompt\.displayPrompt/);
  assert.match(app, /Create a complete editable schematic from the current zero-blocker architecture\./);
  assert.doesNotMatch(app, /Convert the working architecture into the best grounded editable schematic/);
});

test("payload helper requires an explicit user-confirmed working-draft switch", () => {
  const architecture = {
    title: "Working FPV architecture",
    architecture_revision: 6,
    lifecycle_state: "working_architecture",
    commit_allowed: false,
    downstream_generation_allowed: false,
    buildable: false,
    blocked: true,
    components: [
      { id: "battery", label: "4S battery", type: "Power Source", pins: ["BAT+", "BAT-"] },
      { id: "esc", label: "4-in-1 ESC", type: "Motor Driver", pins: ["VBAT", "GND", "M1"] },
    ],
    connections: [
      { id: "power", from: "battery", to: "esc", from_pin: "BAT+", to_pin: "VBAT", classification: "positive_power" },
    ],
    structural_blockers: [
      { id: "esc_motor_contract", rule_id: "ACTUATOR.DRIVER_PROTOCOL_MISMATCH", severity: "structural_blocker", blocking: true, subject_id: "esc", message: "Driver/actuator contract needs review." },
    ],
  };

  const payload = buildSchematicGenerationPayload({
    requestId: "req_working",
    workspaceId: "workspace_working",
    userRequest: "Convert the working architecture into an editable schematic.",
    architecture,
    allowWorkingArchitecture: true,
    userConfirmedBlockerOverride: true,
  });

  assert.equal(payload.allow_working_architecture, true);
  assert.equal(payload.user_confirmed_blocker_override, true);
  assert.equal(payload.conversion_mode, "working_architecture_draft");
  assert.equal(payload.architecture.components.length, 2);
  assert.equal(payload.architecture.connections.length, 1);
  assert.equal(payload.architecture.structural_blockers.length, 1);
  assert.equal(payload.architecture.canonical_release_contract, undefined);
});

test("compact schematic payload preserves the current electrical realization revision", () => {
  const completeGate = {
    blocker_count: 0,
    error_count: 0,
    warning_count: 0,
    all_must_requirements_have_implementation: true,
    all_must_requirements_have_verification: true,
    canonical_model_schema_valid: true,
    complete: true,
  };
  const architecture = {
    title: "Released system",
    architecture_revision: 4,
    system_revision_id: "project:system_revision:4:abc",
    lifecycle_state: "buildable_unverified",
    commit_allowed: true,
    downstream_generation_allowed: true,
    buildable: true,
    blocked: false,
    structural_blockers: [],
    components: [
      {
        id: "controller",
        label: "STM32 controller module",
        type: "Controller",
        manufacturer: "Example",
        mpn: "CTRL-1",
        exact_part: "CTRL-1",
        datasheet_url: "https://example.invalid/ctrl.pdf",
      },
    ],
    connections: [],
    canonical_model: {
      schema_version: "7.0",
      project_id: "project",
      revision: 4,
      system_revision_id: "project:system_revision:4:abc",
      completion_gate: completeGate,
      projection_metadata: {
        canonical_revision: 4,
        validation_status: "complete",
        downstream_generation_allowed: true,
      },
    },
    electrical_design: {
      schema_version: "1.0",
      architecture_revision: 4,
      architecture_revision_id: "project:system_revision:4:abc",
      electrical_design_revision_id: "project:electrical_design:2:def",
      revision: 2,
      part_resolution_status: "parts_resolved",
      parts_ready: true,
      terminal_resolution_status: "terminals_resolved",
      support_synthesis_status: "support_ready",
      semantic_netlist_status: "netlist_ready",
      semantic_netlist_ready: true,
      wiring_ready: true,
      erc_status: "complete_reviewable",
      complete_reviewable: true,
      identity_ready: true,
      schematic_contract_ready: true,
      physical_terminals_ready: true,
      bom_verification_ready: true,
      canonical_release_ready: true,
      realization_readiness: {
        required_component_count: 1,
        schematic_ready_component_count: 1,
        pending_external_evidence_component_ids: [],
      },
      realization_dependency_graph: {
        nodes: [{ node_id: "component:controller:schematic_contract", node_type: "schematic_contract", status: "ready" }],
        edges: [],
      },
      findings: [{
        id: "finding:verification",
        code: "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE",
        severity: "verification_required",
        progress_blocking: true,
        artifact_release_blocking: true,
        verification_required: true,
        advisory: false,
      }],
      selected_parts: [{
        id: "selected:controller",
        component_id: "controller",
        manufacturer: "Example",
        mpn: "CTRL-1",
        exact_part: "CTRL-1",
        datasheet_url: "https://example.invalid/ctrl.pdf",
        evidence_ids: ["evidence:ctrl"],
      }],
      physical_terminals: [{
        id: "terminal:controller:1",
        component_id: "controller",
        part_id: "selected:controller",
        physical_pin_number: "1",
        pin_name: "VCC",
        status: "document_supported",
      }],
      semantic_nets: [],
      deterministic_gates: [{ gate_id: "part_resolution_gate", status: "pass" }],
    },
  };

  const payload = buildSchematicGenerationPayload({
    requestId: "req_realization",
    workspaceId: "workspace_realization",
    userRequest: "Generate schematic",
    architecture,
  });

  // The compact helper can retain rendering state, but a normal generation
  // request must never authorize a physical resume from frontend state.
  const compact = compactArchitectureForSchematicRequest(architecture);
  assert.equal(compact.electrical_design.electrical_design_revision_id, "project:electrical_design:2:def");
  assert.equal(compact.electrical_design.selected_parts[0].mpn, "CTRL-1");
  assert.equal(payload.architecture.electrical_design, undefined);
  assert.equal(payload.resume_requested, false);
  assert.equal(payload.resume_checkpoint_id, undefined);
});

test("schematic auditor requests use compact state and compact source graph", async () => {
  const app = await readFile(new URL("../App.jsx", import.meta.url), "utf8");
  assert.match(app, /const baselineState = compactSchematicStateForApi\(stripFileReferences\(connectionWorkspaceState\)\)/);
  assert.match(app, /source_graph: baselineState\.sourceGraph \|\| \{\}/);
});

test("schematic generation resumes only from an explicit server checkpoint", () => {
  const architecture = {
    title: "Resume fixture",
    architecture_revision: 7,
    system_revision_id: "project:system_revision:7:abc",
    components: [{ id: "controller", label: "Controller", type: "Controller" }],
    connections: [],
    electrical_design: {
      architecture_revision: 7,
      electrical_design_revision_id: "frontend-lossy-ed:5",
      selected_parts: [{ component_id: "controller", exact_part: "STALE-CTRL" }],
    },
  };

  const payload = buildSchematicGenerationPayload({
    requestId: "req_resume",
    workspaceId: "workspace_resume",
    userRequest: "Continue schematic generation",
    architecture,
    resumeRequested: true,
    resumeCheckpointId: "realization:workspace_resume:abc123",
  });

  assert.equal(payload.architecture.electrical_design, undefined);
  assert.equal(payload.resume_requested, true);
  assert.equal(payload.resume_checkpoint_id, "realization:workspace_resume:abc123");
});

test("schematic assistant bounds long-lived progress history and throttles streamed working candidates", async () => {
  const assistant = await readFile(new URL("../ArchitectureAssistant.jsx", import.meta.url), "utf8");
  const app = await readFile(new URL("../App.jsx", import.meta.url), "utf8");

  assert.match(assistant, /MAX_PROGRESS_EVENTS = 240/);
  assert.match(assistant, /MAX_RENDERED_PROGRESS_EVENTS = 160/);
  assert.match(assistant, /SCHEMATIC_CANDIDATE_APPLY_THROTTLE_MS = 5000/);
  assert.match(assistant, /queueCandidate\(candidate\)/);
  assert.match(assistant, /resumeCheckpointId/);
  assert.match(app, /return merged\.slice\(-200\)/);
  assert.match(app, /canonicalArchitectureSource: compactArchitectureForSchematicRequest\(architecture \|\| \{\}\)/);
});
