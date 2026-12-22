import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Box,
  ChevronRight,
  CircleHelp,
  Code2,
  Component,
  Crosshair,
  FileText,
  GitCompareArrows,
  Layers3,
  Link2,
  Maximize2,
  Network,
  RotateCcw,
  Search,
  Sparkles,
  TableProperties,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  buildEngineeringGraph,
  engineeringRelationships,
  interfaceFilterOptions,
  normalizeEngineeringSystemModel,
  traceabilityRows,
  tracePath,
} from "./engineeringSystemMap.js";

const VIEW_OPTIONS = [
  { id: "system", label: "System", icon: Network },
  { id: "functions", label: "Functions", icon: Layers3 },
  { id: "interfaces", label: "Interfaces", icon: Link2 },
  { id: "traceability", label: "Traceability", icon: TableProperties },
];

const DOMAIN_LABELS = {
  requirements: "Requirement",
  functions: "Function",
  mechanical: "Mechanical",
  electrical: "Electrical",
  software: "Software",
  cross_domain: "Cross-domain",
};

const SOURCE_LABELS = {
  user_specified: "User specified",
  derived_deterministically: "Derived",
  evidence_backed: "Evidence backed",
  model_inferred: "Model inferred",
  unconfirmed: "Unconfirmed",
  conflicting: "Conflicting",
};

const STATUS_LABELS = {
  current: "Current",
  accepted: "Accepted",
  verified: "Verified",
  confirmed: "Confirmed",
  compatible: "Compatible",
  selected: "Selected",
  unconfirmed: "Unconfirmed",
  unverified: "Unverified",
  specified: "Specified",
  needs_review: "Needs review",
  needs_definition: "Needs definition",
  blocked: "Blocked",
  blocking: "Blocking",
  stale: "Stale",
  unchanged: "Unchanged",
  added: "Added",
  removed: "Removed",
  changed: "Changed",
};

function humanize(value) {
  const token = String(value || "").replaceAll("_", " ");
  return token.replace(/\b\w/g, (character) => character.toUpperCase());
}

function statusLabel(value) {
  return STATUS_LABELS[String(value || "").toLowerCase()] || humanize(value || "Unconfirmed");
}

function entityIcon(entity) {
  if (entity.entityType === "requirement") return FileText;
  if (entity.entityType === "function") return Crosshair;
  if (entity.entityType === "subsystem") return Box;
  if (entity.entityType === "component") return Component;
  if (entity.entityType === "software") return Code2;
  return Link2;
}

const EntityCard = memo(function EntityCard({ node, selected, related, muted, findings, compareMode, onSelect }) {
  const Icon = entityIcon(node);
  return (
    <button
      type="button"
      className={`engineering-map-node entity-${node.entityType} domain-${node.domain} ${selected ? "selected" : ""} ${related ? "related" : ""} ${muted ? "muted" : ""} ${compareMode ? `revision-${node.revisionState || "unchanged"}` : ""}`}
      style={{ left: node.x, top: node.y, width: node.width, height: node.height }}
      onClick={(event) => { event.stopPropagation(); onSelect(node); }}
      data-entity-id={node.id}
      data-entity-type={node.entityType}
    >
      <span className="engineering-map-node-topline">
        <span><Icon size={13} />{DOMAIN_LABELS[node.domain] || humanize(node.entityType)}</span>
        {findings.length ? <em title={`${findings.length} architecture finding${findings.length === 1 ? "" : "s"}`}><AlertTriangle size={12} />{findings.length}</em> : null}
      </span>
      <strong>{node.label}</strong>
      <small>{node.summaryLines?.[0] || "Engineering definition incomplete"}</small>
      <span className="engineering-map-node-footer">
        <span className={`engineering-map-state state-${node.status || node.selectionStatus || "unconfirmed"}`}>{statusLabel(node.status || node.selectionStatus)}</span>
        <span className={`engineering-map-source source-${node.sourceState}`}>{SOURCE_LABELS[node.sourceState] || humanize(node.sourceState)}</span>
      </span>
    </button>
  );
});

