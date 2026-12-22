import assert from "node:assert/strict";
import test from "node:test";
import {
  buildProjectChangeRequest,
  projectHasMechanicalArtifact,
  shouldTreatAsProjectChange,
  summarizeProjectWorkspace,
} from "./projectWorkspace.js";
import { summarizeChangeSynchronization } from "./projectWorkflow.js";

test("detects likely project changes without treating normal questions as mutations", () => {
  assert.equal(shouldTreatAsProjectChange("Replace the STM32 with an ESP32-S3"), true);
  assert.equal(shouldTreatAsProjectChange("What controller is currently selected?"), false);
  assert.equal(shouldTreatAsProjectChange("Explain the power budget", "change"), true);
  assert.equal(shouldTreatAsProjectChange("Replace the battery", "ask"), false);
});

test("summarizes the trusted baseline and downstream artifact queue", () => {
  const summary = summarizeProjectWorkspace({
    title: "Delivery Rover",
    revision: 12,
    architecture: {
      title: "Delivery Rover",
      components: [{ id: "controller" }],
      requirements: [
        { id: "runtime", statement: "Run for two hours", status: "accepted" },
        { id: "temperature", statement: "Operate at -20 C", status: "proposed" },
      ],
      artifact_statuses: {
        schematic: { status: "stale", reason: "Controller changed" },
      },
    },
    schematic: { schematicParts: [{ id: "U1" }] },
    virtualPrototype: { parts: [{ id: "battery" }] },
    softwareWorkspace: { files: { "main.c": "" } },
    validationSummary: { counts: { structural_blockers: 1 } },
  });

  assert.equal(summary.linked, true);
  assert.equal(summary.revision, 12);
  assert.equal(summary.acceptedRequirementCount, 1);
  assert.equal(summary.proposedRequirementCount, 1);
  assert.equal(summary.blockers, 1);
  assert.equal(summary.attentionArtifacts.some((artifact) => artifact.id === "schematic"), true);
});

test("includes uploaded project evidence in a bounded change request", () => {
  const request = buildProjectChangeRequest("Update the controller", [
    { attachment_id: "a1", filename: "schematic.pdf", summary: "Current STM32 power and pin map" },
  ]);
  assert.match(request, /Update the controller/);
  assert.match(request, /BEGIN_MAVERICK_UPLOADED_PROJECT_EVIDENCE/);
  assert.match(request, /schematic\.pdf/);
});


test("recognizes persisted mechanical design across prototype and CAD shapes", () => {
  assert.equal(projectHasMechanicalArtifact({ parts: [{ id: "frame" }] }), true);
  assert.equal(projectHasMechanicalArtifact({ completeness: { rendered_part_count: 12 } }), true);
  assert.equal(projectHasMechanicalArtifact({ cad_model: { features: [{ id: "frame_plate" }] } }), true);
  assert.equal(projectHasMechanicalArtifact({ model: { virtual_prototype: { parts: [{ id: "motor" }] } } }), true);
  assert.equal(projectHasMechanicalArtifact({ parts: [], cad_model: { features: [] } }), false);

  const summary = summarizeProjectWorkspace({
    architecture: { title: "Drone", components: [{ id: "fc" }], model: { virtual_prototype: { parts: [{ id: "frame" }] } } },
  });
  assert.equal(summary.artifacts.find((item) => item.id === "virtual_prototype")?.status, "current");
});

test("reconciles a committed Virtual Prototype when the persisted status still says not generated", () => {
  const summary = summarizeProjectWorkspace({
    revision: 2,
    architecture: {
      title: "FPV Drone",
      architecture_revision: 2,
      components: [{ id: "frame" }],
      artifact_statuses: {
        virtual_prototype: { status: "not_generated" },
      },
    },
    virtualPrototype: {
      parts: [{ id: "frame" }, { id: "battery" }],
      source_architecture_revision: 2,
      review_status: "current",
    },
  });

  const prototype = summary.artifacts.find((item) => item.id === "virtual_prototype");
  assert.equal(prototype?.exists, true);
  assert.equal(prototype?.status, "current");
  assert.equal(prototype?.sourceRevision, 2);
});

