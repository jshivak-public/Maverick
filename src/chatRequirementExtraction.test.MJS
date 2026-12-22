import assert from "node:assert/strict";
import { mergeExtractedRequirements, requirementMergeKey } from "./chatRequirementExtraction.js";

const base = {
  architecture_revision: 3,
  requirements: [{ id: "req_runtime", statement: "Operate for two hours", subject: "operating_runtime", operator: ">=", value: 2, unit: "hour", status: "accepted" }],
  system_model: { requirements: [] },
  system_map: { version: 1, nodes: [] },
};

const result = mergeExtractedRequirements(base, [
  { id: "req_runtime_duplicate", statement: "Two hour runtime", subject: "operating_runtime", operator: ">=", value: 2, unit: "hour", inference_kind: "explicit" },
  { id: "req_outdoor", statement: "Operate outdoors", subject: "operating_environment", operator: "includes", value: "outdoor", unit: "none", inference_kind: "implied", confidence: .74 },
], { revision: 3 });

assert.equal(result.added.length, 1);
assert.equal(result.architecture.requirements.length, 2);
assert.equal(result.architecture.requirements[1].status, "proposed");
assert.equal(result.architecture.requirements[1].source, "user");
assert.equal(result.architecture.requirements[1].provenance, "user_derived");
assert.equal(result.architecture.system_model.requirements.length, 2);
assert.equal(result.architecture.system_map.nodes.length, 1);
assert.equal(requirementMergeKey(result.architecture.requirements[0]), "operating_runtime|>=|2|hour");
console.log("chat requirement extraction tests passed");
