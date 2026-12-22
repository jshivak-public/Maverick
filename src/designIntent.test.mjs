import assert from "node:assert/strict";
import test from "node:test";

import {
  DESIGN_INTENT_SCHEMA_VERSION,
  assertDesignIntentReference,
  attachDesignIntentReference,
  extractDesignIntentReference,
  hasCompleteDesignIntentReference,
  migrateLegacyDesignIntent,
  normalizeDesignIntentRevision,
  stableDesignIntentString,
  validateDesignIntentReference,
} from "./designIntent.js";

const committedRevision = {
  revision_id: "intent:project-7:rev-4",
  project_id: "project-7",
  source_message_ids: ["message-1", "message-2"],
  explicit_requirements: [{ id: "req-comms", statement: "Define communication between Linux and the MCU", confidence: 1 }],
  derived_obligations: [{
    id: "obl-transport",
    statement: "Provide bidirectional command and status transport",
    derived_from_requirement_ids: ["req-comms"],
    reason: "Communication requires command and status exchange.",
    confidence: 0.98,
    status: "accepted",
  }],
  constraints: [],
  prohibitions: [],
  preferences: [],
  assumptions: [],
  unresolved_decisions: [],
  architecture_decision_slots: [{
    id: "interprocessor_transport",
    capability_id: "processor_to_mcu_communication",
    required: true,
    allowed_options: ["usb_cdc", "uart", "can"],
  }],
  selected_decisions: [{
    id: "decision-usb",
    decision_slot_id: "interprocessor_transport",
    selected_option: "usb_cdc",
    satisfies_requirement_ids: ["req-comms"],
    satisfies_obligation_ids: ["obl-transport"],
  }],
  verification_obligations: [],
  required_domain_roles: ["compute", "controller"],
  source_traceability: [{ from_id: "decision-usb", to_id: "obl-transport", type: "satisfies" }],
  schema_version: DESIGN_INTENT_SCHEMA_VERSION,
  content_hash: "sha256:abcd1234",
  status: "committed",
  immutable: true,
};

test("normalizes a server revision and attaches one exact immutable request reference", () => {
  const normalized = normalizeDesignIntentRevision({ design_intent_revision: committedRevision });
  assert.equal(normalized.committed, true);
  assert.equal(normalized.immutable, true);
  assert.deepEqual(normalized.architecture_decision_slots[0].allowed_options, ["usb_cdc", "uart", "can"]);
  assert.equal(normalized.selected_decisions[0].decision_type, "derived_design_decision");
  assert.deepEqual(normalized.source_traceability[0].path, ["decision-usb", "obl-transport"]);

  const request = attachDesignIntentReference({ messages: [{ role: "user", content: "Generate it" }] }, normalized);
  assert.equal(request.design_intent_revision_id, committedRevision.revision_id);
  assert.equal(request.design_intent_content_hash, committedRevision.content_hash);
  assert.equal(request.design_intent_schema_version, DESIGN_INTENT_SCHEMA_VERSION);
  assert.deepEqual(request.design_intent_reference, extractDesignIntentReference(normalized));
  assert.equal(hasCompleteDesignIntentReference(request), true);
});

test("preserves a canonical content-addressed server revision byte-for-byte for inline reuse", () => {
  const canonical = {
    revision_id: "project-7:design_intent:aaaaaaaaaaaaaaaa",
    project_id: "project-7",
    source_message_ids: ["message-1"],
    explicit_requirements: [{
      id: "req_status",
      requirement_kind: "explicit",
      statement: "Provide a local status indicator.",
      subject: "functional_capability",
      operator: "supports",
      value: "local status indicator",
      unit: "none",
      tolerance: null,
      category: "functional",
      priority: "required",
      source: "user",
      status: "accepted",
      required: true,
      minimum_quantity: 1,
      verification_method: "functional_test",
      acceptance_criteria: {},
      source_message_ids: ["message-1"],
    }],
    derived_obligations: [],
    constraints: [],
    prohibitions: [],
    preferences: [],
    assumptions: [],
    unresolved_decisions: [],
    architecture_decision_slots: [],
    selected_decisions: [],
    verification_obligations: [],
    required_domain_roles: [],
    source_traceability: [],
    schema_version: DESIGN_INTENT_SCHEMA_VERSION,
    content_hash: "a".repeat(64),
    coverage_report: { valid: true },
  };

  const normalized = normalizeDesignIntentRevision(canonical);
  assert.deepEqual(normalized.explicit_requirements, canonical.explicit_requirements);
  assert.equal("evidence_state" in normalized.explicit_requirements[0], false);
  assert.equal("confidence" in normalized.explicit_requirements[0], false);

  const request = attachDesignIntentReference({
    messages: [{ role: "user", content: "Explain it" }],
    design_intent_revision: normalized,
  }, normalized);
  assert.deepEqual(request.design_intent_revision, canonical);
});

