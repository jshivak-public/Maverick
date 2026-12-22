const IS_DEVELOPMENT = Boolean(import.meta.env?.DEV);
const DEFAULT_API_BASE_URL = IS_DEVELOPMENT ? "http://127.0.0.1:5000" : "";
const CSRF_STORAGE_KEY = "maverick_demo_csrf_v2";
const AUTH_REQUIRED_EVENT = "maverick:auth-required";
const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const FORBIDDEN_PATH_PATTERN = /(?:\\|(^|\/)\.\.?(?:\/|$)|%2f|%5c|%2e|%00|[?#])/i;

function strictEnvBoolean(value, fallback = false) {
  const normalized = String(value ?? "").trim().toLowerCase();
  if (!normalized) return Boolean(fallback);
  if (["1", "true", "yes", "on"].includes(normalized)) return true;
  if (["0", "false", "no", "off"].includes(normalized)) return false;
  throw new Error("Boolean environment settings must use true/false or 1/0.");
}

function browserOrigin() {
  return globalThis.location?.origin || "http://localhost";
}

function normalizeApiBaseUrl(value) {
  const configured = String(value || "").trim();
  if (!configured) return DEFAULT_API_BASE_URL;
  const parsed = new URL(configured, browserOrigin());
  if (!["http:", "https:"].includes(parsed.protocol)) throw new Error("VITE_API_BASE_URL must use HTTP or HTTPS.");
  if (parsed.username || parsed.password || parsed.search || parsed.hash) throw new Error("VITE_API_BASE_URL cannot contain credentials, query parameters, or fragments.");
  const crossOriginAllowed = strictEnvBoolean(import.meta.env?.VITE_ALLOW_CROSS_ORIGIN_API, IS_DEVELOPMENT);
  if (!crossOriginAllowed && parsed.origin !== browserOrigin()) throw new Error("Cross-origin API access is disabled for this build.");
  parsed.pathname = parsed.pathname.replace(/\/+$/, "");
  return parsed.href.replace(/\/+$/, "");
}

export const API_BASE_URL = normalizeApiBaseUrl(import.meta.env?.VITE_API_BASE_URL);

function normalizeApiPath(path) {
  const raw = String(path || "");
  if (!raw || raw.startsWith("//") || /^[a-z][a-z0-9+.-]*:/i.test(raw) || FORBIDDEN_PATH_PATTERN.test(raw)) {
    throw new Error("Invalid Maverick API path.");
  }
  const normalized = raw.replace(/^\/+/, "");
  if (!(normalized === "health" || normalized.startsWith("api/")) || /\/{2,}/.test(normalized)) {
    throw new Error("Maverick API paths must use the canonical api/ prefix.");
  }
  return normalized;
}

export function apiUrl(path) {
  const normalizedPath = normalizeApiPath(path);
  if (!API_BASE_URL) return `/${normalizedPath}`;
  return `${API_BASE_URL}/${normalizedPath}`;
}

export function readCsrfToken() {
  try {
    return globalThis.sessionStorage?.getItem(CSRF_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

export function saveCsrfToken(token) {
  try {
    const value = String(token || "").trim();
    if (value) globalThis.sessionStorage?.setItem(CSRF_STORAGE_KEY, value);
    else globalThis.sessionStorage?.removeItem(CSRF_STORAGE_KEY);
  } catch {
    // Storage can be unavailable in privacy-restricted contexts.
  }
}

export function clearDemoSession() {
  saveCsrfToken("");
}

function apiBaseUrlObject() {
  return new URL(API_BASE_URL || browserOrigin(), browserOrigin());
}

function isRequestObject(value) {
  return typeof globalThis.Request !== "undefined" && value instanceof globalThis.Request;
}

function requestUrl(input) {
  if (isRequestObject(input)) return new URL(input.url, browserOrigin());
  return new URL(String(input), browserOrigin());
}

function isCanonicalApiRequest(url) {
  const base = apiBaseUrlObject();
  const prefix = `${base.pathname.replace(/\/$/, "")}/api/`.replace(/\/{2,}/g, "/");
  return url.origin === base.origin && url.pathname.startsWith(prefix) && !FORBIDDEN_PATH_PATTERN.test(url.pathname);
}

export async function apiFetch(input, init = {}) {
  const url = requestUrl(input);
  if (!isCanonicalApiRequest(url)) throw new Error("apiFetch only accepts canonical Maverick API URLs.");

  const inputRequest = isRequestObject(input) ? input : null;
  const method = String(init.method || inputRequest?.method || "GET").toUpperCase();
  const headers = new Headers(inputRequest?.headers || undefined);
  new Headers(init.headers || {}).forEach((value, key) => headers.set(key, value));
  const csrf = readCsrfToken();
  if (MUTATING_METHODS.has(method) && csrf && !headers.has("X-CSRF-Token")) headers.set("X-CSRF-Token", csrf);
  if (!headers.has("X-Request-ID") && globalThis.crypto?.randomUUID) headers.set("X-Request-ID", globalThis.crypto.randomUUID());

  const response = await fetch(input, { ...init, method, headers, credentials: "include" });
  const isAuthEndpoint = url.pathname.endsWith("/api/auth/session") || url.pathname.endsWith("/api/auth/status");
  if (response.status === 401 && !isAuthEndpoint) {
    clearDemoSession();
    if (typeof globalThis.CustomEvent !== "undefined") {
      globalThis.dispatchEvent?.(new globalThis.CustomEvent(AUTH_REQUIRED_EVENT));
    }
  }
  return response;
}

export function onDemoAuthRequired(handler) {
  globalThis.addEventListener?.(AUTH_REQUIRED_EVENT, handler);
  return () => globalThis.removeEventListener?.(AUTH_REQUIRED_EVENT, handler);
}
