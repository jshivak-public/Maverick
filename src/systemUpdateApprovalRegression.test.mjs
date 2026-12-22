import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const chatUrl = new URL("./MaverickChat.jsx", import.meta.url);
const previewUrl = new URL("./SystemPatchPreview.jsx", import.meta.url);
const stylesUrl = new URL("./styles.css", import.meta.url);
const apiContractUrl = new URL("../backend/api_contract.py", import.meta.url);

test("Changes approval waits for the hidden Chat workflow to be ready and exposes failures", async () => {
  const source = await readFile(chatUrl, "utf8");
  assert.match(source, /if \(!systemPatchPreview \|\| systemPatchBusy \|\| !projectContext\?\.architecture\) return;/);
  assert.match(source, /handledWorkflowActionRef\.current = workflowActionRequest\.id;\s*void applyPendingSystemPatch\(\)/);
  assert.match(source, /systemPatchError/);
  assert.match(source, /System update failed/);
});

test("system patch apply and undo use the bounded workspace payload contract", async () => {
  const source = await readFile(apiContractUrl, "utf8");
  assert.match(source, /"\/api\/system\/patch\/apply": _spec\("POST", \*\*WORKSPACE_ROUTE_LIMITS\)/);
  assert.match(source, /"\/api\/system\/patch\/undo": _spec\("POST", \*\*WORKSPACE_ROUTE_LIMITS\)/);
});

test("Chat update controls and structured unresolved questions have dedicated presentation", async () => {
  const [preview, styles] = await Promise.all([
    readFile(previewUrl, "utf8"),
    readFile(stylesUrl, "utf8"),
  ]);
  assert.match(preview, /normalizeQuestionItem/);
  assert.match(preview, /System update failed\./);
  assert.match(styles, /\.idea-update-system-bar \{/);
  assert.match(styles, /\.system-patch-question-list li \{/);
  assert.match(styles, /\.idea-update-system-bar\.has-error/);
});
