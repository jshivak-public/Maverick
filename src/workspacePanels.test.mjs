import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const appPath = new URL("./App.jsx", import.meta.url);
const assistantPath = new URL("./ArchitectureAssistant.jsx", import.meta.url);
const auditorPath = new URL("./ArchitectureAuditorPanel.jsx", import.meta.url);
const nanoPath = new URL("./ArduinoNanoPage.jsx", import.meta.url);
const stylesPath = new URL("./styles.css", import.meta.url);
const schematicPromptPath = new URL("./schematic/schematicPrompt.js", import.meta.url);

test("architecture auditor is embedded in Maverick Agent while categorized issues stay under Blockers", async () => {
  const app = await readFile(appPath, "utf8");
  const assistant = await readFile(assistantPath, "utf8");
  assert.equal(app.includes('label: "Auditor agent"'), false);
  assert.match(app, /label: "Blockers and audit"/);
  assert.match(app, /<IssueFoldersPanel/);
  assert.match(assistant, /ArchitectureReviewAgentCard/);
  assert.match(assistant, /Working architecture — automatic repair in progress/);
  assert.match(assistant, /Retry automatic repair/);
});

test("build order and schematic nets are first-class left workspace blocks", async () => {
  const app = await readFile(appPath, "utf8");
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(app, /id: "build", label: "Build order"/);
  assert.match(app, /<WorkspaceBuildOrderPanel/);
  assert.match(app, /id: "nets", label: "Nets"/);
  assert.match(app, /<SchematicNetsPanel/);
  assert.equal(assistant.includes("<AssistantBuildOrder"), false);
});

test("net editing is selected from the left Nets block instead of the trace context menu or bottom dock", async () => {
  const app = await readFile(appPath, "utf8");
  const nano = await readFile(nanoPath, "utf8");
  assert.match(app, /netEditorActive=\{sidebarOpen && schematicSidebarTab === "nets"\}/);
  assert.match(nano, /onNetInspectorChange/);
  assert.match(nano, /onNetControllerReady/);
  assert.equal(nano.includes("Nets…"), false);
  assert.equal(nano.includes('toggleDockPanel("nets")'), false);
});

test("schematic evidence review exposes live timer state and its issues are supplied to Blockers", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /busyStartedAt/);
  assert.match(app, /fallbackStartedAtRef/);
  assert.match(app, /window\.setInterval\(update, 1000\)/);
  assert.match(app, /evidenceIssues=\{schematicEvidence\?\.reviewIssues \|\| \[\]\}/);
  assert.match(app, /verifyStartedAt=\{schematicEvidence\?\.busyStartedAt \|\| 0\}/);
  assert.match(app, /schematic-evidence-agent-icon/);
  assert.equal(app.includes('<section className="schematic-evidence-agent-intro">\n        <MaverickMark'), false);
});

test("architecture auditor keeps proposals visible and treats approval chat as apply", async () => {
  const app = await readFile(appPath, "utf8");
  const auditor = await readFile(auditorPath, "utf8");
  assert.match(auditor, /isAuditorApprovalIntent/);
  assert.match(auditor, /onApplyChatProposal\?\.\(auditor\.pendingProposal, \{ approvalMessage: value \}\)/);
  assert.match(app, /pendingProposal = payload\.operation/);
  assert.match(app, /normalized\.pendingProposal/);
  assert.match(app, /Applied the approved bounded repair and re-ran the architecture audit/);
});

test("architecture auditor surfaces apply failures and committed warnings in the chat", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /I could not apply the proposed change:/);
  assert.match(app, /pendingProposal: proposal/);
  assert.match(app, /committed_with_warnings/);
  assert.match(app, /all resulting findings remain visible under Blockers and audit/);
});

test("auditor activity timers are shared by Blockers and the embedded Maverick Agent", async () => {
  const app = await readFile(appPath, "utf8");
  const assistant = await readFile(assistantPath, "utf8");
  const issuePanel = await readFile(new URL("./IssueFoldersPanel.jsx", import.meta.url), "utf8");
  assert.match(app, /auditStartedAt=\{auditorChatStartedAt \|\| 0\}/);
  assert.match(app, /auditActivityLabel=\{auditorActivityLabel\}/);
  assert.match(app, /architectureAuditorActivityLabel=\{auditorActivityLabel\}/);
  assert.match(assistant, /auditActivityLabel \|\| "Reviewing architecture"/);
  assert.match(issuePanel, /Activity continues while you move between Maverick sections/);
  assert.match(issuePanel, /window\.setInterval\(update, 1000\)/);
});


test("architecture view switching lives in a compact left-rail box instead of the canvas HUD", async () => {
  const app = await readFile(appPath, "utf8");
  const styles = await readFile(stylesPath, "utf8");
  assert.match(app, /className="workspace-architecture-view-switch"/);
  assert.match(app, /onArchitectureViewModeChange\("system_map"\)/);
  assert.match(app, /onArchitectureViewModeChange\("electrical_detail"\)/);
  assert.equal(app.includes('className="hud architecture-view-switch"'), false);
  assert.match(styles, /\.workspace-architecture-view-switch/);
  assert.equal(styles.includes(".architecture-view-switch"), false);
});

test("architecture auditor renders dry-run proven redesign choices before approval", async () => {
  const app = await readFile(appPath, "utf8");
  const auditor = await readFile(auditorPath, "utf8");
  assert.match(auditor, /auditor\.pendingDecision/);
  assert.match(auditor, /Review this redesign/);
  assert.match(auditor, /onSelectDecision/);
  assert.match(app, /selectArchitectureAuditorRedesign/);
  assert.match(app, /const pendingDecision = payload\.decision_request/);
  assert.match(app, /"architecture_patch"/);
});