test("strict reference validation rejects every missing authority field", () => {
  const validation = validateDesignIntentReference({
    design_intent_revision_id: committedRevision.revision_id,
  }, committedRevision);
  assert.equal(validation.ok, false);
  assert.equal(validation.complete, false);
  assert.deepEqual(validation.errors.map((item) => item.code), [
    "DESIGN_INTENT_CONTENT_HASH_MISSING",
    "DESIGN_INTENT_SCHEMA_VERSION_MISSING",
  ]);
  assert.throws(
    () => assertDesignIntentReference({}, committedRevision),
    (error) => error.code === "DESIGN_INTENT_REVISION_ID_MISSING",
  );
});

test("stale revision IDs fail clearly even when the other reference fields match", () => {
  const request = {
    design_intent_revision_id: "intent:project-7:rev-3",
    design_intent_content_hash: committedRevision.content_hash,
    design_intent_schema_version: committedRevision.schema_version,
  };
  const validation = validateDesignIntentReference(request, committedRevision);
  assert.equal(validation.ok, false);
  assert.equal(validation.stale, true);
  assert.equal(validation.errors[0].code, "DESIGN_INTENT_REVISION_STALE");
});

test("hash and schema mismatches are distinct from stale revision detection", () => {
  const request = {
    design_intent_revision_id: committedRevision.revision_id,
    design_intent_content_hash: "sha256:different",
    design_intent_schema_version: "0.9",
  };
  const validation = validateDesignIntentReference(request, committedRevision);
  assert.equal(validation.ok, false);
  assert.equal(validation.stale, false);
  assert.equal(validation.mismatched, true);
  assert.deepEqual(validation.errors.map((item) => item.code), [
    "DESIGN_INTENT_CONTENT_HASH_MISMATCH",
    "DESIGN_INTENT_SCHEMA_VERSION_MISMATCH",
  ]);
});

test("legacy requirements migrate deterministically without inventing verification", () => {
  const legacy = {
    project_id: "legacy-robot",
    schema_version: 4,
    requirements: [
      {
        id: "req-stability",
        statement: "Continue stable motor control if Linux crashes",
        inferred: false,
        inference_kind: "explicit",
        confidence: 0.96,
        evidence: [{ source: "message", message_id: "message-9" }],
        evidence_state: "verified",
      },
      {
        id: "obl-heartbeat",
        statement: "Monitor command heartbeat and freshness",
        inferred: true,
        derived_from_requirement_ids: ["req-stability"],
        inference_reason: "Crash-safe control requires loss detection.",
        confidence: 0.73,
      },
    ],
    assumptions: ["Use a conservative command timeout until testing establishes the final value."],
    decision_slots: [{ id: "transport", capability_id: "processor_to_mcu", options: ["usb_cdc", "uart"] }],
    architecture_decisions: [{ id: "pick-uart", slot_id: "transport", value: "uart", requirement_ids: ["req-stability"] }],
    traceability: [{ source: "pick-uart", target: "obl-heartbeat", kind: "supports" }],
  };

  const first = migrateLegacyDesignIntent(legacy, { sourceMessageIds: ["message-9"] });
  const second = migrateLegacyDesignIntent(legacy, { sourceMessageIds: ["message-9"] });
  assert.equal(first.revision_id, second.revision_id);
  assert.equal(first.content_hash, second.content_hash);
  assert.equal(stableDesignIntentString(first), stableDesignIntentString(second));
  assert.equal(first.commit_status, "migration_candidate");
  assert.equal(first.committed, false);
  assert.equal(first.explicit_requirements[0].confidence, 0.96);
  assert.deepEqual(first.explicit_requirements[0].evidence, legacy.requirements[0].evidence);
  assert.equal(first.explicit_requirements[0].evidence_state, "migrated_unverified");
  assert.equal(first.explicit_requirements[0].confidence_state, "migrated_unverified");
  assert.deepEqual(first.derived_obligations[0].derived_from_requirement_ids, ["req-stability"]);
  assert.equal(first.derived_obligations[0].status, "requires_confirmation");
  assert.deepEqual(first.architecture_decision_slots[0].allowed_options, ["usb_cdc", "uart"]);
  assert.equal(first.selected_decisions[0].selected_option, "uart");
  assert.equal(first.source_traceability[0].relationship, "supports");
  assert.throws(
    () => attachDesignIntentReference({}, first),
    (error) => error.code === "DESIGN_INTENT_REVISION_UNCOMMITTED",
  );
});

