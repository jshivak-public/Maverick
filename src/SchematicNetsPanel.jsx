import { useEffect, useMemo, useState } from "react";
import { Eye, EyeOff, Network, Palette } from "lucide-react";
import { EDITABLE_NET_CLASSES } from "./schematic/netEditing.js";

export default function SchematicNetsPanel({ inspector, controllerRef }) {
  const [search, setSearch] = useState("");
  const [renameValue, setRenameValue] = useState("");
  const [newNetName, setNewNetName] = useState("");
  const [newNetClass, setNewNetClass] = useState("SIGNAL");
  const nets = Array.isArray(inspector?.nets) ? inspector.nets : [];
  const selectedTrace = inspector?.selectedTrace || null;

  useEffect(() => {
    setRenameValue(selectedTrace?.label || selectedTrace?.netId || "");
    setNewNetClass(selectedTrace?.netClass || "SIGNAL");
  }, [selectedTrace?.traceKind, selectedTrace?.traceIndex, selectedTrace?.netId]);

  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    return nets.filter((net) => !query || `${net.netId} ${net.label} ${net.netClass}`.toLowerCase().includes(query));
  }, [nets, search]);

  return (
    <div className="workspace-nets-panel">
      <div className="workspace-nets-summary"><Network size={17} /><div><strong>Nets</strong><span>{nets.length} electrical net{nets.length === 1 ? "" : "s"}</span></div></div>
      <input className="workspace-nets-search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search nets" />

      <section className="workspace-net-list">
        {filtered.map((net) => {
          const hidden = Array.isArray(inspector?.hiddenNetIds) && inspector.hiddenNetIds.includes(net.netId);
          const active = inspector?.highlightedNetId === net.netId;
          return (
            <div className={`workspace-net-row ${active ? "active" : ""}`} key={net.netId}>
              <button type="button" className="workspace-net-row-main" onClick={() => controllerRef.current?.highlightNet?.(active ? "" : net.netId)}>
                <i style={{ background: net.color || undefined }} />
                <span><strong>{net.netId}</strong><em>{net.label} · {net.count} trace{net.count === 1 ? "" : "s"}</em></span>
              </button>
              <button type="button" className="workspace-net-visibility" aria-label={hidden ? `Show ${net.netId}` : `Hide ${net.netId}`} onClick={() => controllerRef.current?.toggleHiddenNet?.(net.netId)}>
                {hidden ? <EyeOff size={14} /> : <Eye size={14} />}
              </button>
            </div>
          );
        })}
      </section>

      <section className="workspace-net-editor">
        <header><Palette size={16} /><div><strong>Selected trace</strong><span>{selectedTrace ? `${selectedTrace.traceKind} trace ${selectedTrace.traceIndex + 1}` : "Click a trace on the canvas"}</span></div></header>
        {selectedTrace ? (
          <>
            <div className="workspace-selected-net-meta"><span>Current net</span><strong>{selectedTrace.netId || "Unassigned"}</strong><em>{selectedTrace.label || "No label"}</em></div>
            <label>Rename current net<div><input value={renameValue} onChange={(event) => setRenameValue(event.target.value)} /><button type="button" disabled={!renameValue.trim()} onClick={() => controllerRef.current?.renameSelectedNet?.(renameValue.trim())}>Rename</button></div></label>
            <label>Assign to an existing net</label>
            <div className="workspace-existing-net-list">
              {nets.map((net) => <button type="button" key={net.netId} className={selectedTrace.netId === net.netId ? "active" : ""} onClick={() => controllerRef.current?.assignSelectedTrace?.(net)}><strong>{net.netId}</strong><span>{net.label}</span></button>)}
            </div>
            <label>Create a new net<input value={newNetName} onChange={(event) => setNewNetName(event.target.value)} placeholder="New net name" /></label>
            <div className="workspace-net-create-row"><select value={newNetClass} onChange={(event) => setNewNetClass(event.target.value)}>{EDITABLE_NET_CLASSES.map((netClass) => <option value={netClass} key={netClass}>{netClass}</option>)}</select><button type="button" disabled={!newNetName.trim()} onClick={() => { controllerRef.current?.createAndAssignSelectedTrace?.(newNetName.trim(), newNetClass); setNewNetName(""); }}>Create & assign</button></div>
          </>
        ) : <p>Open this block, then click any complete trace. Its net identity, label, class, visibility, and assignment controls will appear here.</p>}
      </section>
    </div>
  );
}
