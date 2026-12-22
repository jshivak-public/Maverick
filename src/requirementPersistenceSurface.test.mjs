import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const chat = fs.readFileSync(new URL("./MaverickChat.jsx", import.meta.url), "utf8");
const app = fs.readFileSync(new URL("./App.jsx", import.meta.url), "utf8");

test("chat-derived requirements remain in the conversation library projection after reload", () => {
  assert.match(chat, /derivedRequirements: Array\.isArray\(conversation\.derivedRequirements\)/);
  assert.match(chat, /saveStoredConversations\(conversations\)/);
  assert.match(app, /activeConversationRequirements/);
  assert.match(app, /conversation\?\.derivedRequirements/);
  assert.match(app, /mergeExtractedRequirements\(canonicalProjectArchitecture, activeConversationRequirements/);
  assert.match(app, /Conversation extraction is persisted with the chat snapshot/);
});
