import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Bot, Check, ChevronDown, ChevronRight, GitBranch, RotateCcw, Sparkles, X } from "lucide-react";
import AgentComposer from "./AgentComposer.jsx";
import { apiFetch, apiUrl } from "./apiConfig.js";
import { stripFileReferences } from "./workspacePersistence.js";
import { shouldApplyGeneratedPrototype, shouldDisplayGeneratedPrototype } from "./virtualPrototypeCommitPolicy.js";
import { runArtifactGenerationExclusive } from "./artifactGenerationCoordinator.js";
import { displayedGenerationElapsed, mergeGenerationProgress } from "./generationProgress.js";
import { buildVirtualPrototypeGenerationPayload } from "./virtualPrototypePayload.js";

const WELCOME = {
  role: "assistant",
  content: "Describe the physical assembly or placement change you want. I’ll author an initial prototype from the canonical architecture, show it immediately, then run independent Sol auditors and bounded repair cycles before committing the reviewed result.",
};

function parseNdjsonChunk(buffer, onPacket) {
  const lines = buffer.split("\n");
  const remainder = lines.pop() || "";
  lines.forEach((line) => {
    const text = line.trim();
    if (!text) return;
    try { onPacket(JSON.parse(text)); } catch { /* wait for a complete packet */ }
  });
  return remainder;
}

