import assert from "node:assert/strict";
import test from "node:test";

import {
  architectureToCanvas,
  canonicalArchitectureProjection,
  normalizeEdge,
  summarizeArchitectureValidation,
} from "./architectureUtils.js";

function starterArchitecture(overrides = {}) {
  return {
    title: "Generic architecture",
    materials: [
      { id: "controller", name: "Controller board", category: "Controller", quantity: 1 },
      { id: "input", name: "Input module", category: "Sensor", quantity: 1 },
      { id: "driver", name: "Driver module", category: "Driver", quantity: 1 },
      { id: "output", name: "Output module", category: "Actuator", quantity: 2 },
      { id: "power", name: "Power source", category: "Power Source", quantity: 1 },
      { id: "frame", name: "Support frame", category: "Mechanical Structure", quantity: 1 },
    ],
    components: [
      { id: "controller", label: "Main controller", type: "Controller", layer: "compute", part_id: "controller", interfaces: ["control"], pins: [] },
      { id: "input", label: "Input module", type: "Sensor", layer: "sensor", part_id: "input", interfaces: ["signal"], pins: [] },
      { id: "driver", label: "Driver module", type: "Driver", layer: "actuator", part_id: "driver", interfaces: ["control"], pins: [] },
      { id: "output", label: "Output module", type: "Actuator", layer: "actuator", part_id: "output", quantity: 2, interfaces: ["load"], pins: [] },
      { id: "power", label: "Power source", type: "Power Source", layer: "power", part_id: "power", interfaces: ["power"], pins: [] },
      { id: "frame", label: "Support frame", type: "Mechanical Structure", layer: "mechanical", part_id: "frame", interfaces: ["mount"], pins: [] },
    ],
    connections: [
      { id: "input_to_controller", from: "input", to: "controller", kind: "signal", wire_kind: "data", label: "Verbose signal endpoint", interface: "raw signal endpoint" },
      { id: "controller_to_driver", from: "controller", to: "driver", kind: "control", wire_kind: "data", label: "Control link" },
      { id: "driver_to_output", from: "driver", to: "output", kind: "mechanical", wire_kind: "mechanical", label: "Mechanical drive" },
      { id: "power_to_controller", from: "power", to: "controller", kind: "resource", wire_kind: "power", label: "Power rail" },
    ],
    ...overrides,
  };
}

test("architectureToCanvas centers the controller and places functional zones", () => {
  const canvas = architectureToCanvas(starterArchitecture());
  const byId = Object.fromEntries(canvas.components.map((component) => [component.id, component]));

  assert.equal(byId.controller.is_coordinator, true);
  assert.equal(byId.controller.x, 0);
  assert.equal(byId.controller.y, 0);
  assert.equal(byId.controller.layout_zone, "center");
  assert.equal(byId.input.layout_zone, "input");
  assert.equal(byId.driver.layout_zone, "process");
  assert.equal(byId.output.layout_zone, "output");
  assert.equal(byId.power.layout_zone, "power");
  assert.equal(byId.frame.layout_zone, "structure");
});

test("architectureToCanvas keeps repeated identical components grouped by quantity", () => {
  const canvas = architectureToCanvas(starterArchitecture());
  const output = canvas.components.find((component) => component.id === "output");

  assert.equal(output.quantity, 2);
  assert.equal(canvas.components.filter((component) => component.id.startsWith("output")).length, 1);
});

test("architectureToCanvas prefers meaningful inline edge labels and preserves detail", () => {
  const canvas = architectureToCanvas(starterArchitecture());
  const edge = canvas.edges.find((item) => item.id === "input_to_controller");

  assert.equal(edge.show_inline_label, false);
  assert.equal(edge.label, "Verbose signal endpoint");
  assert.equal(edge.detailed_label, "Verbose signal endpoint");
  assert.equal(edge.interface, "raw signal endpoint");
});

test("architectureToCanvas makes inline labels opt-in", () => {
  const canvas = architectureToCanvas(starterArchitecture({
    connections: [
      { id: "input_to_controller", from: "input", to: "controller", kind: "signal", wire_kind: "data", label: "Signal", show_inline_label: true },
    ],
  }));
  assert.equal(canvas.edges[0].show_inline_label, true);
});