const GraphEdge = memo(function GraphEdge({ edge, selected, related, muted, onSelect }) {
  const className = `engineering-map-edge type-${edge.interfaceType || edge.type} ${selected ? "selected" : ""} ${related ? "related" : ""} ${muted ? "muted" : ""}`;
  return (
    <g className={className} onClick={(event) => { event.stopPropagation(); onSelect(edge); }}>
      <path className="engineering-map-edge-hit" d={edge.path} />
      <path className="engineering-map-edge-line" d={edge.path} markerEnd="url(#engineering-map-arrow)" />
      {(selected || related) ? (
        <g className="engineering-map-edge-label" transform={`translate(${edge.labelX} ${edge.labelY})`}>
          <rect x="-72" y="-11" width="144" height="22" rx="6" />
          <text textAnchor="middle" dominantBaseline="middle">{edge.label}</text>
        </g>
      ) : null}
    </g>
  );
});

function formatValue(value) {
  if (value === null || value === undefined || value === "") return "Not defined";
  if (Array.isArray(value)) return value.length ? value.join(", ") : "Not defined";
  if (typeof value === "object") {
    if ("value" in value) return `${value.value} ${value.unit || ""}`.trim();
    return Object.entries(value).filter(([, item]) => item !== null && item !== undefined && item !== "").map(([key, item]) => `${humanize(key)}: ${item}`).join(" · ") || "Not defined";
  }
  return String(value);
}

function Property({ label, value }) {
  return <div className="engineering-inspector-property"><dt>{label}</dt><dd>{formatValue(value)}</dd></div>;
}

function interfaceConstraintEntries(iface) {
  if (!iface) return [];
  const currentValue = iface.current != null ? `${iface.current} A` : null;
  const peakValue = iface.peakCurrent != null ? `${iface.peakCurrent} A peak` : null;
  const voltageValue = iface.nominalVoltage != null
    ? `${iface.nominalVoltage} V nominal`
    : iface.voltageRange
      ? formatValue(iface.voltageRange)
      : null;
  const loadValue = iface.load != null
    ? formatValue(iface.load)
    : iface.torque != null
      ? `${iface.torque} ${iface.units || ""}`.trim()
      : null;
  return [
    ["Protocol / rail", iface.protocol || iface.railName],
    ["Voltage", voltageValue],
    ["Current", [currentValue, peakValue].filter(Boolean).join(" · ")],
    ["Data rate", iface.dataRate],
    ["Update rate", iface.updateRate],
    ["Connector", iface.connector],
    ["Pin mapping", iface.pinMapping],
    ["Mechanical constraint", iface.mechanicalConstraint],
    ["Load / torque", loadValue],
    ["Thermal limit", iface.thermalLimit],
  ].filter(([, value]) => value !== null && value !== undefined && value !== "");
}

function InterfaceFocusDiagram({ model, iface }) {
  if (!iface) {
    return <div className="engineering-interface-focus-empty"><Link2 size={22}/><strong>Select an interface contract</strong><span>Choose a connection to inspect its endpoints, constraints, confidence, and validation state.</span></div>;
  }
  const source = model.entityById.get(iface.from);
  const destination = model.entityById.get(iface.to);
  const routeLabel = iface.protocol || iface.railName || humanize(iface.interfaceType);
  return <div className="engineering-interface-focus-diagram">
    <div className="engineering-interface-endpoint">
      <span>Source</span>
      <strong>{source?.label || iface.from || "Missing source"}</strong>
      <small>{source ? humanize(source.entityType) : "Endpoint not defined"}</small>
    </div>
    <div className="engineering-interface-route">
      <span>{routeLabel || "Interface"}</span>
      <div><i/><ArrowRight size={18}/></div>
      <small>{humanize(iface.direction || "Directed")}</small>
    </div>
    <div className="engineering-interface-endpoint">
      <span>Destination</span>
      <strong>{destination?.label || iface.to || "Missing destination"}</strong>
      <small>{destination ? humanize(destination.entityType) : "Endpoint not defined"}</small>
    </div>
  </div>;
}