function formatElapsed(totalSeconds) {
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function completedElapsedSeconds(startedAt) {
  // A fast deterministic compile can finish between timer ticks. Showing
  // "Generated in 00:00" looks like the timer failed, so completed requests
  // use a one-second minimum while the live timer remains exact.
  return Math.max(1, Math.ceil((Date.now() - startedAt) / 1000));
}

function advisorMessage(prototype, architecture) {
  const parts = Array.isArray(prototype?.parts) ? prototype.parts : [];
  const unresolved = parts.filter((part) => ["estimated", "unresolved"].includes(part?.placement_mode));
  const missingMass = parts.filter((part) => !Number.isFinite(Number(part?.estimated_mass_kg)));
  const verification = Array.isArray(prototype?.verification_items) ? prototype.verification_items : [];
  if (!parts.length) {
    return "No Virtual Prototype exists yet. Convert the active architecture first; then I can review physical placement, dimensions, mass completeness, center of gravity, clearances, service access, and verification assumptions.";
  }
  return [
    `I reviewed ${parts.length} physical parts for ${architecture?.title || "the active project"}.`,
    `${unresolved.length} part${unresolved.length === 1 ? " has" : "s have"} estimated or unresolved placement.`,
    `${missingMass.length} part${missingMass.length === 1 ? " is" : "s are"} missing mass data.`,
    `${verification.length} physical verification item${verification.length === 1 ? " remains" : "s remain"}.`,
    "The highest-value next step is to confirm the primary structure dimensions and heavy-component masses, then place the battery and payload relative to the support footprint before treating center-of-gravity estimates as meaningful.",
  ].join(" ");
}

function GenerationLogBubble({ active, progress, elapsedSeconds }) {
  if (!active) return null;
  const events = Array.isArray(progress) ? progress : [];
  const latest = events[events.length - 1];
  return (
    <div className="assistant-bubble assistant-bubble-assistant assistant-generation-log">
      <div className="assistant-generation-log-header">
        <span>{formatElapsed(elapsedSeconds)}</span>
        <strong>Generation</strong>
      </div>
      <div className="assistant-generation-log-lines">
        {events.map((event, index) => (
          <div key={event.id || event.message} className="assistant-generation-log-line stage">
            <span>{formatElapsed(displayedGenerationElapsed(event, index, events.length, elapsedSeconds))}</span>
            <p>{event.message || event.stage || "Working"}</p>
          </div>
        ))}
        <div className="assistant-generation-log-line active-thinking">
          <span>now</span>
          <p>{latest?.message || "Reasoning about the physical assembly"}</p>
        </div>
      </div>
    </div>
  );
}

export default function VirtualPrototypeAssistant({
  visible,
  open,
  onToggle,
  width = 380,
  onWidthChange,
  architecture,
  prototype,
  mode = "agent",
  onModeChange,
  queuedPrompt,
  onQueuedPromptConsumed,
  initialMessages,
  onMessagesChange,
  onApplyPrototype,
  onPromptingChange,
  onArchitectureChangeProposal,
}) {
  const [messages, setMessages] = useState(() => Array.isArray(initialMessages) && initialMessages.length ? initialMessages : [WELCOME]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState([]);
  const [menuOpen, setMenuOpen] = useState(false);
  const [error, setError] = useState("");
  const [startedAt, setStartedAt] = useState(0);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [pendingAttachments, setPendingAttachments] = useState([]);
  const [pendingCadProposal, setPendingCadProposal] = useState(null);
  const [cadUndoStack, setCadUndoStack] = useState([]);
  const menuRef = useRef(null);
  const abortRef = useRef(null);
  const scrollRef = useRef(null);

  useEffect(() => {
    if (Array.isArray(initialMessages) && initialMessages.length) setMessages(initialMessages);
  }, [initialMessages]);

  useEffect(() => { onMessagesChange?.(messages); }, [messages, onMessagesChange]);
  useEffect(() => { onPromptingChange?.(busy); }, [busy, onPromptingChange]);
  useEffect(() => { scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" }); }, [messages, progress, busy]);
  useEffect(() => {
    if (!busy || !startedAt) return undefined;
    const update = () => setElapsedSeconds(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    update();
    const interval = window.setInterval(update, 1000);
    return () => window.clearInterval(interval);
  }, [busy, startedAt]);

  useEffect(() => {
    const close = (event) => { if (menuRef.current && !menuRef.current.contains(event.target)) setMenuOpen(false); };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);

  const stopThinking = useCallback(() => {
    abortRef.current?.abort();
    setBusy(false);
  }, []);

  const postJson = useCallback(async (path, payload) => {
    const response = await apiFetch(apiUrl(path), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(stripFileReferences(payload)),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data?.ok === false) throw new Error(data?.error || `CAD request failed (HTTP ${response.status}).`);
    return data;
  }, []);

  const applyCadProposal = useCallback(async () => {
    if (!pendingCadProposal || busy) return;
    setBusy(true);
    setError("");
    try {
      const data = await postJson("api/virtual-prototype/cad/patch/apply", {
        virtual_prototype: prototype,
        operations: pendingCadProposal.operations,
        intent_summary: pendingCadProposal.intent_summary,
        base_cad_revision: pendingCadProposal.base_cad_revision,
      });
      if (!data.virtual_prototype) throw new Error("The CAD patch did not return an updated prototype.");
      setCadUndoStack((current) => [...current.slice(-9), stripFileReferences(prototype)]);
      onApplyPrototype?.(data.virtual_prototype, { generation_status: "cad_patch", cad_result: data.result });
      setMessages((current) => [...current, { role: "assistant", content: `Applied CAD revision ${data.virtual_prototype?.cad_model?.revision || ""}. ${pendingCadProposal.intent_summary}`.trim() }]);
      setPendingCadProposal(null);
    } catch (requestError) {
      const message = requestError?.message || "Maverick could not apply the CAD patch.";
      setError(message);
      setMessages((current) => [...current, { role: "assistant", content: message }]);
    } finally {
      setBusy(false);
    }
  }, [busy, onApplyPrototype, pendingCadProposal, postJson, prototype]);

  const undoCadPatch = useCallback(() => {
    const previous = cadUndoStack[cadUndoStack.length - 1];
    if (!previous) return;
    onApplyPrototype?.(previous, { generation_status: "cad_undo" });
    setCadUndoStack((current) => current.slice(0, -1));
    setMessages((current) => [...current, { role: "assistant", content: "Undid the most recent approved CAD patch." }]);
  }, [cadUndoStack, onApplyPrototype]);

  const send = useCallback(async (text, generationOptions = {}) => {
    const prompt = String(text || "").trim();
    if (!prompt || busy) return;
    setInput("");
    setError("");
    setMessages((current) => [...current, { role: "user", content: prompt }]);
    if (mode === "advisor") {
      setMessages((current) => [...current, { role: "assistant", content: advisorMessage(prototype, architecture) }]);
      return;
    }
    if (mode === "cad") {
      if (!prototype?.parts?.length) {
        setMessages((current) => [...current, { role: "assistant", content: "Generate the physical Virtual Prototype first. The CAD Agent edits its named parameters, bodies, features, and joints rather than inventing a disconnected model." }]);
        return;
      }
      const requestStartedAt = Date.now();
      setStartedAt(requestStartedAt);
      setElapsedSeconds(0);
      setBusy(true);
      setProgress([{ id: "cad-review", message: "Reviewing architecture-linked CAD program", status: "active", elapsed: 0 }]);
      try {
        const data = await postJson("api/virtual-prototype/cad/patch/propose", {
          architecture,
          virtual_prototype: prototype,
          user_request: prompt,
        });
        const proposal = data.proposal || {};
        if (data.verdict === "safe_patch" && Array.isArray(proposal.operations) && proposal.operations.length) {
          setPendingCadProposal(proposal);
          setMessages((current) => [...current, {
            role: "assistant",
            content: `${proposal.intent_summary || "CAD patch ready."}

I prepared ${proposal.operations.length} typed operation${proposal.operations.length === 1 ? "" : "s"}. Review the exact parameter and feature changes below before approving.`,
            elapsedSeconds: completedElapsedSeconds(requestStartedAt),
          }]);
        } else if (data.verdict === "architecture_change_required") {
          const architectureProposal = proposal.architecture_change_proposal || {};
          setPendingCadProposal({ ...proposal, verdict: data.verdict });
          onArchitectureChangeProposal?.(architectureProposal);
          setMessages((current) => [...current, {
            role: "assistant",
            content: [`Architecture approval required: ${architectureProposal.title || proposal.intent_summary || "Fundamental change"}.`, architectureProposal.reason || "This change cannot be safely contained inside the derived CAD model.", "I did not change the CAD model. The proposal has been handed to Architecture for review and approval."].join("\n\n"),
            elapsedSeconds: completedElapsedSeconds(requestStartedAt),
          }]);
        } else {
          setMessages((current) => [...current, { role: "assistant", content: proposal.intent_summary || "The current CAD program already satisfies that request." }]);
          setPendingCadProposal(null);
        }
      } catch (requestError) {
        const message = requestError?.message || "The CAD Agent could not propose this change. The existing prototype was left unchanged.";
        setError(message);
        setMessages((current) => [...current, { role: "assistant", content: message }]);
      } finally {
        setBusy(false);
      }
      return;
    }
    const requestStartedAt = Date.now();
    setStartedAt(requestStartedAt);
    setElapsedSeconds(0);
    setBusy(true);
    setProgress([{ id: "start", message: "Starting Virtual Prototype Agent", status: "active", elapsed: 0 }]);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const final = await runArtifactGenerationExclusive({
        kind: "virtual_prototype",
        signal: controller.signal,
        onQueued: (activeKind) => setProgress((current) => mergeGenerationProgress(current, {
          id: "artifact-queue",
          message: `Waiting for the active ${String(activeKind || "artifact").replaceAll("_", " ")} generation to finish`,
          status: "active",
          elapsed: 0,
        }, requestStartedAt)),
      }, async () => {
        const response = await apiFetch(apiUrl("api/virtual-prototype/generate/stream"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify(buildVirtualPrototypeGenerationPayload({
            architecture: stripFileReferences(architecture || {}),
            prototype: stripFileReferences(prototype),
            userRequest: prompt,
            attachments: stripFileReferences(pendingAttachments),
            allowWorkingArchitecture: Boolean(generationOptions.allowWorkingArchitecture),
            userConfirmedBlockerOverride: Boolean(generationOptions.userConfirmedBlockerOverride),
          })),
        });
        if (!response.ok || !response.body) {
          let detail = "";
          try {
            const payload = await response.json();
            detail = String(payload?.error || payload?.message || "").trim();
          } catch { /* non-JSON error response */ }
          throw new Error(detail || `Virtual Prototype generation failed (HTTP ${response.status}).`);
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let finalResult = null;
        const accept = (packet) => {
          if (packet?.type === "progress" && packet.event) {
            setProgress((current) => mergeGenerationProgress(current, packet.event, requestStartedAt));
          } else if (packet?.type === "preview") {
            const preview = packet.data || {};
            if (Array.isArray(preview?.virtual_prototype?.parts) && preview.virtual_prototype.parts.length) {
              onApplyPrototype?.(preview.virtual_prototype, {
                ...preview,
                generation_status: preview.generation_status || "resolving_bugs",
                preview_only: true,
              });
            }
          } else if (packet?.type === "final") finalResult = packet.data || {};
          else if (packet?.type === "error") throw new Error(packet.error || "Virtual Prototype generation failed.");
        };
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer = parseNdjsonChunk(buffer + decoder.decode(value, { stream: true }), accept);
        }
        if (buffer.trim()) { try { accept(JSON.parse(buffer)); } catch { /* handled below */ } }
        return finalResult;
      });
      if (!final) throw new Error("The Virtual Prototype Agent did not return a final result.");
      if (String(final.status || "").toLowerCase() === "failed" || final.error) {
        throw new Error(final.error || final.message || "The Virtual Prototype Agent could not complete the request.");
      }
      const prototypeCommitted = shouldApplyGeneratedPrototype(final);
      const prototypeDisplayed = shouldDisplayGeneratedPrototype(final);
      if (prototypeDisplayed) {
        onApplyPrototype?.(final.virtual_prototype, {
          ...final,
          generation_status: prototypeCommitted ? (final.status || "complete") : "review_preview",
          preview_only: !prototypeCommitted,
        });
      }
      const details = [];
      if (Array.isArray(final.blockers) && final.blockers.length) details.push(`Physical-layout blockers: ${final.blockers.map((item) => item?.message || item?.code || String(item)).join("; ")}`);
      if (Array.isArray(final.architecture_change_proposals) && final.architecture_change_proposals.length) details.push(`Proposed architecture changes: ${final.architecture_change_proposals.map((item) => item?.title || item?.summary).filter(Boolean).join("; ")}`);
      setMessages((current) => [...current, {
        role: "assistant",
        content: [
          final.message || "Virtual Prototype review complete.",
          prototypeCommitted && String(final.status || "").toLowerCase() === "partial"
            ? "The reviewed partial assembly was committed to the viewport so you can inspect and improve it while the listed architecture gaps remain open."
            : "",
          prototypeDisplayed && !prototypeCommitted
            ? "The reviewed assembly was loaded into the viewport as a clearly marked preview rather than leaving this workspace blank. Resolve the listed blockers before treating it as a committed design."
            : "",
          !prototypeDisplayed && final?.virtual_prototype?.parts?.length
            ? "System-architecture validation and physical-layout validation are separate gates. The architecture can have zero blockers while a derived arrangement still fails overlap, support, mounting, or access checks. This candidate was not rendered because the physical-layout gate still failed."
            : "",
          ...details,
        ].filter(Boolean).join("\n\n"),
        elapsedSeconds: completedElapsedSeconds(requestStartedAt),
      }]);
      setPendingAttachments([]);
    } catch (requestError) {
      if (requestError?.name === "AbortError") return;
      const message = requestError?.message || "The Virtual Prototype Agent could not complete the request. The existing project was left unchanged.";
      setError(message);
      setMessages((current) => [...current, { role: "assistant", content: message }]);
    } finally {
      setBusy(false);
    }
  }, [architecture, busy, mode, onApplyPrototype, onArchitectureChangeProposal, pendingAttachments, postJson, prototype]);

  useEffect(() => {
    if (!queuedPrompt?.id || !queuedPrompt?.prompt) return;
    send(queuedPrompt.prompt, {
      allowWorkingArchitecture: Boolean(queuedPrompt.allowWorkingArchitecture),
      userConfirmedBlockerOverride: Boolean(queuedPrompt.userConfirmedBlockerOverride),
    });
    onQueuedPromptConsumed?.(queuedPrompt.id);
  }, [queuedPrompt, onQueuedPromptConsumed, send]);

  const suggestions = useMemo(() => mode === "advisor"
    ? ["Review physical layout", "Check center of gravity", "What dimensions are missing?"]
    : mode === "cad"
    ? ["Add mounting holes", "Parameterize wall thickness", "Create a circular motor pattern", "Prepare a Fusion 360 handoff"]
    : ["Create the physical assembly", "Improve component placement", "Review clearances"], [mode]);

  const startResize = (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const startX = event.clientX;
    const startWidth = width;
    const move = (moveEvent) => onWidthChange?.(Math.min(680, Math.max(280, startWidth + startX - moveEvent.clientX)));
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      document.body.classList.remove("is-resizing-panel");
    };
    document.body.classList.add("is-resizing-panel");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop, { once: true });
  };

  if (!visible) return null;

  return (
    <>
      <div className={`assistant-scrim ${open ? "is-open" : ""}`} aria-hidden="true" />
      {!open ? (
        <div className="assistant-toggle prototype-assistant-toggle">
          <button type="button" aria-label="Open AI assistant" onClick={onToggle}><Sparkles size={16} /><span>AI Assistant</span></button>
        </div>
      ) : null}
      <aside className={`assistant-panel prototype-assistant-panel ${open ? "is-open" : ""}`} aria-hidden={!open} style={{ width, maxWidth: "88vw" }}>
        <div className="assistant-panel-resize-handle" role="separator" aria-orientation="vertical" aria-label="Resize Virtual Prototype assistant" onPointerDown={startResize} />
        <div className="assistant-header">
          <div className="assistant-title">
            <Bot size={18} />
            <div ref={menuRef} className="assistant-version-selector">
              <button type="button" className="assistant-version-trigger" onClick={() => setMenuOpen((value) => !value)} aria-expanded={menuOpen}>
                <span>{mode === "advisor" ? "Prototype Advisor" : mode === "cad" ? "CAD Agent" : "Virtual Prototype Agent"}</span><small>{mode === "cad" ? "beta" : "v1"}</small><ChevronDown size={14} />
              </button>
              <p>{mode === "advisor" ? "Reviews the physical assembly without changing it" : mode === "cad" ? "Proposes typed parameter and feature patches for approval" : "Creates and updates the constrained physical assembly"}</p>
              {menuOpen ? (
                <div className="assistant-version-menu">
                  <button type="button" className={mode === "agent" ? "active" : ""} onClick={() => { onModeChange?.("agent"); setMenuOpen(false); }}>
                    <span><strong>Virtual Prototype Agent</strong><small>v1 · Generate and patch the assembly</small></span>{mode === "agent" ? <Check size={15} /> : null}
                  </button>
                  <button type="button" className={mode === "advisor" ? "active" : ""} onClick={() => { onModeChange?.("advisor"); setMenuOpen(false); }}>
                    <span><strong>Prototype Advisor</strong><small>v1 · Review placement and physical assumptions</small></span>{mode === "advisor" ? <Check size={15} /> : null}
                  </button>
                  <button type="button" className={mode === "cad" ? "active" : ""} onClick={() => { onModeChange?.("cad"); setMenuOpen(false); }}>
                    <span><strong>CAD Agent</strong><small>beta · Named parameters, features, joints, and exports</small></span>{mode === "cad" ? <Check size={15} /> : null}
                  </button>
                </div>
              ) : null}
            </div>
          </div>
          <button type="button" className="assistant-close" aria-label="Close Virtual Prototype assistant" onClick={onToggle}><ChevronRight size={18} /></button>
        </div>
        <div ref={scrollRef} className="assistant-messages">
          {messages.map((message, index) => (
            <div key={`${message.role}-${index}`} className={`assistant-message-entry assistant-message-entry-${message.role}`}>
              {message.role === "assistant" && Number.isFinite(message.elapsedSeconds) ? <div className="assistant-response-time">Generated in {formatElapsed(message.elapsedSeconds)}</div> : null}
              <div className={`assistant-bubble assistant-bubble-${message.role}`}>{message.content}</div>
            </div>
          ))}
          <GenerationLogBubble active={busy} progress={progress} elapsedSeconds={elapsedSeconds} />
          {mode === "cad" && pendingCadProposal ? (
            <div className={`cad-agent-proposal ${pendingCadProposal.verdict === "architecture_change_required" ? "is-architecture-change" : ""}`}>
              <div className="cad-agent-proposal-header">
                {pendingCadProposal.verdict === "architecture_change_required" ? <AlertTriangle size={16} /> : <GitBranch size={16} />}
                <div><strong>{pendingCadProposal.verdict === "architecture_change_required" ? "Architecture change required" : "Proposed CAD patch"}</strong><small>Base CAD revision {pendingCadProposal.base_cad_revision || prototype?.cad_model?.revision || 1}</small></div>
                <button type="button" aria-label="Reject CAD proposal" onClick={() => setPendingCadProposal(null)}><X size={14} /></button>
              </div>
              {pendingCadProposal.verdict === "architecture_change_required" ? (
                <p>{pendingCadProposal.architecture_change_proposal?.reason || "This request changes the authoritative system architecture and cannot be applied as a local geometry patch."}</p>
              ) : (
                <>
                  <div className="cad-agent-operation-list">
                    {(pendingCadProposal.operations || []).map((operation, index) => {
                      const explanation = (pendingCadProposal.line_explanations || []).find((item) => Number(item.operation_index) === index);
                      return <div key={`${operation.op}-${index}`}><code>{operation.op}</code><pre>{JSON.stringify(operation, null, 2)}</pre>{explanation?.why ? <p>{explanation.why}</p> : null}{explanation?.architecture_sources?.length ? <small>Source: {explanation.architecture_sources.join(", ")}</small> : null}</div>;
                    })}
                  </div>
                  <div className="cad-agent-proposal-actions">
                    <button type="button" onClick={() => setPendingCadProposal(null)} disabled={busy}>Reject</button>
                    <button type="button" className="primary" onClick={applyCadProposal} disabled={busy}><Check size={14} /> Approve patch</button>
                  </div>
                </>
              )}
            </div>
          ) : null}
          {mode === "cad" && cadUndoStack.length ? <button type="button" className="cad-agent-undo" disabled={busy} onClick={undoCadPatch}><RotateCcw size={14} /> Undo last CAD patch</button> : null}
          {error ? <p className="assistant-error">{error}</p> : null}
        </div>
        <div className="assistant-suggestions">
          {suggestions.map((suggestion) => <button key={suggestion} type="button" className="assistant-chip" disabled={busy} onClick={() => send(suggestion)}>{suggestion}</button>)}
        </div>
        <div className="assistant-input-row assistant-gpt-composer-shell">
          <AgentComposer
            value={input}
            onChange={setInput}
            onSubmit={() => send(input)}
            placeholder={mode === "advisor" ? "Ask about placement, dimensions, mass, or clearances" : mode === "cad" ? "Describe a parameter, feature, joint, or manufacturing change" : "Describe a physical assembly or placement change"}
            attachments={pendingAttachments}
            onAttachmentsChange={setPendingAttachments}
            attachmentScope={`virtual_prototype_${mode}`}
            attachmentOwnerId="virtual-prototype-assistant"
            disabled={busy}
            busy={busy}
            onStop={stopThinking}
            ariaLabel="Message the Virtual Prototype assistant"
            className="assistant-gpt-composer"
          />
        </div>
      </aside>
    </>
  );
}