test("architectureToCanvas prefers display_graph and skips invalid endpoints", () => {
  const canvas = architectureToCanvas({
    components: [
      { id: "raw_only", label: "Raw only", type: "Controller" },
    ],
    display_graph: {
      nodes: [
        { id: "source", label: "Source", type: "Power Source", layer: "power" },
        { id: "driver", label: "Driver", type: "Driver", layer: "actuator" },
      ],
      edges: [
        { id: "source_to_driver", from: "source", to: "driver", kind: "power", wire_kind: "power" },
        { id: "bad_endpoint", from: "source", to: "missing", kind: "power", wire_kind: "power" },
      ],
      diagnostics: {
        skipped_edges: [{ id: "backend_skipped", from: "ghost", to: "source" }],
        missing_endpoints: [{ id: "backend_missing", from: "ghost", to: "source" }],
        isolated_nodes: [{ id: "driver", label: "Driver" }],
        structural_blockers: ["Missing edge endpoint after cleanup: backend_missing."],
        review_only_warnings: ["Confirm datasheet current rating."],
      },
    },
  });

  assert.equal(canvas.components.some((component) => component.id === "raw_only"), false);
  assert.equal(canvas.edges.length, 1);
  assert.equal(canvas.edges[0].from, "source");
  assert.equal(canvas.edges[0].to, "driver");
  assert.equal(canvas.diagnostics.skippedEdges.length, 2);
  assert.equal(canvas.diagnostics.missingEdgeEndpoints.length, 1);
  assert.equal(canvas.diagnostics.isolatedVisibleNodes.length, 1);
  assert.deepEqual(canvas.diagnostics.structuralBlockers, ["Missing edge endpoint after cleanup: backend_missing."]);
  assert.deepEqual(canvas.diagnostics.reviewOnlyWarnings, ["Confirm datasheet current rating."]);
  assert.equal(canvas.diagnostics.edgeDegreeMap.source, 1);
});

test("architectureToCanvas does not crash on malformed support edges", () => {
  const canvas = architectureToCanvas(starterArchitecture({
    connections: [
      { id: "loose_tool_edge", from: "power", to: "soldering_iron", kind: "power", wire_kind: "power" },
      { id: "missing_from", to: "controller", kind: "data", wire_kind: "data" },
      null,
    ],
  }));

  assert.equal(canvas.edges.length, 0);
  assert.equal(canvas.diagnostics.skippedEdges.length, 3);
});

test("architectureToCanvas returns finite component positions and valid edge endpoints", () => {
  const canvas = architectureToCanvas(starterArchitecture());
  const ids = new Set(canvas.components.map((component) => component.id));

  canvas.components.forEach((component) => {
    assert.equal(Number.isFinite(component.x), true);
    assert.equal(Number.isFinite(component.y), true);
  });

  canvas.edges.forEach((edge) => {
    assert.equal(ids.has(edge.from), true);
    assert.equal(ids.has(edge.to), true);
  });
});

test("normalizeEdge corrects stale generic power classes when net or pin evidence identifies ground", () => {
  const normalized = normalizeEdge({
    id: "return_wire",
    from: "source",
    to: "controller",
    kind: "power",
    connection_class: "positive_power",
    net_name: "GND",
    from_pin: "-",
    to_pin: "VSS",
  });
  assert.equal(normalized.connection_class, "ground");
  assert.equal(normalized.semantic_connection_class, "ground");
});

test("normalizeEdge preserves first-class engineering relation type while deriving its display class", () => {
  const thermal = normalizeEdge({
    id: "heatsink_to_compute",
    from: "heatsink",
    to: "compute",
    relationship_type: "thermal_interface",
  });
  const safety = normalizeEdge({
    id: "estop_to_disable",
    from: "estop",
    to: "driver_disable",
    relationship_type: "safety_dependency",
  });
  assert.equal(thermal.relationship_type, "thermal_interface");
  assert.equal(thermal.kind, "mechanical");
  assert.equal(safety.relationship_type, "safety_dependency");
  assert.equal(safety.kind, "dependency");
});

