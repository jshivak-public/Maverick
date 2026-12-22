const HTTP_PROTOCOLS = new Set(["http:", "https:"]);

export function safeExternalHttpUrl(value) {
  try {
    const raw = String(value || "").trim();
    if (!raw || raw.length > 2048) return "";
    const parsed = new URL(raw);
    if (!HTTP_PROTOCOLS.has(parsed.protocol) || parsed.username || parsed.password) return "";
    return parsed.href;
  } catch {
    return "";
  }
}

function safeMailtoUrl(value) {
  const raw = String(value || "").trim();
  return /^mailto:[^\s@?]+@[^\s@?]+(?:\?[^\s]*)?$/i.test(raw) ? raw : "";
}

export function safeDemoRequestUrl(value, fallback) {
  const requested = safeMailtoUrl(value) || safeExternalHttpUrl(value);
  const safeFallback = safeMailtoUrl(fallback) || safeExternalHttpUrl(fallback);
  return requested || safeFallback || "#";
}
