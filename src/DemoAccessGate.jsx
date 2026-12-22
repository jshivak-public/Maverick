import { useEffect, useMemo, useState } from "react";
import { ArrowRight, Eye, EyeOff, KeyRound, LockKeyhole, ShieldCheck } from "lucide-react";
import MaverickMark from "./MaverickMark.jsx";
import { apiFetch, apiUrl, clearDemoSession, onDemoAuthRequired, saveCsrfToken } from "./apiConfig.js";
import { safeDemoRequestUrl } from "./safeExternalUrl.js";
import "./DemoAccessGate.css";

function strictBoolean(value, fallback = false) {
  const normalized = String(value ?? "").trim().toLowerCase();
  if (!normalized) return Boolean(fallback);
  if (["1", "true", "yes", "on"].includes(normalized)) return true;
  if (["0", "false", "no", "off"].includes(normalized)) return false;
  throw new Error("VITE_DEMO_GATE_ENABLED must be true or false.");
}

const DEMO_GATE_ENABLED = strictBoolean(import.meta.env?.VITE_DEMO_GATE_ENABLED, Boolean(import.meta.env?.PROD));
const DEFAULT_REQUEST_URL = "mailto:founder@maverickeda.com?subject=Maverick%20private%20demo%20request";

export default function DemoAccessGate({ children }) {
  const [state, setState] = useState(DEMO_GATE_ENABLED ? "checking" : "ready");
  const [accessCode, setAccessCode] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const requestUrl = useMemo(
    () => safeDemoRequestUrl(import.meta.env?.VITE_DEMO_REQUEST_URL, DEFAULT_REQUEST_URL),
    [],
  );

  useEffect(() => {
    if (!DEMO_GATE_ENABLED) return undefined;
    let cancelled = false;
    async function checkSession() {
      try {
        const response = await apiFetch(apiUrl("api/auth/status"), { method: "GET" });
        const payload = await response.json().catch(() => ({}));
        if (cancelled) return;
        if (response.ok && payload.authenticated) {
          saveCsrfToken(payload.csrf_token);
          setState("ready");
        } else {
          clearDemoSession();
          setState("locked");
        }
      } catch {
        if (!cancelled) {
          setError("The demo service is unavailable. Try again shortly.");
          setState("locked");
        }
      }
    }
    checkSession();
    const unsubscribe = onDemoAuthRequired(() => {
      clearDemoSession();
      setError("Your demo session expired. Enter the password again.");
      setState("locked");
    });
    return () => {
      cancelled = true;
      unsubscribe?.();
    };
  }, []);

  async function unlock(event) {
    event.preventDefault();
    const code = accessCode.trim();
    if (!code) {
      setError("Enter the demo password.");
      return;
    }
    setError("");
    setState("submitting");
    try {
      const response = await apiFetch(apiUrl("api/auth/session"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ access_code: code }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.authenticated || !payload.csrf_token) {
        throw new Error(payload.error || "That password is not valid.");
      }
      saveCsrfToken(payload.csrf_token);
      setAccessCode("");
      setState("ready");
    } catch (requestError) {
      clearDemoSession();
      setError(requestError?.message || "Maverick could not verify that password.");
      setState("locked");
    }
  }

  if (state === "ready") return children;

  return (
    <main className="demo-access-shell">
      <section className="demo-access-card" aria-live="polite">
        <div className="demo-access-brand"><MaverickMark className="demo-access-mark" /><span>Maverick</span></div>
        <div className="demo-access-icon" aria-hidden="true">
          {state === "checking" ? <ShieldCheck size={28} /> : <LockKeyhole size={28} />}
        </div>
        <p className="demo-access-eyebrow">PASSWORD-PROTECTED PREVIEW</p>
        <h1>{state === "checking" ? "Checking access" : "Enter Maverick"}</h1>
        <p className="demo-access-copy">This version of Maverick is private. Enter the shared demo password to continue.</p>
        {state === "checking" ? (
          <div className="demo-access-loading"><span /> Verifying session…</div>
        ) : (
          <form className="demo-access-form" onSubmit={unlock}>
            <label htmlFor="maverick-demo-code">Password</label>
            <div className="demo-access-input-row">
              <KeyRound size={18} aria-hidden="true" />
              <input id="maverick-demo-code" type={showPassword ? "text" : "password"} autoComplete="current-password" value={accessCode} onChange={(event) => setAccessCode(event.target.value)} placeholder="Enter demo password" disabled={state === "submitting"} maxLength={256} autoFocus />
              <button className="demo-access-visibility" type="button" onClick={() => setShowPassword((value) => !value)} aria-label={showPassword ? "Hide password" : "Show password"} disabled={state === "submitting"}>{showPassword ? <EyeOff size={18} /> : <Eye size={18} />}</button>
            </div>
            {error ? <p className="demo-access-error" role="alert">{error}</p> : null}
            <button type="submit" disabled={state === "submitting"}>{state === "submitting" ? "Verifying…" : "Continue"}<ArrowRight size={17} aria-hidden="true" /></button>
          </form>
        )}
        <a className="demo-access-request" href={requestUrl} target={requestUrl.startsWith("https:") ? "_blank" : undefined} rel="noopener noreferrer">Request access <ArrowRight size={15} aria-hidden="true" /></a>
        <p className="demo-access-note">The browser receives only a short-lived HttpOnly session cookie. Model and supplier credentials remain on the server.</p>
      </section>
    </main>
  );
}