test("summarizeArchitectureValidation maps the four backend classes to exact statuses", () => {
  const blocked = summarizeArchitectureValidation({
    design_status: "buildable_draft",
    structural_blockers: [
      "Missing required power path.",
      "Driver has no load/output path.",
    ],
    verification_items: ["Confirm the regulator current rating."],
    advisories: [],
    informational: [],
  });
  assert.equal(blocked.status, "needs_structural_fix");
  assert.equal(blocked.label, "Needs structural fix");
  assert.equal(
    blocked.description,
    "2 blocking issues must be resolved before this architecture is buildable."
  );

  const verification = summarizeArchitectureValidation({
    structural_blockers: [],
    verification_items: [
      "Confirm the amplifier load rating.",
      "Confirm the regulator current margin.",
      "Confirm the connector pinout.",
    ],
    advisories: [],
    informational: [],
  });
  assert.equal(verification.status, "needs_verification");
  assert.equal(verification.label, "Needs verification");
  assert.equal(
    verification.description,
    "3 part ratings or interfaces must be confirmed before building."
  );

  const buildable = summarizeArchitectureValidation({
    structural_blockers: [],
    verification_items: [],
    advisories: ["Optional ventilation may improve thermal margin."],
    informational: ["Bench supply is user-owned."],
  });
  assert.equal(buildable.status, "buildable_draft");
  assert.equal(buildable.label, "Buildable draft");
  assert.equal(
    buildable.description,
    "No structural blockers detected. Review normal safety notes before assembly."
  );
});

test("summarizeArchitectureValidation preserves build-time tests and ready-for-checks status", () => {
  const pendingChecks = summarizeArchitectureValidation({
    design_status: "buildable_draft",
    structural_blockers: [],
    verification_items: [],
    build_time_tests: [
      {
        id: "regulator_output_measurement",
        severity: "build_time_test",
        subject_id: "regulator",
        message: "Measure the regulator output before connecting the load.",
      },
      "Perform the first-power-up current-limit check.",
    ],
    advisories: [],
    informational: [],
  });
  assert.equal(pendingChecks.status, "ready_for_build_checks");
  assert.equal(pendingChecks.label, "Ready for build checks");
  assert.equal(pendingChecks.counts.build_time_tests, 2);
  assert.equal(pendingChecks.issuesBySeverity.build_time_tests.length, 2);
  assert.match(pendingChecks.description, /2 physical build-time checks remain pending/);

  const explicitBackendStatus = summarizeArchitectureValidation({
    design_status: "ready_for_build_checks",
    structural_blockers: [],
    verification_items: [],
    advisories: [],
    informational: [],
  });
  assert.equal(explicitBackendStatus.status, "ready_for_build_checks");
  assert.equal(explicitBackendStatus.counts.build_time_tests, 0);

  const verificationStillWins = summarizeArchitectureValidation({
    design_status: "ready_for_build_checks",
    structural_blockers: [],
    verification_items: ["Confirm the selected connector pinout."],
    build_time_tests: ["Measure the assembled rail."],
    advisories: [],
    informational: [],
  });
  assert.equal(verificationStillWins.status, "needs_verification");
});

test("summarizeArchitectureValidation preserves backend blocker counts without promoting frontend diagnostics", () => {
  const summary = summarizeArchitectureValidation({
    blocked: true,
    design_status: "needs_structural_fix",
    structural_blockers: [],
    verification_items: ["Confirm the user-supplied amplifier supports the load."],
    severity_counts: {
      structural_blockers: 4,
      verification_items: 1,
    },
    display_graph: {
      diagnostics: {
        structural_blockers: ["Stale display-only blocker."],
        isolated_nodes: [{ id: "optional_cover" }],
        missing_endpoints: [{ id: "frontend_only_edge" }],
      },
    },
  });

  assert.equal(summary.status, "needs_structural_fix");
  assert.equal(summary.counts.structural_blockers, 4);
  assert.equal(summary.counts.verification_items, 1);
});

