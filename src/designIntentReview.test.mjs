import assert from "node:assert/strict";
import test from "node:test";

import { postDesignIntentExtractionWithLegacyReview } from "./designIntent.js";

function response(status, payload) {
  return {
    status,
    ok: status >= 200 && status < 300,
    async json() { return payload; },
  };
}

test("legacy review retries once with only backend-supplied requirement ids after confirmation", async () => {
  const calls = [];
  const responses = [
    response(422, {
      ok: false,
      error_code: "legacy_design_intent_review_required",
      pending_existing_requirement_ids: ["req_old_power", "req_old_cost"],
      pending_existing_requirements: [
        { id: "req_old_power", statement: "Use the existing 24 V power input." },
        { id: "req_old_cost", statement: "Keep the existing cost ceiling." },
      ],
    }),
    response(200, { ok: true, design_intent_revision: { revision_id: "rev" } }),
  ];
  const fetcher = async (...args) => {
    calls.push(args);
    return responses.shift();
  };
  let confirmations = 0;
  let confirmationMessage = "";

  const result = await postDesignIntentExtractionWithLegacyReview({
    url: "/api/idea/requirements/extract",
    payload: { latest_message: "Continue the project." },
    fetcher,
    confirmReview: (message) => {
      confirmations += 1;
      confirmationMessage = message;
      return true;
    },
  });

  assert.equal(result.response.status, 200);
  assert.equal(confirmations, 1);
  assert.match(confirmationMessage, /Use the existing 24 V power input/);
  assert.match(confirmationMessage, /Keep the existing cost ceiling/);
  assert.equal(calls.length, 2);
  const retriedBody = JSON.parse(calls[1][1].body);
  assert.deepEqual(retriedBody.accepted_existing_requirement_ids, ["req_old_power", "req_old_cost"]);
});

test("legacy review never silently accepts authority when the user declines", async () => {
  let calls = 0;
  const fetcher = async () => {
    calls += 1;
    return response(422, {
      ok: false,
      error_code: "legacy_design_intent_review_required",
      pending_existing_requirement_ids: ["req_old"],
    });
  };

  await assert.rejects(
    postDesignIntentExtractionWithLegacyReview({
      url: "/api/idea/requirements/extract",
      payload: {},
      fetcher,
      confirmReview: () => false,
    }),
    (error) => error?.code === "LEGACY_DESIGN_INTENT_REVIEW_DECLINED",
  );
  assert.equal(calls, 1);
});

test("ordinary backend errors return without opening the legacy review", async () => {
  let confirmations = 0;
  const result = await postDesignIntentExtractionWithLegacyReview({
    url: "/api/idea/requirements/extract",
    payload: {},
    fetcher: async () => response(409, {
      ok: false,
      error_code: "design_intent_reference_invalid",
    }),
    confirmReview: () => {
      confirmations += 1;
      return true;
    },
  });

  assert.equal(result.response.status, 409);
  assert.equal(confirmations, 0);
});
