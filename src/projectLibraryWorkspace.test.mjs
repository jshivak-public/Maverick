import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname);
const read = (name) => fs.readFileSync(path.join(root, name), "utf8");
const app = read("App.jsx");
const chat = read("MaverickChat.jsx");
const navigation = read("UnifiedProjectNavigation.jsx");
const library = read("ProjectLibraryWorkspace.jsx");
const styles = read("styles.css");

test("Project library is a first-class main workspace", () => {
  assert.match(navigation, /onNavigate\?\.\("project_library"\)/);
  assert.match(navigation, /activeSection === "project_library"/);
  assert.match(app, /viewMode === "project_library"/);
  assert.match(app, /<ProjectLibraryWorkspace/);
  assert.match(library, /Saved projects/);
  assert.match(library, /Draft conversations/);
});

test("Maverick Chat no longer renders a second history submenu", () => {
  const renderStart = chat.indexOf("return (", chat.indexOf("export default function MaverickChat"));
  const renderSource = chat.slice(renderStart);
  assert.doesNotMatch(renderSource, /<ConversationSidebar/);
  assert.doesNotMatch(renderSource, /idea-history-open/);
  assert.match(renderSource, /Maverick Assistant/);
});

test("project deletion removes linked project state and linked chat", () => {
  assert.match(app, /type: "delete-project"/);
  assert.match(app, /saveWorkspaces\(next\)/);
  assert.match(app, /saveActiveWorkspaceId\(null\)/);
  assert.match(chat, /workspaceLinkEvent\.type === "delete-conversation" \|\| workspaceLinkEvent\.type === "delete-project"/);
  assert.match(chat, /filter\(\(conversation\) => !conversationId \|\| conversation\.id !== conversationId\)/);
});

test("chat and project navigation share the same engineering shell", () => {
  assert.match(styles, /\.unified-app \.idea-chat-workspace/);
  assert.match(styles, /background: #0e1217 !important/);
  assert.match(styles, /\.unified-app \.idea-chat-topbar/);
  assert.match(styles, /background: #0d1015/);
});
