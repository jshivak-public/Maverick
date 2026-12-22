import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import { apiUrl } from "./apiConfig.js";
import { safeDemoRequestUrl, safeExternalHttpUrl } from "./safeExternalUrl.js";

const securitySource = fs.readFileSync(new URL("../backend/security.py", import.meta.url), "utf8");
const contractSource = fs.readFileSync(new URL("../backend/api_contract.py", import.meta.url), "utf8");
const softwareSource = fs.readFileSync(new URL("./SoftwareWorkspace.jsx", import.meta.url), "utf8");


test("external links reject script schemes, credentials, and unsafe fallback URLs", () => {
  assert.equal(safeExternalHttpUrl("javascript:alert(1)"), "");
  assert.equal(safeExternalHttpUrl("https://user:password@example.com/file"), "");
  assert.equal(safeDemoRequestUrl("javascript:alert(1)", "javascript:alert(2)"), "#");
  assert.match(safeDemoRequestUrl("mailto:founder@example.com?subject=Demo", "#"), /^mailto:/);
});


test("the frontend URL helper accepts only canonical same-origin API paths", () => {
  assert.equal(apiUrl("api/auth/status"), "/api/auth/status");
  assert.throws(() => apiUrl("https://evil.example/api/auth/status"), /Invalid Maverick API path/);
  assert.throws(() => apiUrl("api/../health"), /Invalid Maverick API path/);
  assert.throws(() => apiUrl("api/%2e%2e/health"), /Invalid Maverick API path/);
});


test("stored content is rendered through React children rather than HTML injection", () => {
  assert.doesNotMatch(softwareSource, /dangerouslySetInnerHTML|\binnerHTML\s*=|srcDoc\s*=/);
  assert.match(softwareSource, /highlightSoftwareCodeSegments/);
});


test("backend CORS and URL rules are explicit and fail closed", () => {
  assert.doesNotMatch(securitySource, /origins\s*[:=][^\n]*["']\*["']/);
  assert.match(securitySource, /origin not in self\.config\.allowed_origins/);
  assert.match(contractSource, /SafeIdConverter/);
  assert.match(contractSource, /audit_registered_routes/);
  assert.match(contractSource, /Loose backend URL rule is not allowed/);
});