test("summarizeArchitectureValidation preserves critical metadata as a structural blocker", () => {
  const summary = summarizeArchitectureValidation({
    validation_issues: [{
      id: "transport_trace_missing",
      severity: "critical",
      rule_id: "COMPILER.UNRELATED_FUNCTION_PRESENT",
      root_cause_id: "incomplete_transport_trace",
      repair_strategy: "topology_regeneration",
      traceability_path: ["usb_bridge", "decision_transport", "obl_interprocessor_link"],
      subject_id: "usb_bridge",
      message: "The transport bridge is missing its final requirement edge.",
    }],
  });

  assert.equal(summary.status, "needs_structural_fix");
  assert.equal(summary.counts.structural_blockers, 1);
  assert.equal(summary.issues[0].ruleId, "COMPILER.UNRELATED_FUNCTION_PRESENT");
  assert.equal(summary.issues[0].rootCauseId, "incomplete_transport_trace");
  assert.equal(summary.issues[0].repairStrategy, "topology_regeneration");
  assert.deepEqual(summary.issues[0].traceabilityPath, ["usb_bridge", "decision_transport", "obl_interprocessor_link"]);
});

test("summarizeArchitectureValidation deduplicates, caps priorities, counts, and groups by subject", () => {
  const summary = summarizeArchitectureValidation({
    components: [
      { id: "external_amp", label: "External amplifier" },
      { id: "enclosure", label: "Speaker enclosure" },
      { id: "regulator", label: "5 V regulator" },
      { id: "controller", label: "Main controller" },
      { id: "phone", label: "User phone" },
    ],
    validation_issues: [
      {
        id: "generic_amp_check",
        severity: "verification",
        category: "electrical_compatibility",
        subject_type: "component",
        subject_id: "external_amp",
        message: "Check amplifier compatibility.",
        required_fields: ["minimum_load_ohms", "continuous_output_w"],
      },
      {
        id: "external_load_compatibility",
        severity: "verification",
        category: "electrical_compatibility",
        subject_type: "component",
        subject_id: "external_amp",
        message: "Confirm the user-supplied amplifier supports a 4-ohm load and safe continuous output power.",
        required_fields: ["continuous_output_w", "minimum_load_ohms"],
        evidence: ["Speaker nominal impedance is 4 ohms."],
      },
      {
        id: "enclosure_volume",
        severity: "verification",
        category: "mechanical_fit",
        subject_type: "component",
        subject_id: "enclosure",
        message: "Calculate enclosure volume from the selected driver parameters.",
        required_fields: ["internal_volume_l"],
      },
      {
        id: "regulator_current",
        severity: "verification",
        category: "power_budget",
        subject_type: "component",
        subject_id: "regulator",
        message: "Confirm the regulator continuous-current margin.",
        required_fields: ["continuous_current_a"],
      },
      {
        id: "emi_layout",
        severity: "advisory",
        category: "best_practice",
        subject_type: "subsystem",
        subject_id: "controller",
        message: "Keep high-current switching loops compact.",
      },
      {
        id: "external_source",
        severity: "informational",
        category: "external",
        subject_type: "component",
        subject_id: "phone",
        message: "The phone is external/user-supplied equipment.",
      },
    ],
  });

  assert.deepEqual(summary.counts, {
    structural_blockers: 0,
    verification_items: 3,
    build_time_tests: 0,
    advisories: 1,
    informational: 1,
  });
  assert.equal(summary.issues.length, 5);
  assert.equal(summary.priorityIssues.length, 3);
  assert.equal(summary.hiddenIssueCount, 2);
  assert.equal(
    summary.priorityIssues.every((issue) => issue.severity === "verification_items"),
    true
  );

  const amplifierGroup = summary.groups.find((group) => group.label === "External amplifier");
  assert.ok(amplifierGroup);
  assert.equal(amplifierGroup.issues.length, 1);
  assert.match(amplifierGroup.issues[0].message, /4-ohm load/);
});