test("architecture to schematic generation uses a personalized project-specific prompt and partial recovery", async () => {
  const app = await readFile(appPath, "utf8");
  const assistant = await readFile(assistantPath, "utf8");
  const schematicPrompt = await readFile(schematicPromptPath, "utf8");
  assert.match(app, /personalizedPrompt/);
  assert.match(schematicPrompt, /current architecture has these blockers/i);
  assert.match(schematicPrompt, /safe grounded portion/i);
  assert.match(assistant, /formatSchematicGenerationOutcome/);
  assert.match(assistant, /Proposed architecture changes:/);
  assert.match(assistant, /generated\.can_commit === true/);
  assert.match(assistant, /generated\.status === "complete_reviewable"/);
});

test("schematic evidence review exposes architecture redesign decisions when no local typed edit is safe", async () => {
  const app = await readFile(appPath, "utf8");
  assert.match(app, /requiresArchitectureChange/);
  assert.match(app, /Review in Architecture/);
  assert.match(app, /smallest architecture redesign/);
  assert.match(app, /setArchitectureSidebarTab\("auditor"\)/);
});

test("architecture conversion is a dedicated left-rail menu with schematic, prototype, and software choices", async () => {
  const app = await readFile(appPath, "utf8");
  const assistant = await readFile(assistantPath, "utf8");
  assert.match(app, /id: "convert", label: "Convert"/);
  assert.match(app, /Convert to Schematic/);
  assert.match(app, /Convert to Virtual Prototype/);
  assert.match(app, /Convert to Software Workspace/);
  assert.match(app, /queueSoftwareWorkspaceGeneration/);
  assert.match(app, /queueVirtualPrototypeGeneration/);
  assert.equal(assistant.includes("assistant-schematic-action"), false);
});

test("Virtual Prototype owns its workspace tools and dedicated Agent and Advisor", async () => {
  const app = await readFile(appPath, "utf8");
  const assistant = await readFile(new URL("./VirtualPrototypeAssistant.jsx", import.meta.url), "utf8");
  assert.match(app, /prototype-workspace-sidebar/);
  assert.match(app, /id: "assembly", label: "Assembly"/);
  assert.match(app, /id: "inspector", label: "Selected item"/);
  assert.match(app, /id: "regions", label: "Functional regions"/);
  assert.match(app, /id: "view", label: "View controls"/);
  assert.match(assistant, /Virtual Prototype Agent/);
  assert.match(assistant, /Prototype Advisor/);
  assert.match(assistant, /virtual-prototype\/generate\/stream/);
  assert.match(assistant, /<AgentComposer/);
  assert.match(assistant, /assistant-suggestions/);
  assert.match(assistant, /assistant-panel-resize-handle/);
});

test("Bill of Materials uses Maverick-specific dark card controls", async () => {
  const app = await readFile(appPath, "utf8");
  const styles = await readFile(stylesPath, "utf8");
  assert.match(app, /bom-panel-header/);
  assert.match(app, /bom-filter-tabs/);
  assert.match(app, /material-card-details/);
  assert.match(styles, /\.bom-panel-header/);
  assert.match(styles, /linear-gradient\(145deg, rgba\(35,35,38/);
  assert.match(styles, /\.bom-search input/);
});

test("top navigation remains a compact horizontal pill in every workspace including Chat", async () => {
  const styles = await readFile(stylesPath, "utf8");
  const navigation = await readFile(new URL("./WorkspaceNavigation.jsx", import.meta.url), "utf8");
  assert.match(styles, /workspace-primary-navigation\.mode-switch\.mode-switch-three/);
  assert.match(styles, /flex-flow: row nowrap !important/);
  assert.match(styles, /width: auto !important/);
  assert.match(styles, /height: 46px !important/);
  assert.match(styles, /idea-chat-topbar \.workspace-primary-navigation/);
  assert.match(navigation, /\["mode-switch", className, "workspace-primary-navigation"/);
});

test("Virtual Prototype keeps tree and inspector in left-rail drawers and exposes separate rotate and move controls", async () => {
  const prototype = await readFile(new URL("./VirtualPrototype.jsx", import.meta.url), "utf8");
  const styles = await readFile(stylesPath, "utf8");
  const pageReturn = prototype.slice(prototype.indexOf('className="virtual-prototype-page"'));
  assert.equal(pageReturn.includes("<PrototypeTree"), false);
  assert.equal(pageReturn.includes("<PrototypeInspector"), false);
  assert.match(prototype, /prototype-navigation-controls/);
  assert.match(prototype, />Rotate<\/span>/);
  assert.match(prototype, />Move<\/span>/);
  assert.match(prototype, /interactionMode === "pan"/);
  assert.match(styles, /grid-template-columns: minmax\(0, 1fr\) !important/);
  assert.match(styles, /\.prototype-navigation-controls/);
});

test("blocker cards use a direct dry-run resolver and surface approval or concrete next steps", async () => {
  const app = await readFile(appPath, "utf8");
  const issuePanel = await readFile(new URL("./IssueFoldersPanel.jsx", import.meta.url), "utf8");
  const auditor = await readFile(auditorPath, "utf8");
  assert.match(issuePanel, /Prepare solution/);
  assert.match(issuePanel, /Recommended solution/);
  assert.match(issuePanel, /issue-folder-quick-resolve/);
  assert.match(app, /requestAuditor\("api\/auditor\/propose-operation"/);
  assert.match(app, /attachments: currentAuditor\.attachments/);
  assert.match(app, /await proposeAuditorOperation\(issue\)/);
  assert.match(app, /payload\.decision_request/);
  assert.match(app, /payload\.resolution_path\?\.next_action/);
  assert.match(auditor, /Dry-run proven change/);
  assert.match(auditor, /Apply proven fix/);
  assert.match(auditor, /Validator preview:/);
});