function InterfacesView({ model, selected, onSelect }) {
  const [filter, setFilter] = useState("all");
  const filters = interfaceFilterOptions(model);
  const rows = model.interfaces.filter((item) => (
    filter === "all"
    || item.interfaceType === filter
    || filter === "unconfirmed" && !["confirmed", "current", "verified", "compatible"].includes(item.status)
    || filter === "invalid" && ["invalid", "failed", "blocked"].includes(item.status)
  ));
  const selectedInterface = selected?.entityType === "interface" && rows.some((item) => item.id === selected.id)
    ? selected
    : rows[0] || null;
  const source = selectedInterface ? model.entityById.get(selectedInterface.from) : null;
  const destination = selectedInterface ? model.entityById.get(selectedInterface.to) : null;
  const constraints = interfaceConstraintEntries(selectedInterface);
  return <div className="engineering-interfaces-view">
    <header className="engineering-interface-toolbar">
      <div><strong>Interface contracts</strong><span>{rows.length} of {model.interfaces.length || 0} shown</span></div>
      <select value={filter} onChange={(event) => setFilter(event.target.value)} aria-label="Interface filter">
        <option value="all">All interfaces</option>
        {filters.map((item) => <option key={item} value={item}>{humanize(item)}</option>)}
        <option value="unconfirmed">Unconfirmed</option>
        <option value="invalid">Invalid</option>
      </select>
    </header>
    <div className="engineering-interface-workspace">
      <section className="engineering-interface-list-pane" aria-label="Interface contract list">
        <div className="engineering-interface-list-head"><span>Connection</span><span>Status</span></div>
        <div className="engineering-interface-list-scroll">
          {rows.map((iface) => {
            const from = model.entityById.get(iface.from);
            const to = model.entityById.get(iface.to);
            const firstConstraint = interfaceConstraintEntries(iface)[0]?.[1] || "Constraint missing";
            return <button type="button" key={iface.id} className={selectedInterface?.id === iface.id ? "selected" : ""} onClick={() => onSelect(iface)}>
              <span className="engineering-interface-type">{humanize(iface.interfaceType)}</span>
              <strong>{from?.label || iface.from || "Missing source"}<ArrowRight size={12}/>{to?.label || iface.to || "Missing destination"}</strong>
              <small>{iface.protocol || iface.railName || firstConstraint}</small>
              <em className={`state-${iface.status || "unconfirmed"}`}>{statusLabel(iface.status)}</em>
            </button>;
          })}
          {!rows.length ? <div className="engineering-interface-empty">No interfaces match this filter.</div> : null}
        </div>
      </section>
      <section className="engineering-interface-focus-pane">
        <div className="engineering-interface-focus-header">
          <div>
            <span>Selected contract</span>
            <h2>{selectedInterface?.label || "No interface selected"}</h2>
          </div>
          {selectedInterface ? <div className="engineering-interface-focus-status">
            <span className={`engineering-map-state state-${selectedInterface.status || "unconfirmed"}`}>{statusLabel(selectedInterface.status)}</span>
            <span>{Math.round((selectedInterface.confidence || 0) * 100)}% confidence</span>
          </div> : null}
        </div>
        <InterfaceFocusDiagram model={model} iface={selectedInterface}/>
        {selectedInterface ? <div className="engineering-interface-focus-scroll">
          <div className="engineering-interface-contract-summary">
            <div><span>Source</span><strong>{source?.label || selectedInterface.from || "Missing"}</strong></div>
            <div><span>Destination</span><strong>{destination?.label || selectedInterface.to || "Missing"}</strong></div>
            <div><span>Direction</span><strong>{humanize(selectedInterface.direction || "Directed")}</strong></div>
            <div><span>Evidence</span><strong>{selectedInterface.evidenceIds?.length ? `${selectedInterface.evidenceIds.length} linked item${selectedInterface.evidenceIds.length === 1 ? "" : "s"}` : "No evidence"}</strong></div>
          </div>
          <div className="engineering-interface-constraints">
            <h3>Contract constraints</h3>
            {constraints.length ? <dl>{constraints.map(([label, value]) => <Property key={label} label={label} value={value}/>)}</dl> : <p>No engineering constraints have been defined for this interface.</p>}
          </div>
        </div> : null}
      </section>
    </div>
  </div>;
}