test("does not promote a preview-only Virtual Prototype to current", () => {
  const summary = summarizeProjectWorkspace({
    revision: 4,
    architecture: {
      title: "FPV Drone",
      architecture_revision: 4,
      components: [{ id: "frame" }],
      artifact_statuses: {
        virtual_prototype: { status: "not_generated" },
      },
    },
    virtualPrototype: {
      parts: [{ id: "frame" }],
      source_architecture_revision: 4,
      review_status: "requires_review",
      preview_only: true,
    },
  });

  assert.equal(
    summary.artifacts.find((item) => item.id === "virtual_prototype")?.status,
    "requires_review",
  );
});

test("marks an older generated artifact stale even when its saved status says current", () => {
  const summary = summarizeProjectWorkspace({
    revision: 5,
    architecture: {
      title: "FPV Drone",
      architecture_revision: 5,
      components: [{ id: "frame" }],
      artifact_statuses: {
        virtual_prototype: { status: "current", source_revision: 3 },
      },
    },
    virtualPrototype: {
      parts: [{ id: "frame" }],
      source_architecture_revision: 3,
      review_status: "current",
    },
  });

  assert.equal(
    summary.artifacts.find((item) => item.id === "virtual_prototype")?.status,
    "stale",
  );
});

test("a committed current-revision artifact clears a stale queue marker", () => {
  const summary = summarizeProjectWorkspace({
    revision: 7,
    architecture: {
      title: "FPV Drone",
      architecture_revision: 7,
      components: [{ id: "frame" }],
      artifact_statuses: {
        virtual_prototype: { status: "stale", source_revision: 6 },
      },
    },
    virtualPrototype: {
      parts: [{ id: "frame" }],
      source_architecture_revision: 7,
      review_status: "current",
    },
  });

  assert.equal(
    summary.artifacts.find((item) => item.id === "virtual_prototype")?.status,
    "current",
  );
});

test("the Changes queue completes after a committed Virtual Prototype update", () => {
  const summary = summarizeProjectWorkspace({
    revision: 8,
    architecture: {
      title: "FPV Drone",
      architecture_revision: 8,
      components: [{ id: "frame" }],
      artifact_statuses: {
        virtual_prototype: { status: "not_generated" },
      },
    },
    virtualPrototype: {
      parts: [{ id: "frame" }, { id: "battery" }],
      source_architecture_revision: 8,
      review_status: "current",
    },
  });
  const synchronization = summarizeChangeSynchronization(summary, {
    design_revision_after: 8,
    affected_artifacts: [{ artifact: "virtual_prototype" }],
  });

  assert.equal(synchronization.complete, true);
  assert.equal(synchronization.pendingArtifacts.length, 0);
});

test("canonical artifact manifest overrides a newer-looking React artifact copy", () => {
  const summary = summarizeProjectWorkspace({
    revision: 14,
    architecture: {
      title: "Revisioned project",
      architecture_revision: 14,
      components: [{ id: "legacy" }],
      artifact_statuses: {
        virtual_prototype: { status: "current", source_revision: 14 },
      },
      system_model: {
        revision: 14,
        system_revision_id: "proj:system_revision:14:new",
        components: [{ id: "canonical" }],
        requirements: [],
        interfaces: [],
        artifact_manifests: {
          virtual_prototype: {
            artifact_type: "virtual_prototype",
            artifact_revision_id: "vp:a3",
            system_revision_id: "proj:system_revision:12:old",
            source_revision: 12,
            status: "stale",
            generation_status: "complete",
            validation_status: "valid",
          },
        },
      },
    },
    virtualPrototype: {
      parts: [{ id: "frame" }],
      source_architecture_revision: 14,
      review_status: "current",
    },
  });

  const artifact = summary.artifacts.find((item) => item.id === "virtual_prototype");
  assert.equal(artifact.status, "stale");
  assert.equal(artifact.sourceRevision, 12);
  assert.equal(artifact.artifactRevisionId, "vp:a3");
});