test("summarizeArchitectureValidation keeps legacy review warnings as verification fallback", () => {
  const summary = summarizeArchitectureValidation({
    display_graph: {
      diagnostics: {
        structural_blockers: [],
        review_only_warnings: ["Confirm the selected module pinout."],
      },
    },
  });

  assert.equal(summary.status, "needs_verification");
  assert.equal(summary.counts.verification_items, 1);
});

test("architectureToCanvas renders the canonical revision instead of divergent compatibility copies", () => {
  const result = architectureToCanvas({
    components: [{ id: "legacy", label: "Legacy", type: "Controller" }],
    connections: [],
    display_graph: {
      nodes: [{ id: "display_stale", label: "Stale display graph" }],
      edges: [],
    },
    system_model: {
      revision: 12,
      system_revision_id: "proj:system_revision:12:abc",
      components: [
        { id: "canonical_source", label: "Canonical source", type: "Power Source", layer: "power" },
        { id: "canonical_load", label: "Canonical load", type: "Controller", layer: "compute" },
      ],
      interfaces: [
        { id: "canonical_power", from_component_id: "canonical_source", to_component_id: "canonical_load", interface_type: "power", rail_name: "5V" },
      ],
      requirements: [],
      verification_items: [],
      artifact_manifests: {},
    },
  });

  assert.deepEqual(new Set(result.components.map((item) => item.id)), new Set(["canonical_source", "canonical_load"]));
  assert.equal(result.edges[0].from, "canonical_source");
  assert.equal(result.edges[0].to, "canonical_load");
});

test("summarizeArchitectureValidation exposes canonical complete only when every gate passes", () => {
  const summary = summarizeArchitectureValidation({
    design_status: "architecture_complete",
    structural_blockers: [],
    verification_items: [],
    canonical_completion_gate: {
      complete: true,
      blocker_count: 0,
      error_count: 0,
      all_must_requirements_have_implementation: true,
      all_must_requirements_have_verification: true,
      canonical_model_schema_valid: true,
    },
  });
  assert.equal(summary.status, "architecture_complete");
  assert.equal(summary.label, "Architecture complete");
});

test("summarizeArchitectureValidation keeps downstream work blocked when canonical gate fails", () => {
  const summary = summarizeArchitectureValidation({
    design_status: "architecture_has_unresolved_blockers",
    structural_blockers: [],
    verification_items: [],
    canonical_completion_gate: {
      complete: false,
      blocker_count: 1,
      error_count: 0,
      all_must_requirements_have_implementation: false,
      all_must_requirements_have_verification: true,
      canonical_model_schema_valid: true,
    },
  });
  assert.equal(summary.status, "architecture_has_unresolved_blockers");
  assert.equal(summary.label, "Architecture has unresolved blockers");
});

test("canonicalArchitectureProjection uses canonical electrical connections and BOM IDs", () => {
  const projected = canonicalArchitectureProjection({
    components: [{ id: "legacy" }],
    connections: [{ id: "legacy_edge", from: "legacy", to: "legacy" }],
    canonical_model: {
      project_id: "project-canonical",
      revision: 3,
      components: [
        { id: "CMP-A", name: "Controller", category: "microcontroller" },
        { id: "CMP-B", name: "Sensor", category: "sensor" },
      ],
      bom_items: [
        { id: "CMP-A", component_id: "CMP-A", exact_part: "Vendor A1" },
        { id: "CMP-B", component_id: "CMP-B", exact_part: "Vendor B1" },
      ],
      electrical_connections: [{
        id: "CONN-1",
        source_component_id: "CMP-A",
        source_pin: "PB7",
        destination_component_id: "CMP-B",
        destination_pin: "SDA",
        net_name: "I2C1_SDA",
        connection_type: "signal",
        protocol: "i2c",
      }],
      interfaces: [],
      completion_gate: { complete: true },
    },
  });
  assert.equal(projected.components[0].id, "CMP-A");
  assert.equal(projected.connections[0].from, "CMP-A");
  assert.equal(projected.connections[0].to, "CMP-B");
  assert.equal(projected.connections[0].label, "I2C1_SDA");
  assert.deepEqual(projected.materials.map((item) => item.id), ["CMP-A", "CMP-B"]);
});