function TraceStep({ label, values, emptyLabel, tone = "current" }) {
  const list = (Array.isArray(values) ? values : [values]).filter(Boolean).map((item) => typeof item === "string" ? item : item.label || item.description || item.id).filter(Boolean);
  const summary = list.length > 2 ? `${list.slice(0, 2).join(", ")} +${list.length - 2}` : list.join(", ");
  return <div className={`engineering-trace-step ${list.length ? `tone-${tone}` : "is-missing"}`}>
    <span>{label}</span>
    <strong>{summary || emptyLabel}</strong>
    <small>{list.length ? `${list.length} linked item${list.length === 1 ? "" : "s"}` : "Action required"}</small>
  </div>;
}

function TraceabilityView({ model, selectedId, onSelect }) {
  const [filter, setFilter] = useState("all");
  const [expanded, setExpanded] = useState(() => new Set());
  const rows = traceabilityRows(model);
  const visibleRows = rows.filter((row) => {
    if (filter === "gaps") return !row.covered;
    if (filter === "evidence") return row.covered && !row.verified;
    return true;
  });
  const coveredCount = rows.filter((row) => row.covered).length;
  const verifiedCount = rows.filter((row) => row.verified).length;
  const toggle = (id) => setExpanded((current) => {
    const next = new Set(current);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  return <div className="engineering-traceability-view">
    <header className="engineering-traceability-intro">
      <div><span>Requirement traceability</span><h2>See where every requirement is implemented and how it will be proven.</h2><p>Read each row from left to right: requirement → design allocation → implementation → verification evidence.</p></div>
      <div className="engineering-traceability-summary-cards">
        <button type="button" className={filter === "all" ? "active" : ""} onClick={() => setFilter("all")}><strong>{rows.length || "—"}</strong><span>Total</span></button>
        <button type="button" className={filter === "gaps" ? "active warning" : ""} onClick={() => setFilter("gaps")}><strong>{rows.length - coveredCount}</strong><span>Missing implementation</span></button>
        <button type="button" className={filter === "evidence" ? "active warning" : ""} onClick={() => setFilter("evidence")}><strong>{Math.max(0, coveredCount - verifiedCount)}</strong><span>Needs evidence</span></button>
      </div>
    </header>
    <div className="engineering-traceability-list">
      {visibleRows.map((row) => {
        const implementation = [...row.components, ...row.software];
        const proof = row.verification.length ? row.verification : [row.requirement.verificationMethod].filter(Boolean);
        const state = row.verified ? "verified" : row.covered ? "evidence" : "gap";
        return <article key={row.requirement.id} className={`engineering-trace-card state-${state} ${selectedId === row.requirement.id ? "selected" : ""}`}>
          <button type="button" className="engineering-trace-card-header" onClick={() => { toggle(row.requirement.id); onSelect(row.requirement); }}>
            <span className="engineering-trace-card-chevron"><ChevronRight size={14} className={expanded.has(row.requirement.id) ? "expanded" : ""}/></span>
            <div><span>{row.requirement.id}</span><strong>{row.requirement.label}</strong></div>
            <em>{row.verified ? "Verified trace" : row.covered ? "Needs evidence" : "Missing implementation"}</em>
          </button>
          <div className="engineering-trace-chain">
            <TraceStep label="Requirement" values={[row.requirement.label]} emptyLabel="Requirement missing" tone="requirement"/>
            <ArrowRight className="engineering-trace-arrow" size={16}/>
            <TraceStep label="Design allocation" values={[...row.functions, ...row.subsystems]} emptyLabel="No function or subsystem" tone="design"/>
            <ArrowRight className="engineering-trace-arrow" size={16}/>
            <TraceStep label="Implementation" values={[...implementation, ...row.artifacts]} emptyLabel="No component, software, or artifact" tone="implementation"/>
            <ArrowRight className="engineering-trace-arrow" size={16}/>
            <TraceStep label="Proof" values={[...proof, ...row.evidence]} emptyLabel="No verification method or evidence" tone="verification"/>
          </div>
          {expanded.has(row.requirement.id) ? <div className="engineering-trace-card-detail">
            <div><span>Functions</span><p>{row.functions.length ? row.functions.map((item) => item.label).join(" · ") : "No function allocation"}</p></div>
            <div><span>Subsystems</span><p>{row.subsystems.length ? row.subsystems.map((item) => item.label).join(" · ") : "No subsystem allocation"}</p></div>
            <div><span>Components and software</span><p>{implementation.length ? implementation.map((item) => item.label).join(" · ") : "No implementation linked"}</p></div>
            <div><span>Artifacts and proof</span><p>{[...row.artifacts, ...proof.map((item) => typeof item === "string" ? item : item.description || item.label || item.id), ...row.evidence.map((item) => item.label || item.id)].filter(Boolean).join(" · ") || "No artifact, verification, or evidence linked"}</p></div>
          </div> : null}
        </article>;
      })}
      {!visibleRows.length ? <div className="engineering-traceability-empty">No requirements match this traceability filter.</div> : null}
    </div>
  </div>;
}

function GraphView({ graph, model, selected, onSelect, worldRef, viewportRef, onViewportPointerDown, onViewportWheel, compareMode }) {
  const path = useMemo(() => tracePath(model, selected?.id), [model, selected]);
  const findingsByEntityId = useMemo(() => {
    const index = new Map();
    for (const finding of model.health.findings || []) {
      const entityId = finding?.entityId || finding?.entity_id;
      if (!entityId) continue;
      const bucket = index.get(entityId);
      if (bucket) bucket.push(finding);
      else index.set(entityId, [finding]);
    }
    return index;
  }, [model.health.findings]);
  const selectedRelationshipId = selected?.entityType === "relationship" ? selected.id : "";
  const selectRelationship = useCallback((item) => onSelect({ ...item, entityType: "relationship" }), [onSelect]);
  return <div ref={viewportRef} className="engineering-graph-viewport" onPointerDown={onViewportPointerDown} onWheel={onViewportWheel}>
    <div ref={worldRef} className="engineering-graph-world" style={{ width: graph.bounds.width, height: graph.bounds.height }} onClick={() => onSelect(null)}>
      {graph.columns.map((column) => <div key={column.id} className="engineering-graph-column-label" style={{ left: column.x, top: column.y, width: column.width }}><span>{column.label}</span><strong>{column.count}</strong></div>)}
      <svg className="engineering-map-edge-layer" width={graph.bounds.width} height={graph.bounds.height} viewBox={`0 0 ${graph.bounds.width} ${graph.bounds.height}`}>
        <defs><marker id="engineering-map-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8z" fill="context-stroke"/></marker></defs>
        {graph.relationships.map((edge) => {
          const related = path.relationshipIds.has(edge.id) || (path.nodeIds.has(edge.from) && path.nodeIds.has(edge.to));
          const muted = Boolean(selected) && !related && selectedRelationshipId !== edge.id;
          return <GraphEdge key={edge.id} edge={edge} selected={selectedRelationshipId === edge.id} related={related} muted={muted} onSelect={selectRelationship}/>;
        })}
      </svg>
      {graph.nodes.map((node) => {
        const related = path.nodeIds.has(node.id);
        const muted = Boolean(selected) && !related && selected.id !== node.id;
        return <EntityCard key={node.id} node={node} selected={selected?.id === node.id} related={related} muted={muted} findings={findingsByEntityId.get(node.id) || []} compareMode={compareMode} onSelect={onSelect}/>;
      })}
    </div>
  </div>;
}

export default function ArchitectureLanes({
  systemMap,
  systemModel,
  architecture,
  projectTitle,
  revision,
  selectedNodeId,
  selectedRelationshipId,
  onSelectNode,
  onSelectRelationship,
  onViewElectrical,
  onOpenDestination,
  onToggleAssistant,
  assistantOpen = false,
  assistantInset = 0,
}) {
  const model = useMemo(() => normalizeEngineeringSystemModel(systemModel, systemMap, architecture), [systemModel, systemMap, architecture]);
  const [view, setView] = useState("system");
  const [level, setLevel] = useState(() => typeof sessionStorage !== "undefined" ? sessionStorage.getItem("maverick.systemMap.level") || "subsystem" : "subsystem");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [domainFilter, setDomainFilter] = useState("all");
  const [selected, setSelected] = useState(null);
  const [compareMode, setCompareMode] = useState(false);
  const viewportRef = useRef(null);
  const graphViewportRef = useRef(null);
  const worldRef = useRef(null);
  const transformRef = useRef({ zoom: 1, x: 20, y: 20 });
  const dragRef = useRef(null);
  const paintFrameRef = useRef(0);
  const wheelCommitTimerRef = useRef(0);
  const graph = useMemo(() => buildEngineeringGraph(model, { view, level, search, statusFilter, domainFilter }), [model, view, level, search, statusFilter, domainFilter]);

  useEffect(() => { if (selectedNodeId) setSelected(model.entityById.get(selectedNodeId) || null); }, [selectedNodeId, model]);
  useEffect(() => {
    if (!selectedRelationshipId) return;
    const rel = engineeringRelationships(model).find((item) => item.id === selectedRelationshipId);
    if (rel) setSelected({...rel, entityType:"relationship"});
  }, [selectedRelationshipId, model]);
  useEffect(() => { if (typeof sessionStorage !== "undefined") sessionStorage.setItem("maverick.systemMap.level", level); }, [level]);

  const paintTransform = useCallback((nextTransform, immediate = false) => {
    transformRef.current = nextTransform;
    const paint = () => {
      paintFrameRef.current = 0;
      if (!worldRef.current) return;
      const { x, y, zoom } = transformRef.current;
      const deviceScale = Math.max(1, Number(window.devicePixelRatio) || 1);
      const crispX = Math.round(x * deviceScale) / deviceScale;
      const crispY = Math.round(y * deviceScale) / deviceScale;
      worldRef.current.style.transform = `translate(${crispX}px, ${crispY}px) scale(${zoom})`;
    };
    if (immediate) {
      if (paintFrameRef.current) cancelAnimationFrame(paintFrameRef.current);
      paint();
      return;
    }
    if (!paintFrameRef.current) paintFrameRef.current = requestAnimationFrame(paint);
  }, []);

  const commitTransform = useCallback((nextTransform) => {
    paintTransform(nextTransform, true);
  }, [paintTransform]);

  const setInteractionActive = useCallback((active) => {
    const viewport = graphViewportRef.current;
    if (!viewport) return;
    if (active) {
      viewport.classList.add("is-interacting");
      return;
    }
    requestAnimationFrame(() => viewport.classList.remove("is-interacting"));
  }, []);

  useLayoutEffect(() => {
    paintTransform(transformRef.current, true);
  }, [paintTransform, graph.bounds.width, graph.bounds.height]);

  useEffect(() => () => {
    if (paintFrameRef.current) cancelAnimationFrame(paintFrameRef.current);
    if (wheelCommitTimerRef.current) window.clearTimeout(wheelCommitTimerRef.current);
  }, []);

  const fitView = useCallback(() => {
    const viewport = viewportRef.current;
    if (!viewport || view === "interfaces" || view === "traceability") return;
    const rect = viewport.getBoundingClientRect();
    const availableWidth = Math.max(320, rect.width - 20);
    const availableHeight = Math.max(260, rect.height - 20);
    const nextZoom = Math.max(.72, Math.min(1.12, availableWidth / graph.bounds.width, availableHeight / graph.bounds.height));
    commitTransform({
      zoom: nextZoom,
      x: Math.max(10, (availableWidth - graph.bounds.width * nextZoom) / 2),
      y: Math.max(10, (availableHeight - graph.bounds.height * nextZoom) / 2),
    });
  }, [commitTransform, graph.bounds, view]);
  useEffect(() => { const id = requestAnimationFrame(fitView); return () => cancelAnimationFrame(id); }, [fitView, view, level]);

  const selectEntity = useCallback((entity) => {
    setSelected(entity);
    if (!entity) { onSelectNode?.(null); onSelectRelationship?.(null); return; }
    if (entity.entityType === "relationship") onSelectRelationship?.(entity);
    else { onSelectNode?.(entity); onSelectRelationship?.(null); }
  }, [onSelectNode, onSelectRelationship]);
  const pointerDown = useCallback((event) => {
    if (event.button !== 0 || event.target.closest("button, select, input")) return;
    const current = transformRef.current;
    dragRef.current = { x: event.clientX, y: event.clientY, startX: current.x, startY: current.y };
    setInteractionActive(true);
    event.currentTarget.setPointerCapture?.(event.pointerId);
  }, [setInteractionActive]);
  const pointerMove = useCallback((event) => {
    const drag = dragRef.current;
    if (!drag) return;
    const current = transformRef.current;
    paintTransform({
      zoom: current.zoom,
      x: drag.startX + event.clientX - drag.x,
      y: drag.startY + event.clientY - drag.y,
    });
  }, [paintTransform]);
  const pointerUp = useCallback(() => {
    if (!dragRef.current) return;
    dragRef.current = null;
    setInteractionActive(false);
  }, [setInteractionActive]);
  const wheel = useCallback((event) => {
    // A normal two-finger gesture pans the canvas. Pinch-to-zoom is reported by
    // browsers as a ctrl/meta wheel gesture, so only that path changes zoom.
    event.preventDefault();
    const current = transformRef.current;
    let next;
    if (event.ctrlKey || event.metaKey) {
      const rect = event.currentTarget.getBoundingClientRect();
      const pointerX = event.clientX - rect.left;
      const pointerY = event.clientY - rect.top;
      const factor = event.deltaY < 0 ? 1.08 : 0.92;
      const nextZoom = Math.max(.72, Math.min(1.7, current.zoom * factor));
      const scaleRatio = nextZoom / current.zoom;
      next = {
        zoom: nextZoom,
        x: pointerX - (pointerX - current.x) * scaleRatio,
        y: pointerY - (pointerY - current.y) * scaleRatio,
      };
    } else {
      next = {
        zoom: current.zoom,
        x: current.x - event.deltaX,
        y: current.y - event.deltaY,
      };
    }
    setInteractionActive(true);
    paintTransform(next);
    if (wheelCommitTimerRef.current) window.clearTimeout(wheelCommitTimerRef.current);
    wheelCommitTimerRef.current = window.setTimeout(() => {
      wheelCommitTimerRef.current = 0;
      setInteractionActive(false);
    }, 110);
  }, [paintTransform, setInteractionActive]);

  return <section className={`engineering-system-map ${assistantOpen ? "assistant-open" : ""}`} style={{ right: `${Math.max(0, Number(assistantInset) || 0)}px` }} ref={viewportRef} onPointerMove={pointerMove} onPointerUp={pointerUp} onPointerCancel={pointerUp}>
    <div className="engineering-system-map-toolbar">
      <nav aria-label="System Map views">{VIEW_OPTIONS.map((item) => { const Icon=item.icon; return <button key={item.id} type="button" className={view===item.id?"active":""} onClick={()=>{setView(item.id);setSelected(null);}}><Icon size={14}/>{item.label}</button>; })}</nav>
      <label className="engineering-map-search"><Search size={13}/><input value={search} onChange={(event)=>setSearch(event.target.value)} placeholder="Search system"/></label>
      {(view === "system" || view === "functions") ? <>
        <select value={level} onChange={(event)=>setLevel(event.target.value)} aria-label="Map level"><option value="subsystem">Subsystem level</option><option value="component">Component level</option></select>
        <select value={statusFilter} onChange={(event)=>setStatusFilter(event.target.value)} aria-label="Status filter"><option value="all">All statuses</option><option value="unconfirmed">Unconfirmed</option><option value="needs_review">Needs review</option><option value="blocked">Blocked</option><option value="current">Current</option></select>
        <select value={domainFilter} onChange={(event)=>setDomainFilter(event.target.value)} aria-label="Domain filter"><option value="all">All domains</option><option value="mechanical">Mechanical</option><option value="electrical">Electrical</option><option value="software">Software</option><option value="cross_domain">Cross-domain</option></select>
      </> : null}
      <button type="button" className={compareMode?"active":""} onClick={()=>setCompareMode((value)=>!value)} title="Compare revision state"><GitCompareArrows size={14}/><span>Compare</span></button>
      <button type="button" className={`engineering-map-assistant-button ${assistantOpen ? "active" : ""}`} onClick={onToggleAssistant} aria-pressed={assistantOpen} aria-label={assistantOpen ? "Close AI Assistant" : "Open AI Assistant"} title={assistantOpen ? "Close AI Assistant" : "Open AI Assistant"}><Sparkles size={14}/><span>AI Assistant</span></button>
    </div>
    <div className={`engineering-system-map-body view-${view}`}>
      {view === "system" || view === "functions" ? <GraphView graph={graph} model={model} selected={selected} onSelect={selectEntity} worldRef={worldRef} viewportRef={graphViewportRef} onViewportPointerDown={pointerDown} onViewportWheel={wheel} compareMode={compareMode}/> : null}
      {view === "interfaces" ? <InterfacesView model={model} selected={selected} onSelect={selectEntity}/> : null}
      {view === "traceability" ? <TraceabilityView model={model} selectedId={selected?.id} onSelect={selectEntity}/> : null}
      {(view === "system" || view === "functions") ? <div className="engineering-map-canvas-controls" role="group" aria-label="System Map zoom controls">
        <button type="button" onClick={()=>{const current=transformRef.current;commitTransform({...current,zoom:Math.max(.72,current.zoom*.86)});}} aria-label="Zoom out" title="Zoom out"><ZoomOut size={17}/></button>
        <button type="button" onClick={fitView} aria-label="Fit system map to view" title="Fit to view"><Maximize2 size={15}/><span>Fit</span></button>
        <button type="button" onClick={()=>{const current=transformRef.current;commitTransform({...current,zoom:Math.min(1.7,current.zoom*1.16)});}} aria-label="Zoom in" title="Zoom in"><ZoomIn size={17}/></button>
        <button type="button" onClick={()=>commitTransform({zoom:1,x:20,y:20})} aria-label="Reset system map view" title="Reset view"><RotateCcw size={16}/></button>
      </div> : null}
    </div>
    <footer className="engineering-system-map-legend"><span><i className="legend-requirement"/>Requirement</span><span><i className="legend-function"/>Function</span><span><i className="legend-subsystem"/>Subsystem</span><span><i className="legend-component"/>Component</span><span><i className="legend-software"/>Software</span><span><AlertTriangle size={11}/>Issue</span><span><CircleHelp size={11}/>Inferred / unconfirmed</span></footer>
  </section>;
}
