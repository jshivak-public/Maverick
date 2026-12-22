import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import "./ArduinoNanoPage.css";
import { apiFetch, apiUrl } from "./apiConfig";
import { Cable, Minus, Palette, Plus, RotateCcw, SlidersHorizontal } from "lucide-react";

import {
  GRID_SIZE,
  SENSOR_SCALE,
  NANO_SCALE,
  PART_HALF_WIDTH,
  PART_SNAP_RADIUS,
  NANO_VIEW_W,
  NANO_VIEW_H,
  NANO_VERTICAL_NUDGE,
  PART_VERTICAL_NUDGE,
  DEFAULT_COMPONENT,
  PART_PALETTE,
  clamp,
  snapToGrid,
} from "./schematic/constants";

import { leftPins, rightPins } from "./schematic/pins";

import {
  getSensorMetrics,
  getIcGeometry,
  getPlacedPartY,
} from "./schematic/geometry";

import ArduinoNanoSymbol from "./schematic/ArduinoNanoSymbol";
import DatasheetSymbol from "./schematic/DatasheetSymbol";
import SchematicPart from "./schematic/SchematicPart";
import {
  generatedPartPinTargets,
  hydrateSchematicTrace,
  schematicDomainFramesFromParts,
  serializeSchematicTrace,
  upgradeGeneratedSchematicLayout,
} from "./schematic/architectureToSchematic.js";
import {
  routeDirectNetLabelStub,
  routeIntersectsObstacles,
  routeOrthogonalGrid,
  shouldUseGeneratedObstacleRouter,
  routeSeriesInline,
} from "./schematic/orthogonalRouter.js";
import { semanticNetDescriptor, SCHEMATIC_NET_CATEGORIES } from "./schematic/netSemantics.js";
import {
  DEFAULT_CONNECTION_DISPLAY_MODES,
  normalizeConnectionDisplayModes,
  shouldRenderLogicalConnection,
  shouldRenderNetLabelStub,
  shouldShowGeneratedNetLabel,
} from "./schematic/connectionDisplay.js";
import { routeIntegrityIssueRecords, validateRenderedRoute } from "./schematic/routeIntegrity.js";
import { clientPointToSchematicPoint, markManualPartPosition, mergeHydratedParts } from "./schematic/editorState.js";
import {
  projectSchematicPartForVerification,
  schematicRealizationPresentation,
} from "./schematic/generationState.js";
import {
  assignTraceToNet,
  collectNetRecords,
  EDITABLE_NET_CLASSES,
  nextNetId,
  renameNet,
} from "./schematic/netEditing.js";

function traceWithPatch(trace, patch) {
  if (Array.isArray(trace)) {
    const next = trace.map((point) => ({ ...point }));
    Object.assign(next, trace, patch);
    return next;
  }
  return { ...(trace || {}), ...patch };
}

function traceDashArray(style) {
  if (style === "dashed") return "12 8";
  if (style === "dotted") return "2 7";
  if (style === "dash-dot") return "12 6 2 6";
  return undefined;
}

function traceInlineStyle(trace) {
  return {
    ...(trace?.displayColor ? { stroke: trace.displayColor } : {}),
    ...(trace?.lineStyle && trace.lineStyle !== "solid" ? { strokeDasharray: traceDashArray(trace.lineStyle) } : {}),
    ...(trace?.lineWidth ? { strokeWidth: Number(trace.lineWidth) } : {}),
  };
}

export default function ArduinoNanoPage({
  uploadedPdf: sidebarUploadedPdf,
  connectionData = null,
  workspaceKey = "default-connections",
  externalStateRevision = "0:0",
  initialState = null,
  onStateChange,
  onHydratedState,
  showLegacyCore = true,
  title = "",
  focusRequest = null,
  assistantInset = 0,
  netEditorActive = false,
  onNetInspectorChange,
  onNetControllerReady,
  generationActive = false,
  generationState = null,
}) {
  const initialWorkspaceState = upgradeGeneratedSchematicLayout(initialState || {});
  const canvasRef = useRef(null);
  const worldRef = useRef(null);
  const dragRef = useRef(null);
  const componentDragRef = useRef(null);
  const traceDragRef = useRef(null);
  const segmentDragRef = useRef(null);
  const traceClickTimerRef = useRef(null);
  const blankIcUploadInputRef = useRef(null);
  const blankIcUploadTargetRef = useRef(null);
  const hydratingWorkspaceRef = useRef(false);
  const hydratedWorkspaceKeyRef = useRef(workspaceKey);
  const stateEmitTimerRef = useRef(null);
  const externalStateRevisionRef = useRef(externalStateRevision);
  const focusClearTimerRef = useRef(null);
  const generatedRouteCacheRef = useRef(new Map());
  const panFrameRef = useRef(null);
  const zoomFrameRef = useRef(null);
  const zoomCommitTimerRef = useRef(null);
  const pendingHydrationReceiptRef = useRef(null);
  const hydratedGenerationCommitIdRef = useRef(String(initialWorkspaceState.generationCommitId || ""));
  const hydratedGenerationExpectedPartCountRef = useRef(Number(initialWorkspaceState.generationExpectedPartCount) || 0);
  const hydratedGenerationExpectedNetCountRef = useRef(Number(initialWorkspaceState.generationExpectedNetCount) || 0);

  const [zoom, setZoom] = useState(initialWorkspaceState.zoom || 1);
  const [offset, setOffset] = useState(initialWorkspaceState.offset || { x: 0, y: 0 });
  const zoomRef = useRef(initialWorkspaceState.zoom || 1);
  const offsetRef = useRef(initialWorkspaceState.offset || { x: 0, y: 0 });
  const [nanoPos, setNanoPos] = useState(initialWorkspaceState.nanoPos || { x: 0, y: 0 });
  const [uploadedComponent, setUploadedComponent] = useState(
    initialWorkspaceState.uploadedComponent || DEFAULT_COMPONENT,
  );
  const [mode, setMode] = useState(initialWorkspaceState.mode || "select");
  const [placingPart, setPlacingPart] = useState(null);
  const [placingPoint, setPlacingPoint] = useState(null);

  const [traces, setTraces] = useState(
    Array.isArray(initialWorkspaceState.traces)
      ? initialWorkspaceState.traces.map(hydrateSchematicTrace)
      : [],
  );
  const [strapTraces, setStrapTraces] = useState(
    Array.isArray(initialWorkspaceState.strapTraces)
      ? initialWorkspaceState.strapTraces.map(hydrateSchematicTrace)
      : [],
  );
  const [activeTrace, setActiveTrace] = useState([]);
  const [schematicParts, setSchematicParts] = useState(initialWorkspaceState.schematicParts || []);
  const nextPartIdRef = useRef(Number(initialWorkspaceState.nextPartId) || 1);
  const [partsPalettePos, setPartsPalettePos] = useState(
    initialWorkspaceState.partsPalettePos || { x: 24, y: 110 },
  );
  const partsPaletteDragRef = useRef(null);

  const [cursorPoint, setCursorPoint] = useState(null);
  const [traceMenu, setTraceMenu] = useState(null);
  const [selectedTrace, setSelectedTrace] = useState(null);
  const [hoveredPin, setHoveredPin] = useState(null);
  const [isGenerating, setIsGenerating] = useState(false);
  const [uploadedPdf, setUploadedPdf] = useState(sidebarUploadedPdf || null);
  const [focusedPartId, setFocusedPartId] = useState(null);
  const [renderedRouteIssues, setRenderedRouteIssues] = useState(
    Array.isArray(initialWorkspaceState.renderedRouteIssues) ? initialWorkspaceState.renderedRouteIssues : [],
  );
  const [pendingHydrationCommitId, setPendingHydrationCommitId] = useState("");
  const [highlightedNetCategory, setHighlightedNetCategory] = useState("");
  const [highlightedNetId, setHighlightedNetId] = useState("");
  const [hiddenNetIds, setHiddenNetIds] = useState(initialWorkspaceState.hiddenNetIds || []);
  const [connectionDisplayModes, setConnectionDisplayModes] = useState(
    normalizeConnectionDisplayModes(
      initialWorkspaceState.connectionDisplayModes || DEFAULT_CONNECTION_DISPLAY_MODES,
    ),
  );
  const [activeDockPanel, setActiveDockPanel] = useState("key");
  const [dockCollapsed, setDockCollapsed] = useState(false);
  const [traceDraftNotice, setTraceDraftNotice] = useState("");
  const [artifactViewMode, setArtifactViewMode] = useState(
    generationState?.working === true ? "working" : "verified",
  );
  useEffect(() => {
    setArtifactViewMode(generationState?.working === true ? "working" : "verified");
  }, [workspaceKey]);
  useEffect(() => {
    if (generationState?.working !== true) setArtifactViewMode("verified");
  }, [generationState?.working]);
  const schematicAuthority = schematicRealizationPresentation({
    ...(generationState || {}),
    artifactViewMode,
  });
  const showSchematicAuthority = Boolean(
    generationState?.working === true
      || schematicAuthority.status === "complete_reviewable",
  );
  const verificationProjectionActive = generationState?.working === true && artifactViewMode === "verified";
  const wireKeyOpen = !dockCollapsed && activeDockPanel === "key";
  const traceStyleOpen = !dockCollapsed && activeDockPanel === "trace";
  const connectionDisplayOpen = !dockCollapsed && activeDockPanel === "connections";
  const schematicDomainFrames = useMemo(
    () => schematicDomainFramesFromParts(schematicParts),
    [schematicParts],
  );

  const startPartsPaletteDrag = (e) => {
    e.stopPropagation();

    partsPaletteDragRef.current = {
      x: e.clientX,
      y: e.clientY,
      startPos: partsPalettePos,
    };

    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const movePartsPaletteDrag = (e) => {
    if (!partsPaletteDragRef.current) return;

    e.stopPropagation();

    setPartsPalettePos({
      x: partsPaletteDragRef.current.startPos.x + (e.clientX - partsPaletteDragRef.current.x),
      y: partsPaletteDragRef.current.startPos.y + (e.clientY - partsPaletteDragRef.current.y),
    });
  };

  const toggleDockPanel = (panel) => {
    setDockCollapsed(false);
    setActiveDockPanel((current) => (current === panel ? "" : panel));
  };

  const toggleDockCollapsed = () => {
    setDockCollapsed((collapsed) => {
      const next = !collapsed;
      if (!next && !activeDockPanel) setActiveDockPanel("key");
      return next;
    });
  };

  const setConnectionDisplayMode = (group, modeValue) => {
    setConnectionDisplayModes((current) => normalizeConnectionDisplayModes({
      ...current,
      [group]: modeValue,
    }));
  };

  const setAllConnectionDisplayModes = (modeValue) => {
    setConnectionDisplayModes(normalizeConnectionDisplayModes({
      power: modeValue,
      buses: modeValue,
    }));
  };

  const stopPartsPaletteDrag = (e) => {
    partsPaletteDragRef.current = null;

    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {}
  };

  const traceSignature = (trace) => {
    return getResolvedTracePoints(trace)
      .map((p) => `${Math.round(p.x)},${Math.round(p.y)}`)
      .join("|");
  };

  const endpointWithNearbyPin = (point) => {
    if (!point) return point;
    if (point.pinId) return point;
    const resolved = resolveTracePoint(point);
    const nearest = getPinTargets().reduce((best, pin) => {
      const distance = Math.hypot(resolved.x - pin.x, resolved.y - pin.y);
      if (distance > Math.max(PART_SNAP_RADIUS, 24)) return best;
      return !best || distance < best.distance ? { pin, distance } : best;
    }, null);
    return nearest ? { pinId: nearest.pin.id } : point;
  };

  const commitManualTrace = (points) => {
    const cleaned = cleanTracePoints(points);
    if (cleaned.length < 2) return false;

    const snapped = [...cleaned];
    snapped[0] = endpointWithNearbyPin(snapped[0]);
    snapped[snapped.length - 1] = endpointWithNearbyPin(snapped[snapped.length - 1]);

    const firstPinId = snapped[0]?.pinId;
    const lastPinId = snapped[snapped.length - 1]?.pinId;
    if (!firstPinId || !lastPinId || firstPinId === lastPinId) return false;

    const nextTrace = makeManualTrace(snapped);
    const nextSignature = traceSignature(nextTrace);
    setTraces((saved) => {
      const alreadyExists = saved.some((trace) => traceSignature(trace) === nextSignature);
      return alreadyExists ? saved : [...saved, nextTrace];
    });
    return true;
  };

  const finishActiveTrace = ({ discardInvalid = false } = {}) => {
    if (!activeTrace.length) {
      setTraceDraftNotice("");
      return true;
    }

    const committed = commitManualTrace(activeTrace);
    if (committed) {
      setActiveTrace([]);
      setTraceDraftNotice("");
      return true;
    }

    if (discardInvalid) {
      setActiveTrace([]);
      setTraceDraftNotice("");
      return true;
    }

    setTraceDraftNotice("Finish the trace on a second component pin before exiting trace mode.");
    return false;
  };

  const handleDatasheetUpload = async (file) => {
    try {
      setUploadedPdf(file);
      if (!file) return;

      const formData = new FormData();
      formData.append("pdf", file);

      const response = await apiFetch(
        apiUrl("api/extract-component"),
        {
          method: "POST",
          body: formData,
        }
      );

      const rawText = await response.text();
      console.log("EXTRACT RAW:", rawText);

      let data;
      try {
        data = JSON.parse(rawText);
      } catch {
        throw new Error(
          `Backend did not return JSON. Status: ${response.status}. Raw: ${rawText.slice(
            0,
            500
          )}`
        );
      }

      if (!response.ok || data.error) {
        throw new Error(data.error || "Failed to extract component");
      }

      const component = data.component;

      const scale = SENSOR_SCALE;

      setUploadedComponent({
        id: "sensor-1",
        ref: component.ref || "U2",
        name: component.name || file.name.replace(".pdf", ""),
        type: component.type || "Sensor",
        protocols: component.protocols || [],
        pins: component.pins || [],
        scale: scale,
        x: snapToGrid(300 + Math.max(0, (component.pins || []).length - 8) * GRID_SIZE * 2),
        y: 0,
      });
    } catch (error) {
      console.error(error);
      alert(error.message || "Failed to extract component");
    }
  };

  const uploadSchematicForPart = async (file, partId) => {
  if (!file) {
    alert("No PDF selected.");
    return;
  }

  if (!partId) {
    alert("No component was selected for schematic upload. Right-click the part again and choose Upload Schematic.");
    return;
  }

  try {
    setIsGenerating(true);

    const targetPart = schematicParts.find((part) => part.id === partId);

    if (!targetPart) {
      alert(`Could not find component with id: ${partId}`);
      return;
    }

    const formData = new FormData();
    formData.append("pdf", file);

    const response = await apiFetch(apiUrl("api/extract-component"), {
      method: "POST",
      body: formData,
    });

    const rawText = await response.text();
    console.log("UPLOAD SCHEMATIC RAW:", rawText);

    let data;

    try {
      data = JSON.parse(rawText);
    } catch {
      throw new Error(
        `Backend did not return JSON. Status: ${response.status}. Raw: ${rawText.slice(0, 500)}`
      );
    }

    if (!response.ok || data.error) {
      throw new Error(data.error || "Failed to extract schematic");
    }

    const component = data.component || {};
    const pins = component.pins || [];
    const componentName = component.name || file.name.replace(/\.pdf$/i, "");

    setSchematicParts((current) =>
      current.map((part) =>
        part.id === partId
          ? {
              ...part,
              type: "datasheet_ic",
              ref: component.ref || part.ref || part.label || "U?",
              label: componentName,
              name: componentName,
              protocols: component.protocols || [],
              pins,
              pinCount: Math.max(pins.length || part.pinCount || 8, 4),
              sourceFileName: file.name,
              sourcePdf: file,
            }
          : part
      )
    );

    setTraceMenu(null);
    setSelectedTrace(null);
  } catch (error) {
    console.error(error);
    alert(error.message || "Failed to upload schematic");
  } finally {
    blankIcUploadTargetRef.current = null;

    if (blankIcUploadInputRef.current) {
      blankIcUploadInputRef.current.value = "";
    }

    setIsGenerating(false);
  }
};

  const handleBlankIcUploadChange = (e) => {
    const file = e.target.files?.[0] || null;
    const partId = blankIcUploadTargetRef.current;

    console.log("SCHEMATIC FILE SELECTED:", {
      fileName: file?.name,
      partId,
    });

    uploadSchematicForPart(file, partId);
  };

  const triggerBlankIcUpload = (partId) => {
    blankIcUploadTargetRef.current = partId;

    const input = blankIcUploadInputRef.current;

    if (!input) {
      alert("Upload input is not mounted. Add the hidden input in the JSX.");
      return;
    }

    input.value = "";
    input.click();
  };

  useEffect(() => {
    hydratingWorkspaceRef.current = true;
    externalStateRevisionRef.current = externalStateRevision;
    if (stateEmitTimerRef.current) {
      window.clearTimeout(stateEmitTimerRef.current);
      stateEmitTimerRef.current = null;
    }
    const state = upgradeGeneratedSchematicLayout(initialState || {});
    setZoom(Number.isFinite(state.zoom) ? state.zoom : 1);
    setOffset(state.offset || { x: 0, y: 0 });
    setNanoPos(state.nanoPos || { x: 0, y: 0 });
    setUploadedComponent(state.uploadedComponent || DEFAULT_COMPONENT);
    setMode(state.mode || "select");
    const incomingTraces = Array.isArray(state.traces) ? state.traces.map(hydrateSchematicTrace) : [];
    const incomingStrapTraces = Array.isArray(state.strapTraces) ? state.strapTraces.map(hydrateSchematicTrace) : [];
    setTraces(incomingTraces);
    setStrapTraces(incomingStrapTraces);
    setActiveTrace([]);
    const incomingParts = Array.isArray(state.schematicParts) ? state.schematicParts : [];
    const sameWorkspace = hydratedWorkspaceKeyRef.current === workspaceKey;
    setSchematicParts((current) => sameWorkspace ? mergeHydratedParts(current, incomingParts) : incomingParts);
    hydratedWorkspaceKeyRef.current = workspaceKey;
    setPartsPalettePos(state.partsPalettePos || { x: 24, y: 110 });
    setUploadedPdf(sidebarUploadedPdf || null);
    setCursorPoint(null);
    setHoveredPin(null);
    setSelectedTrace(null);
    setTraceMenu(null);
    setPlacingPart(null);
    setPlacingPoint(null);
    setRenderedRouteIssues(Array.isArray(state.renderedRouteIssues) ? state.renderedRouteIssues : []);
    setHighlightedNetCategory("");
    setHighlightedNetId("");
    setHiddenNetIds(Array.isArray(state.hiddenNetIds) ? state.hiddenNetIds : []);
    setConnectionDisplayModes(normalizeConnectionDisplayModes(
      state.connectionDisplayModes || DEFAULT_CONNECTION_DISPLAY_MODES,
    ));
    nextPartIdRef.current = Number(state.nextPartId) || 1;

    const commitId = String(state.generationCommitId || "");
    hydratedGenerationCommitIdRef.current = commitId;
    hydratedGenerationExpectedPartCountRef.current = Number(state.generationExpectedPartCount) || 0;
    hydratedGenerationExpectedNetCountRef.current = Number(state.generationExpectedNetCount) || 0;
    pendingHydrationReceiptRef.current = commitId ? {
      commitId,
      workspaceKey,
      externalStateRevision,
      partCount: incomingParts.length,
      traceCount: incomingTraces.length + incomingStrapTraces.length,
      generatedAt: Number(state.generatedAt) || 0,
      initialRouteIssues: Array.isArray(state.renderedRouteIssues) ? state.renderedRouteIssues : [],
    } : null;
    setPendingHydrationCommitId(commitId);

    let cancelled = false;
    const hydrationFrame = window.requestAnimationFrame(() => {
      if (cancelled) return;
      hydratingWorkspaceRef.current = false;
    });

    return () => {
      cancelled = true;
      window.cancelAnimationFrame(hydrationFrame);
    };
  }, [workspaceKey, externalStateRevision, onHydratedState]);

  useEffect(() => {
    if (hydratingWorkspaceRef.current || !onStateChange) return undefined;
    if (stateEmitTimerRef.current) window.clearTimeout(stateEmitTimerRef.current);
    const scheduledExternalRevision = externalStateRevisionRef.current;
    stateEmitTimerRef.current = window.setTimeout(() => {
      if (hydratingWorkspaceRef.current || scheduledExternalRevision !== externalStateRevisionRef.current) return;
      const sanitizePart = (part) => {
        if (!part || typeof part !== "object") return part;
        const { sourcePdf, ...serializable } = part;
        return {
          ...serializable,
          ...(sourcePdf?.name
            ? {
                sourceFileName: serializable.sourceFileName || sourcePdf.name,
                sourcePdfUnavailableAfterReload: true,
              }
            : {}),
        };
      };
      onStateChange({
        generationCommitId: hydratedGenerationCommitIdRef.current,
        generationExpectedPartCount: hydratedGenerationExpectedPartCountRef.current,
        generationExpectedNetCount: hydratedGenerationExpectedNetCountRef.current,
        zoom,
        offset,
        nanoPos,
        uploadedComponent: sanitizePart(uploadedComponent),
        mode,
        traces: traces.map(serializeSchematicTrace),
        strapTraces: strapTraces.map(serializeSchematicTrace),
        schematicParts: schematicParts.map(sanitizePart),
        partsPalettePos,
        nextPartId: nextPartIdRef.current,
        connectionData,
        renderedRouteIssues,
        hiddenNetIds,
        connectionDisplayModes,
      });
    }, 220);

    return () => {
      if (stateEmitTimerRef.current) {
        window.clearTimeout(stateEmitTimerRef.current);
        stateEmitTimerRef.current = null;
      }
    };
  }, [
    zoom,
    offset,
    nanoPos,
    uploadedComponent,
    mode,
    traces,
    strapTraces,
    schematicParts,
    partsPalettePos,
    connectionData,
    renderedRouteIssues,
    hiddenNetIds,
    connectionDisplayModes,
    onStateChange,
    workspaceKey,
  ]);

  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        clearTraceClickTimer();
        if (mode === "trace" && !finishActiveTrace()) return;
        setMode("select");
        setCursorPoint(null);
        setTraceMenu(null);
        setHoveredPin(null);
        setSelectedTrace(null);
        setPlacingPart(null);
        setPlacingPoint(null);
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  useEffect(() => {
    if (!sidebarUploadedPdf) return;
    handleDatasheetUpload(sidebarUploadedPdf);
  }, [sidebarUploadedPdf]);

  useEffect(() => {
    const onPartSelected = (e) => {
      setPlacingPart(e.detail);
      setPlacingPoint(null);

      clearTraceClickTimer();
      finishActiveTrace({ discardInvalid: true });
      setMode("select");
      setTraceMenu(null);
      setSelectedTrace(null);
      setHoveredPin(null);
    };

    window.addEventListener("vibecode-part-selected", onPartSelected);

    return () => {
      window.removeEventListener("vibecode-part-selected", onPartSelected);
    };
  }, []);

  const setCanvasMovementActive = (active) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    canvas.classList.toggle("is-moving", Boolean(active));
  };

  const applyWorldTransform = (nextZoom, nextOffset) => {
    const dpr = Math.max(1, Number(window.devicePixelRatio) || 1);
    const x = Math.round(Number(nextOffset.x || 0) * dpr) / dpr;
    const y = Math.round(Number(nextOffset.y || 0) * dpr) / dpr;
    if (worldRef.current) worldRef.current.style.transform = `translate(${x}px, ${y}px) scale(${nextZoom})`;
  };

  useEffect(() => {
    zoomRef.current = zoom;
    offsetRef.current = offset;
    applyWorldTransform(zoom, offset);
  }, [zoom, offset]);

  useEffect(() => () => {
    if (panFrameRef.current) window.cancelAnimationFrame(panFrameRef.current);
  }, []);

  const applyViewportTransform = (nextZoom, nextOffset, { commit = true } = {}) => {
    zoomRef.current = nextZoom;
    offsetRef.current = nextOffset;
    if (zoomFrameRef.current) window.cancelAnimationFrame(zoomFrameRef.current);
    zoomFrameRef.current = window.requestAnimationFrame(() => {
      applyWorldTransform(nextZoom, nextOffset);
    });
    if (commit) {
      setZoom(nextZoom);
      setOffset(nextOffset);
    }
  };

  const zoomAtCanvasCenter = (factor) => {
    const currentZoom = zoomRef.current;
    const nextZoom = clamp(currentZoom * factor, 0.25, 5);
    const currentOffset = offsetRef.current;
    const nextOffset = { x: currentOffset.x * (nextZoom / currentZoom), y: currentOffset.y * (nextZoom / currentZoom) };
    applyViewportTransform(nextZoom, nextOffset);
  };

  const resetViewport = () => applyViewportTransform(1, { x: 0, y: 0 });

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e) => {
      if (e.target instanceof Element && e.target.closest(".schematic-canvas-dock")) return;
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const mouseX = e.clientX - rect.left;
      const mouseY = e.clientY - rect.top;
      const centerX = rect.width / 2;
      const centerY = rect.height / 2;
      const currentZoom = zoomRef.current;
      const currentOffset = offsetRef.current;
      setCanvasMovementActive(true);
      let nextZoom = currentZoom;
      let nextOffset = currentOffset;
      if (e.ctrlKey || e.metaKey) {
        nextZoom = clamp(currentZoom * Math.exp(-e.deltaY * 0.0016), 0.25, 5);
        const worldX = (mouseX - centerX - currentOffset.x) / currentZoom;
        const worldY = (mouseY - centerY - currentOffset.y) / currentZoom;
        nextOffset = { x: mouseX - centerX - worldX * nextZoom, y: mouseY - centerY - worldY * nextZoom };
      } else {
        // Trackpad/two-finger gestures pan like a document. Pinch gestures set
        // ctrlKey in Chromium and retain cursor-centered zoom.
        nextOffset = {
          x: currentOffset.x - e.deltaX,
          y: currentOffset.y - e.deltaY,
        };
      }
      applyViewportTransform(nextZoom, nextOffset, { commit: false });
      if (zoomCommitTimerRef.current) window.clearTimeout(zoomCommitTimerRef.current);
      zoomCommitTimerRef.current = window.setTimeout(() => {
        setZoom(zoomRef.current);
        setOffset(offsetRef.current);
        setCanvasMovementActive(false);
      }, 90);
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      canvas.removeEventListener("wheel", onWheel);
      if (zoomCommitTimerRef.current) window.clearTimeout(zoomCommitTimerRef.current);
      if (zoomFrameRef.current) window.cancelAnimationFrame(zoomFrameRef.current);
    };
  }, []);

  const getNanoLayout = () => {
    const scale = NANO_SCALE;

    const rawLeft = nanoPos.x - NANO_VIEW_W * scale * 0.5;
    const rawTop = nanoPos.y - NANO_VIEW_H * scale * 0.65 + NANO_VERTICAL_NUDGE;

    const firstPinLocalX = 72 - 24;
    const firstPinLocalY = 56 + 32;

    return {
      scale,
      left: snapToGrid(rawLeft + firstPinLocalX * scale) - firstPinLocalX * scale,
      top: snapToGrid(rawTop + firstPinLocalY * scale) - firstPinLocalY * scale,
    };
  };

  const getSensorLayout = () => {
    const metrics = getSensorMetrics(uploadedComponent);
    const scale = uploadedComponent.scale || SENSOR_SCALE;

    const rawLeft = uploadedComponent.x - metrics.viewW * scale * 0.5;
    const rawTop = uploadedComponent.y - metrics.viewH * scale * 0.6;

    return {
      metrics,
      scale,
      left: snapToGrid(rawLeft + metrics.leftPinX1 * scale) - metrics.leftPinX1 * scale,
      top: snapToGrid(rawTop + metrics.pinStartY * scale) - metrics.pinStartY * scale,
    };
  };

  const getPartBounds = (part) => {
    const pins = getPartPins(part);

    if (!pins.length) {
      return {
        left: part.x - 80,
        right: part.x + 80,
        top: part.y - 80,
        bottom: part.y + 80,
        pinLeft: part.x - 80,
      };
    }

    const xs = pins.map((pin) => pin.x);
    const ys = pins.map((pin) => pin.y);

    return {
      left: Math.min(...xs) - GRID_SIZE * 3,
      right: Math.max(...xs) + GRID_SIZE * 3,
      top: Math.min(...ys) - GRID_SIZE * 3,
      bottom: Math.max(...ys) + GRID_SIZE * 3,
      pinLeft: Math.min(...xs),
    };
  };

  const getSensorBounds = () => {
    const layout = getSensorLayout();
    const { metrics, scale } = layout;

    return {
      left: layout.left + metrics.leftPinX1 * scale,
      pinLeft: layout.left + metrics.leftPinX1 * scale,
      bodyLeft: layout.left + metrics.bodyX * scale,
      bodyRight: layout.left + (metrics.bodyX + metrics.bodyW) * scale,
      right: layout.left + (metrics.bodyX + metrics.bodyW) * scale,
      top: layout.top + metrics.bodyY * scale,
      bottom: layout.top + (metrics.bodyY + metrics.bodyH) * scale,
    };
  };

  const transformPoint = ({ localX, localY, component }) => {
    if (component === "nano") {
      const layout = getNanoLayout();

      return {
        x: layout.left + localX * layout.scale,
        y: layout.top + localY * layout.scale,
      };
    }

    const layout = getSensorLayout();

    return {
      x: layout.left + localX * layout.scale,
      y: layout.top + localY * layout.scale,
    };
  };

  const getPartGridY = (part) => snapToGrid(getPlacedPartY(part));

  const snapPointToGrid = (point) => ({
    ...point,
    x: snapToGrid(point.x),
    y: snapToGrid(point.y),
  });

  const getPartPins = (part) => generatedPartPinTargets(part).map((pin) => ({
    ...pin,
    component: String(part.id),
  }));

  const getWorldPointFromClient = (clientX, clientY) => {
    const rect = canvasRef.current.getBoundingClientRect();
    return clientPointToSchematicPoint({
      clientX,
      clientY,
      rect,
      offset: offsetRef.current,
      zoom: zoomRef.current,
    });
  };

  const makeSchematicPartObject = (type, label = "", x = null, y = null, options = {}) => {
    const id = `part-${nextPartIdRef.current++}`;

    const fallbackX = snapToGrid((nanoPos.x + uploadedComponent.x) / 2);
    const fallbackY = snapToGrid(nanoPos.y + 120 + schematicParts.length * 32);

    return markManualPartPosition({
      id,
      type,
      label,
      name: options.name || label,
      pinCount: options.pinCount,
      pins: options.pins || [],
      ref: options.ref,
      protocols: options.protocols || [],
      x: snapToGrid(x ?? fallbackX),
      y: snapToGrid(y ?? fallbackY),
      source: options.source || "user_added",
    }, snapToGrid(x ?? fallbackX), snapToGrid(y ?? fallbackY), 1);
  };

  const makePlacementPreviewPart = () => {
    if (!placingPart || !placingPoint) return null;

    return {
      id: "placement-preview",
      type: placingPart.type,
      label: placingPart.label,
      name: placingPart.name,
      pinCount: placingPart.pinCount,
      pins: placingPart.pins || [],
      x: placingPoint.x,
      y: placingPoint.y,
    };
  };

  const updatePlacingPreview = (e) => {
    if (!placingPart) return false;

    setPlacingPoint(getWorldPointFromClient(e.clientX, e.clientY));
    return true;
  };

  const placeSelectedPart = (e) => {
    if (!placingPart) return false;

    e.preventDefault();
    e.stopPropagation();

    const point = getWorldPointFromClient(e.clientX, e.clientY);

    const part = makeSchematicPartObject(
      placingPart.type,
      placingPart.label,
      point.x,
      point.y,
      {
        name: placingPart.name,
        pinCount: placingPart.pinCount,
        pins: placingPart.pins || [],
      }
    );

    setSchematicParts((current) => [...current, part]);

    setPlacingPart(null);
    setPlacingPoint(null);
    setTraceMenu(null);
    setSelectedTrace(null);

    return true;
  };

  const addSchematicPart = (type, label = "", options = {}) => {
    const part = makeSchematicPartObject(type, label, null, null, options);
    setSchematicParts((current) => [...current, part]);
    return part;
  };

  const handleExternalPartDrop = (e) => {
    const rawPart = e.dataTransfer.getData("application/vibecode-part");
    if (!rawPart) return;

    e.preventDefault();
    e.stopPropagation();

    let item;

    try {
      item = JSON.parse(rawPart);
    } catch {
      return;
    }

    const point = getWorldPointFromClient(e.clientX, e.clientY);

    const part = makeSchematicPartObject(
      item.type,
      item.label,
      point.x,
      point.y,
      {
        name: item.name,
        pinCount: item.pinCount,
        source: "imported",
      }
    );

    setSchematicParts((current) => [...current, part]);

    setMode("select");
    setTraceMenu(null);
    setSelectedTrace(null);
  };

  const handleExternalPartDragOver = (e) => {
    if (!Array.from(e.dataTransfer.types).includes("application/vibecode-part")) {
      return;
    }

    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  };

  const startPalettePartDrag = (e, item) => {
    if (e.button !== 0) return;

    e.preventDefault();
    e.stopPropagation();

    const point = getWorldPointFromClient(e.clientX, e.clientY);

    const part = makeSchematicPartObject(
      item.type,
      item.label,
      point.x,
      point.y,
      {
        name: item.name,
        pinCount: item.pinCount,
      }
    );

    setSchematicParts((current) => [...current, part]);

    componentDragRef.current = {
      component: `part:${part.id}`,
      x: e.clientX,
      y: e.clientY,
      startPos: part,
    };

    e.currentTarget.setPointerCapture(e.pointerId);

    setMode("select");
    setTraceMenu(null);
    setSelectedTrace(null);
  };

  const makeSupportPart = (type, label, x, y, sourcePartId = null) => {
    const id = `part-${nextPartIdRef.current++}`;

    return {
      id,
      type,
      label,
      x: snapToGrid(x),

      // y passed into this function should mean "actual pin row".
      // getPartPins() adds PART_VERTICAL_NUDGE, so subtract it here.
      y: snapToGrid(y - PART_VERTICAL_NUDGE),

      autoSupport: true,
      sourcePartId,
    };
  };

  const pinTargets = useMemo(() => {
    const sensorMetrics = getSensorMetrics(uploadedComponent);

    const nanoLeftPins = leftPins.map((pin, index) => {
      const point = transformPoint({
        component: "nano",
        localX: 72 - 24,
        localY: 56 + 32 + index * 24,
      });

      return {
        id: `nano-left-${pin[0]}`,
        component: "nano",
        number: pin[0],
        label: pin[1],
        x: point.x,
        y: point.y,
      };
    });

    const nanoRightPins = rightPins.map((pin, index) => {
      const point = transformPoint({
        component: "nano",
        localX: 72 + 216 + 24,
        localY: 56 + 32 + index * 24,
      });

      return {
        id: `nano-right-${pin[0]}`,
        component: "nano",
        number: pin[0],
        label: pin[1],
        x: point.x,
        y: point.y,
      };
    });

    const sensorPins = (uploadedComponent.pins || []).map((pin, index) => {
      const point = transformPoint({
        component: "sensor",
        localX: sensorMetrics.leftPinX1,
        localY: sensorMetrics.pinStartY + index * sensorMetrics.pinSpacing,
      });

      return {
        id: `${uploadedComponent.id}-pin-${pin.number}`,
        component: uploadedComponent.id,
        number: String(pin.number),
        label: pin.label,
        function: pin.function || "",
        electrical_type: pin.electrical_type || "",
        x: point.x,
        y: point.y,
      };
    });

    const partPins = schematicParts.flatMap(getPartPins);
    return [...nanoLeftPins, ...nanoRightPins, ...sensorPins, ...partPins];
  }, [nanoPos, uploadedComponent, schematicParts]);

  const pinTargetById = useMemo(
    () => new Map(pinTargets.map((pin) => [String(pin.id), pin])),
    [pinTargets],
  );
  const schematicPartById = useMemo(
    () => new Map(schematicParts.map((part) => [String(part.id), part])),
    [schematicParts],
  );
  const verificationProjectionByPartId = useMemo(() => new Map(
    schematicParts.map((part) => [
      String(part.id),
      projectSchematicPartForVerification(part, generationState?.progress || {}),
    ]),
  ), [schematicParts, generationState?.progress]);
  const verificationMaskedPartIds = useMemo(() => new Set(
    [...verificationProjectionByPartId.entries()]
      .filter(([, projection]) => projection?.masked === true)
      .map(([partId]) => partId),
  ), [verificationProjectionByPartId]);
  const traceTouchesVerificationBlocker = (trace) => {
    if (!verificationProjectionActive || !Array.isArray(trace)) return false;
    return trace.some((point) => {
      const pin = point?.pinId ? pinTargetById.get(String(point.pinId)) : null;
      return pin && verificationMaskedPartIds.has(String(pin.component || ""));
    });
  };
  const getPinTargets = () => pinTargets;

  const resolveTracePoint = (point) => {
    if (!point.pinId) return point;

    const pin = pinTargetById.get(String(point.pinId));

    if (!pin) {
      return {
        ...point,
        x: Number.NaN,
        y: Number.NaN,
      };
    }

    return {
      ...point,
      x: pin.x,
      y: pin.y,
    };
  };

  const sameWorldPoint = (a, b) => {
    if (!a || !b) return false;

    return (
      Math.abs(a.x - b.x) < 0.001 &&
      Math.abs(a.y - b.y) < 0.001
    );
  };

  const getResolvedTracePoints = (trace) => {
    return trace
      .map(resolveTracePoint)
      .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y));
  };

  const makeRenderedOrthogonal = (points) => {
    if (points.length <= 1) return points;

    const output = [points[0]];

    for (let i = 1; i < points.length; i += 1) {
      const previous = output[output.length - 1];
      const current = points[i];

      if (sameWorldPoint(previous, current)) continue;

      const isDiagonal = previous.x !== current.x && previous.y !== current.y;

      if (isDiagonal) {
        // Insert a 90-degree elbow instead of drawing diagonally.
        const elbow = {
          x: current.x,
          y: previous.y,
        };

        if (!sameWorldPoint(previous, elbow) && !sameWorldPoint(elbow, current)) {
          output.push(elbow);
        }
      }

      output.push(current);
    }

    return output;
  };

  const cleanTracePoints = (points) => {
    const cleaned = [];

    points.forEach((point) => {
      const resolved = resolveTracePoint(point);
      if (!Number.isFinite(resolved.x) || !Number.isFinite(resolved.y)) return;

      const previous = cleaned.length
        ? resolveTracePoint(cleaned[cleaned.length - 1])
        : null;

      if (previous && sameWorldPoint(previous, resolved)) return;

      cleaned.push(point);
    });

    return cleaned;
  };

  const makeManualTrace = (points) => {
    const trace = [...points];
    trace.manual = true;
    return trace;
  };

  const makeGeneratedTraceForPart = (points, partId, routeLane = 0) => {
    const trace = [...points];

    trace.manual = false;
    trace.autoGenerated = true;
    trace.sourcePartId = partId;
    trace.routeLane = routeLane;

    return trace;
  };

  const isAutoRoutedTrace = (trace) => {
    return (
      !trace.manual &&
      trace.length === 2 &&
      trace.every((point) => point.pinId)
    );
  };

  const getRenderedTracePoints = (trace, traceIndex = 0) => {
    if (trace?.renderAsNetLabel) return [];
    if (trace?.directNetLabelStub) {
      const resolved = getResolvedTracePoints(trace);
      if (resolved.length < 2) return resolved;
      return routeDirectNetLabelStub(resolved[0], resolved[resolved.length - 1]);
    }
    if (trace?.routingHint === "series_inline") {
      const resolved = getResolvedTracePoints(trace);
      if (resolved.length < 2) return resolved;
      const pinIds = getTracePinIds(trace);
      const startInfo = getRouteInfoForPin(pinIds[0], resolved[0]);
      const endInfo = getRouteInfoForPin(pinIds[pinIds.length - 1], resolved[resolved.length - 1]);
      return routeSeriesInline(resolved[0], resolved[resolved.length - 1], {
        startSide: startInfo?.side || 1,
        endSide: endInfo?.side || -1,
        gridSize: GRID_SIZE,
      });
    }
    if (isAutoRoutedTrace(trace)) {
      const routeLane = Number.isFinite(trace.routeLane)
        ? trace.routeLane
        : traceIndex;

      return getOrthogonalTracePoints(trace, routeLane);
    }

    return makeRenderedOrthogonal(getResolvedTracePoints(trace));
  };

  const isBetweenInclusive = (value, a, b) =>
    value >= Math.min(a, b) - 0.001 && value <= Math.max(a, b) + 0.001;

  const distanceAlongSegment = (a, b) =>
    Math.abs(a.x - b.x) + Math.abs(a.y - b.y);

  const getTraceSegments = (points) => {
    const segments = [];

    for (let i = 0; i < points.length - 1; i += 1) {
      const a = points[i];
      const b = points[i + 1];

      if (!a || !b) continue;
      if (sameWorldPoint(a, b)) continue;

      segments.push({ a, b });
    }

    return segments;
  };

  const getFirstIntersectionOnSegment = (a, b, c, d) => {
    const abHorizontal = a.y === b.y;
    const abVertical = a.x === b.x;
    const cdHorizontal = c.y === d.y;
    const cdVertical = c.x === d.x;

    // Perpendicular crossing: horizontal into vertical.
    if (abHorizontal && cdVertical) {
      const hit = { x: c.x, y: a.y };

      if (
        isBetweenInclusive(hit.x, a.x, b.x) &&
        isBetweenInclusive(hit.y, c.y, d.y)
      ) {
        return hit;
      }
    }

    // Perpendicular crossing: vertical into horizontal.
    if (abVertical && cdHorizontal) {
      const hit = { x: a.x, y: c.y };

      if (
        isBetweenInclusive(hit.y, a.y, b.y) &&
        isBetweenInclusive(hit.x, c.x, d.x)
      ) {
        return hit;
      }
    }

    // Same-row horizontal overlap.
    // Return the FIRST point where the current segment touches the existing wire.
    if (abHorizontal && cdHorizontal && a.y === c.y) {
      const overlapStart = Math.max(Math.min(a.x, b.x), Math.min(c.x, d.x));
      const overlapEnd = Math.min(Math.max(a.x, b.x), Math.max(c.x, d.x));

      if (overlapStart <= overlapEnd) {
        return {
          x: a.x <= b.x ? overlapStart : overlapEnd,
          y: a.y,
        };
      }
    }

    // Same-column vertical overlap.
    if (abVertical && cdVertical && a.x === c.x) {
      const overlapStart = Math.max(Math.min(a.y, b.y), Math.min(c.y, d.y));
      const overlapEnd = Math.min(Math.max(a.y, b.y), Math.max(c.y, d.y));

      if (overlapStart <= overlapEnd) {
        return {
          x: a.x,
          y: a.y <= b.y ? overlapStart : overlapEnd,
        };
      }
    }

    return null;
  };

  const getVisibleTraceData = (trace, traceIndex) => {
    const renderedPoints = getRenderedTracePoints(trace, traceIndex);

    if (!trace.trimAtFirstMainConnection || renderedPoints.length < 2) {
      return {
        points: renderedPoints,
        junction: null,
      };
    }

    const trimOnlyToPinId = trace.trimOnlyToPinId || null;

    const mainSegments = traces.flatMap((otherTrace, otherIndex) => {
      if (otherIndex === traceIndex) return [];
      if (otherTrace.autoSupport) return [];

      if (
        trimOnlyToPinId &&
        !otherTrace.some((point) => point?.pinId === trimOnlyToPinId)
      ) {
        return [];
      }

      return getTraceSegments(getRenderedTracePoints(otherTrace, otherIndex));
    });

    let bestHit = null;
    let traveledBeforeSegment = 0;

    for (let i = 0; i < renderedPoints.length - 1; i += 1) {
      const a = renderedPoints[i];
      const b = renderedPoints[i + 1];

      for (const mainSegment of mainSegments) {
        const hit = getFirstIntersectionOnSegment(
          a,
          b,
          mainSegment.a,
          mainSegment.b
        );

        if (!hit) continue;

        const distanceFromTraceStart =
          traveledBeforeSegment + distanceAlongSegment(a, hit);

        // Ignore the starting point so the branch does not delete itself.
        if (distanceFromTraceStart < 0.001) continue;

        if (!bestHit || distanceFromTraceStart < bestHit.distance) {
          bestHit = {
            point: {
              x: snapToGrid(hit.x),
              y: snapToGrid(hit.y),
            },
            segmentIndex: i,
            distance: distanceFromTraceStart,
          };
        }
      }

      traveledBeforeSegment += distanceAlongSegment(a, b);
    }

    if (!bestHit) {
      return {
        points: renderedPoints,
        junction: null,
      };
    }

    const trimmedPoints = renderedPoints.slice(0, bestHit.segmentIndex + 1);
    const last = trimmedPoints[trimmedPoints.length - 1];

    if (!sameWorldPoint(last, bestHit.point)) {
      trimmedPoints.push(bestHit.point);
    }

    return {
      points: simplifyRoutePoints(trimmedPoints),
      junction: bestHit.point,
    };
  };

  const getTraceDotPoints = (trace, traceIndex) => {
    const traceView = getVisibleTraceData(trace, traceIndex);
    const renderedPoints = traceView.points;

    const baseDots = trace.manual
      ? renderedPoints
      : getResolvedTracePoints(trace);

    const dots = baseDots
      .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y))
      .map((p, index) => ({
        ...p,
        key: `dot-${traceIndex}-${index}`,
        isJunction: false,
      }));

    if (traceView.junction) {
      dots.push({
        ...traceView.junction,
        key: `junction-${traceIndex}`,
        isJunction: true,
      });
    }

    return dots;
  };

  const getPartKeepoutRects = (excludedPartIds = new Set()) => {
    const clearance = GRID_SIZE * 0.25;
    const makeRect = (id, left, top, right, bottom, extra = {}) => {
      if (![left, top, right, bottom].every(Number.isFinite)) return null;
      if (right <= left || bottom <= top) return null;
      return {
        id: String(id),
        x: left - clearance,
        y: top - clearance,
        width: right - left + clearance * 2,
        height: bottom - top + clearance * 2,
        ...extra,
      };
    };

    const rects = schematicParts.flatMap((part) => {
      if (!part || part.visualOnly || excludedPartIds.has(String(part.id))) return [];
      const x = Number(part.x) || 0;
      const y = getPartGridY(part);
      const pins = getPartPins(part);
      let rect = null;

      // Route against the actual rendered body, not the broad placement box.
      // The old pin-range box extended beyond every electrical terminal, so
      // endpoint components had to be removed from the obstacle set entirely.
      // That allowed a wire to leave one pin and later cut back through its own
      // component or the destination component. Exact body keepouts preserve
      // the pin-lead portals while keeping every component body hard-blocked.
      if (part.type === "resistor") {
        rect = makeRect(part.id, x - 24, y - 22, x + 24, y + 22, { kind: part.type });
      } else if (part.type === "capacitor") {
        rect = makeRect(part.id, x - 14, y - 22, x + 14, y + 22, { kind: part.type });
      } else if (["inductor", "led", "pushbutton", "switch", "diode"].includes(part.type)) {
        rect = makeRect(part.id, x - 34, y - 24, x + 34, y + 24, { kind: part.type });
      } else if (part.type === "potentiometer") {
        rect = makeRect(part.id, x - 28, y - 36, x + 28, y + 14, { kind: part.type });
      } else if (part.type === "connector" || part.type === "blank_connector") {
        const ys = pins.map((pin) => pin.y).filter(Number.isFinite);
        const top = ys.length ? Math.min(...ys) - GRID_SIZE : y - GRID_SIZE * 3;
        const bottom = ys.length ? Math.max(...ys) + GRID_SIZE : y + GRID_SIZE * 3;
        rect = makeRect(part.id, x, top, x + 44, bottom, { kind: part.type });
      } else if (part.type === "blank_ic" || part.type === "datasheet_ic") {
        const geometry = getIcGeometry(part);
        rect = makeRect(
          part.id,
          x + geometry.bodyX,
          y + geometry.bodyY,
          x + geometry.bodyX + geometry.bodyW,
          y + geometry.bodyY + geometry.bodyH,
          { kind: part.type },
        );
      } else if (part.type === "datasheet_placeholder") {
        rect = makeRect(part.id, x - 10, y - 26, x + 166, y + 48, { kind: part.type });
      } else {
        const bounds = getPartBounds(part);
        rect = bounds
          ? makeRect(part.id, bounds.left, bounds.top, bounds.right, bounds.bottom, { kind: part.type })
          : null;
      }

      return rect ? [rect] : [];
    });

    if (showLegacyCore && !excludedPartIds.has("nano")) {
      const layout = getNanoLayout();
      const scale = layout.scale;
      const nanoRect = makeRect(
        "nano",
        layout.left + 72 * scale,
        layout.top + 56 * scale,
        layout.left + (72 + 216) * scale,
        layout.top + (56 + 400) * scale,
        { kind: "arduino_nano" },
      );
      if (nanoRect) rects.push(nanoRect);
    }

    if (
      showLegacyCore &&
      uploadedComponent?.pins?.length > 0 &&
      !excludedPartIds.has(String(uploadedComponent.id))
    ) {
      const bounds = getSensorBounds();
      const sensorRect = makeRect(
        uploadedComponent.id,
        bounds.bodyLeft,
        bounds.top,
        bounds.bodyRight,
        bounds.bottom,
        { kind: "uploaded_component" },
      );
      if (sensorRect) rects.push(sensorRect);
    }

    return rects;
  };

  const getPinKeepoutRects = (excludedPinIds = new Set()) => {
    const half = Math.max(5, GRID_SIZE * 0.42);
    return pinTargets
      .filter((pin) => {
        const pinId = String(pin?.id || "");
        const componentId = String(pin?.component || pin?.partId || "");
        if (!pinId || excludedPinIds.has(pinId)) return false;
        const part = schematicPartById.get(componentId);
        return Boolean(part && !part.visualOnly);
      })
      .map((pin) => ({
        id: `pin-keepout:${pin.id}`,
        pinId: String(pin.id),
        kind: "pin_terminal",
        x: Number(pin.x) - half,
        y: Number(pin.y) - half,
        width: half * 2,
        height: half * 2,
      }))
      .filter((rect) => [rect.x, rect.y, rect.width, rect.height].every(Number.isFinite));
  };

  const segmentIntersectsRect = (a, b, rect) => {
    const isHorizontal = a.y === b.y;
    const isVertical = a.x === b.x;

    const rectLeft = rect.x;
    const rectRight = rect.x + rect.width;
    const rectTop = rect.y;
    const rectBottom = rect.y + rect.height;

    if (isHorizontal) {
      const segLeft = Math.min(a.x, b.x);
      const segRight = Math.max(a.x, b.x);

      return (
        a.y > rectTop + 0.001 &&
        a.y < rectBottom - 0.001 &&
        segRight > rectLeft &&
        segLeft < rectRight
      );
    }

    if (isVertical) {
      const segTop = Math.min(a.y, b.y);
      const segBottom = Math.max(a.y, b.y);

      return (
        a.x > rectLeft + 0.001 &&
        a.x < rectRight - 0.001 &&
        segBottom > rectTop &&
        segTop < rectBottom
      );
    }

    return false;
  };

  const routeSegmentAroundRect = (a, b, rect) => {
    if (!segmentIntersectsRect(a, b, rect)) {
      return [[a, b]];
    }

    const isHorizontal = a.y === b.y;
    const isVertical = a.x === b.x;

    const clearance = GRID_SIZE * 1.5;

    const rectLeft = snapToGrid(rect.x);
    const rectRight = snapToGrid(rect.x + rect.width);
    const rectTop = snapToGrid(rect.y);
    const rectBottom = snapToGrid(rect.y + rect.height);
    const rectCenterX = snapToGrid(rect.x + rect.width / 2);
    const rectCenterY = snapToGrid(rect.y + rect.height / 2);

    if (isHorizontal) {
      const forward = b.x >= a.x;

      const beforeX = forward
        ? snapToGrid(rectLeft - clearance)
        : snapToGrid(rectRight + clearance);

      const afterX = forward
        ? snapToGrid(rectRight + clearance)
        : snapToGrid(rectLeft - clearance);

      const detourY =
        a.y <= rectCenterY
          ? snapToGrid(rectTop - clearance)
          : snapToGrid(rectBottom + clearance);

      return [
        [
          a,
          { x: beforeX, y: a.y },
          { x: beforeX, y: detourY },
          { x: afterX, y: detourY },
          { x: afterX, y: b.y },
          b,
        ],
      ];
    }

    if (isVertical) {
      const forward = b.y >= a.y;

      const beforeY = forward
        ? snapToGrid(rectTop - clearance)
        : snapToGrid(rectBottom + clearance);

      const afterY = forward
        ? snapToGrid(rectBottom + clearance)
        : snapToGrid(rectTop - clearance);

      const detourX =
        a.x <= rectCenterX
          ? snapToGrid(rectLeft - clearance)
          : snapToGrid(rectRight + clearance);

      return [
        [
          a,
          { x: a.x, y: beforeY },
          { x: detourX, y: beforeY },
          { x: detourX, y: afterY },
          { x: b.x, y: afterY },
          b,
        ],
      ];
    }

    return [[a, b]];
  };

  const getChunkSegments = (chunk) => {
    const segments = [];

    for (let i = 0; i < chunk.length - 1; i += 1) {
      const a = chunk[i];
      const b = chunk[i + 1];

      if (!a || !b) continue;
      if (sameWorldPoint(a, b)) continue;

      segments.push({ a, b });
    }

    return segments;
  };

  const overlapAmount = (a1, a2, b1, b2) => {
    const start = Math.max(Math.min(a1, a2), Math.min(b1, b2));
    const end = Math.min(Math.max(a1, a2), Math.max(b1, b2));
    return Math.max(0, end - start);
  };

  const getSameAxisBlockedSpan = (a, b, occupiedSegments) => {
    const isHorizontal = a.y === b.y;
    const isVertical = a.x === b.x;

    const blocks = [];

    occupiedSegments.forEach(({ a: c, b: d }) => {
      const otherHorizontal = c.y === d.y;
      const otherVertical = c.x === d.x;

      if (isHorizontal && otherHorizontal && a.y === c.y) {
        const amount = overlapAmount(a.x, b.x, c.x, d.x);

        if (amount > 0.001) {
          blocks.push({
            start: Math.max(Math.min(a.x, b.x), Math.min(c.x, d.x)),
            end: Math.min(Math.max(a.x, b.x), Math.max(c.x, d.x)),
          });
        }
      }

      if (isVertical && otherVertical && a.x === c.x) {
        const amount = overlapAmount(a.y, b.y, c.y, d.y);

        if (amount > 0.001) {
          blocks.push({
            start: Math.max(Math.min(a.y, b.y), Math.min(c.y, d.y)),
            end: Math.min(Math.max(a.y, b.y), Math.max(c.y, d.y)),
          });
        }
      }
    });

    if (!blocks.length) return null;

    return {
      start: snapToGrid(Math.min(...blocks.map((block) => block.start))),
      end: snapToGrid(Math.max(...blocks.map((block) => block.end))),
    };
  };

  const chunkHasAxisOverlap = (chunk, occupiedSegments) => {
    return getChunkSegments(chunk).some(({ a, b }) =>
      Boolean(getSameAxisBlockedSpan(a, b, occupiedSegments))
    );
  };

  const chunkHitsKeepout = (chunk, keepouts) => {
    return getChunkSegments(chunk).some(({ a, b }) =>
      keepouts.some((rect) => segmentIntersectsRect(a, b, rect))
    );
  };

  const chunkDistance = (chunk) => {
    let total = 0;

    for (let i = 0; i < chunk.length - 1; i += 1) {
      total += distanceAlongSegment(chunk[i], chunk[i + 1]);
    }

    return total;
  };

  const routeSegmentAwayFromOccupied = (a, b, occupiedSegments, keepouts) => {
    const isHorizontal = a.y === b.y;
    const isVertical = a.x === b.x;

    if (!isHorizontal && !isVertical) return [[a, b]];

    const sharedEndpoint = (point, c, d) =>
      sameWorldPoint(point, c) || sameWorldPoint(point, d);

    const segmentConflict = (p1, p2, c, d) => {
      const hit = getFirstIntersectionOnSegment(p1, p2, c, d);
      if (!hit) return false;

      // A trace is allowed to meet another trace at its own endpoint. All
      // interior crossings and same-axis overlaps are treated as routing
      // conflicts unless the caller already removed that same-net segment.
      const atCandidateEndpoint = sameWorldPoint(hit, p1) || sameWorldPoint(hit, p2);
      const atOccupiedEndpoint = sameWorldPoint(hit, c) || sameWorldPoint(hit, d);
      return !(atCandidateEndpoint && atOccupiedEndpoint);
    };

    const conflicts = occupiedSegments.filter(({ a: c, b: d }) =>
      segmentConflict(a, b, c, d)
    );
    if (!conflicts.length) return [[a, b]];

    const axisValues = [];
    conflicts.forEach(({ a: c, b: d }) => {
      if (isHorizontal) {
        if (c.x === d.x) axisValues.push(c.x);
        else axisValues.push(Math.max(Math.min(a.x, b.x), Math.min(c.x, d.x)));
        if (c.y === d.y) axisValues.push(Math.min(Math.max(a.x, b.x), Math.max(c.x, d.x)));
      } else {
        if (c.y === d.y) axisValues.push(c.y);
        else axisValues.push(Math.max(Math.min(a.y, b.y), Math.min(c.y, d.y)));
        if (c.x === d.x) axisValues.push(Math.min(Math.max(a.y, b.y), Math.max(c.y, d.y)));
      }
    });

    const segmentStart = isHorizontal ? Math.min(a.x, b.x) : Math.min(a.y, b.y);
    const segmentEnd = isHorizontal ? Math.max(a.x, b.x) : Math.max(a.y, b.y);
    const conflictStart = snapToGrid(
      clamp(Math.min(...axisValues) - GRID_SIZE * 2, segmentStart, segmentEnd)
    );
    const conflictEnd = snapToGrid(
      clamp(Math.max(...axisValues) + GRID_SIZE * 2, segmentStart, segmentEnd)
    );

    const offsets = [];
    for (let step = 2; step <= 72; step += 1) offsets.push(step, -step);

    const candidates = offsets.map((offset) => {
      if (isHorizontal) {
        const forward = b.x >= a.x;
        const enterX = forward ? conflictStart : conflictEnd;
        const exitX = forward ? conflictEnd : conflictStart;
        const detourY = snapToGrid(a.y + offset * GRID_SIZE);
        return simplifyRoutePoints([
          a,
          { x: enterX, y: a.y },
          { x: enterX, y: detourY },
          { x: exitX, y: detourY },
          { x: exitX, y: b.y },
          b,
        ]);
      }

      const forward = b.y >= a.y;
      const enterY = forward ? conflictStart : conflictEnd;
      const exitY = forward ? conflictEnd : conflictStart;
      const detourX = snapToGrid(a.x + offset * GRID_SIZE);
      return simplifyRoutePoints([
        a,
        { x: a.x, y: enterY },
        { x: detourX, y: enterY },
        { x: detourX, y: exitY },
        { x: b.x, y: exitY },
        b,
      ]);
    });

    const conflictCount = (chunk) =>
      getChunkSegments(chunk).reduce(
        (count, { a: p1, b: p2 }) =>
          count +
          occupiedSegments.filter(({ a: c, b: d }) =>
            segmentConflict(p1, p2, c, d)
          ).length,
        0,
      );

    const scoreChunk = (chunk) => {
      const keepoutPenalty = chunkHitsKeepout(chunk, keepouts) ? 10_000_000 : 0;
      return keepoutPenalty + conflictCount(chunk) * 1_000_000 + chunkDistance(chunk);
    };

    const valid = candidates
      .filter((chunk) => chunk.length > 1)
      .filter((chunk) => !chunkHitsKeepout(chunk, keepouts))
      .filter((chunk) => conflictCount(chunk) === 0)
      .sort((aChunk, bChunk) => chunkDistance(aChunk) - chunkDistance(bChunk));

    if (valid.length) return [valid[0]];

    const fallback = candidates
      .filter((chunk) => chunk.length > 1)
      .sort((aChunk, bChunk) => scoreChunk(aChunk) - scoreChunk(bChunk));

    return fallback.length ? [fallback[0]] : [[a, b]];
  };

  const getTraceLineChunkPlan = (points, occupiedSegments = [], options = {}) => {
    const {
      avoidOccupied = false,
      ignoreKeepouts = false,
      excludePartIds = [],
    } = options;

    const keepouts = ignoreKeepouts
      ? []
      : getPartKeepoutRects(new Set(excludePartIds.map(String)));
    const chunks = [];
    const segmentChunksByIndex = [];
    const workingOccupied = [...occupiedSegments];

    for (let i = 0; i < points.length - 1; i += 1) {
      const a = points[i];
      const b = points[i + 1];

      if (!a || !b) continue;
      if (sameWorldPoint(a, b)) continue;

      // Keep every original segment as one bounded polyline. The previous
      // implementation split a routed polyline into separate chunks for every
      // keepout and then reprocessed every chunk for the next keepout. With a
      // dense generated schematic that grows combinatorially and can lock the
      // browser when the user opens Schematic.
      let routedPoints = [a, b];
      const maxKeepoutPasses = Math.min(64, Math.max(8, keepouts.length * 3));

      for (let pass = 0; pass < maxKeepoutPasses; pass += 1) {
        let changed = false;

        for (let segmentIndex = 0; segmentIndex < routedPoints.length - 1; segmentIndex += 1) {
          const segmentStart = routedPoints[segmentIndex];
          const segmentEnd = routedPoints[segmentIndex + 1];
          const blockingRect = keepouts.find((rect) =>
            segmentIntersectsRect(segmentStart, segmentEnd, rect)
          );

          if (!blockingRect) continue;

          const detour = routeSegmentAroundRect(
            segmentStart,
            segmentEnd,
            blockingRect
          )[0] || [segmentStart, segmentEnd];

          routedPoints = simplifyRoutePoints([
            ...routedPoints.slice(0, segmentIndex),
            ...detour,
            ...routedPoints.slice(segmentIndex + 2),
          ]);
          changed = true;
          break;
        }

        if (!changed || routedPoints.length > 160) break;
      }

      // Avoid only traces that existed BEFORE this trace. Stitch each routed
      // segment back into one polyline instead of multiplying render chunks.
      if (avoidOccupied && routedPoints.length > 1) {
        const occupiedRoutedPoints = [];

        for (let segmentIndex = 0; segmentIndex < routedPoints.length - 1; segmentIndex += 1) {
          const segmentStart = routedPoints[segmentIndex];
          const segmentEnd = routedPoints[segmentIndex + 1];
          const detour = routeSegmentAwayFromOccupied(
            segmentStart,
            segmentEnd,
            occupiedSegments,
            keepouts
          )[0] || [segmentStart, segmentEnd];

          if (!occupiedRoutedPoints.length) occupiedRoutedPoints.push(...detour);
          else occupiedRoutedPoints.push(...detour.slice(1));

          if (occupiedRoutedPoints.length > 192) break;
        }

        if (occupiedRoutedPoints.length > 1) {
          routedPoints = simplifyRoutePoints(occupiedRoutedPoints);
        }
      }

      const cleaned = routedPoints.length > 1
        ? [simplifyRoutePoints(routedPoints)].filter((chunk) => chunk.length > 1)
        : [];

      segmentChunksByIndex[i] = cleaned;
      chunks.push(...cleaned);

      cleaned.forEach((chunk) => {
        workingOccupied.push(...getChunkSegments(chunk));
      });
    }

    return {
      chunks,
      segmentChunksByIndex,
      occupiedAfter: workingOccupied,
    };
  };

  const getTraceLineChunks = (points, occupiedSegments = [], options = {}) =>
    getTraceLineChunkPlan(points, occupiedSegments, options).chunks;

  const segmentKey = ({ a, b }) => {
    const ax = snapToGrid(a.x);
    const ay = snapToGrid(a.y);
    const bx = snapToGrid(b.x);
    const by = snapToGrid(b.y);

    const p1 = `${ax},${ay}`;
    const p2 = `${bx},${by}`;

    return p1 < p2 ? `${p1}|${p2}` : `${p2}|${p1}`;
  };

  const removeSameNetSegmentsFromOccupied = (occupiedSegments, sameNetSegments) => {
    const sameNetKeys = new Set(sameNetSegments.map(segmentKey));

    return occupiedSegments.filter(
      (segment) => !sameNetKeys.has(segmentKey(segment))
    );
  };

  const getPinNetKeys = (pinId) => {
    const pin = getPinById(pinId);
    if (!pin) return [];

    const text = normalizePin(
      [pin.label, pin.function, pin.number]
        .filter(Boolean)
        .join(" ")
    );

    const keys = [];

    if (
      text.includes("GND") ||
      text.includes("GROUND") ||
      text.includes("AGND") ||
      text.includes("DGND")
    ) {
      keys.push("NET:GND");
    }

    if (
      text.includes("3V3") ||
      text.includes("3V") ||
      text.includes("33V")
    ) {
      keys.push("NET:3V3");
    }

    if (text.includes("5V") || text.includes("+5V")) {
      keys.push("NET:5V");
    }

    return keys;
  };

    const getTraceNetKeys = (trace) => {
      const keys = new Set();

      (trace.netKeys || []).forEach((key) => {
        if (key) keys.add(key);
      });

      if (trace.netId) keys.add(`NET:${trace.netId}`);

      getTracePinIds(trace).forEach((pinId) => {
        getPinNetKeys(pinId).forEach((key) => keys.add(key));
      });

      if (trace.trimOnlyToPinId) {
        getPinNetKeys(trace.trimOnlyToPinId).forEach((key) => keys.add(key));
      }

      return [...keys];
    };

  const getTracePinIds = (trace) =>
    trace
      .map((point) => point?.pinId)
      .filter(Boolean);

  const getUniquePoints = (points) => {
    const seen = new Set();

    return points.filter((point) => {
      if (!point || !Number.isFinite(point.x) || !Number.isFinite(point.y)) {
        return false;
      }

      const key = `${snapToGrid(point.x)},${snapToGrid(point.y)}`;

      if (seen.has(key)) return false;

      seen.add(key);
      return true;
    });
  };

  const getFirstTouchAgainstSegments = (points, existingSegments) => {
    let bestHit = null;
    let traveledBeforeSegment = 0;

    for (let i = 0; i < points.length - 1; i += 1) {
      const a = points[i];
      const b = points[i + 1];

      if (!a || !b) continue;
      if (sameWorldPoint(a, b)) continue;

      for (const existingSegment of existingSegments) {
        const hit = getFirstIntersectionOnSegment(
          a,
          b,
          existingSegment.a,
          existingSegment.b
        );

        if (!hit) continue;

        const distanceFromTraceStart =
          traveledBeforeSegment + distanceAlongSegment(a, hit);

        if (distanceFromTraceStart < 0.001) continue;

        if (!bestHit || distanceFromTraceStart < bestHit.distance) {
          bestHit = {
            point: {
              x: snapToGrid(hit.x),
              y: snapToGrid(hit.y),
            },
            segmentIndex: i,
            distance: distanceFromTraceStart,
          };
        }
      }

      traveledBeforeSegment += distanceAlongSegment(a, b);
    }

    return bestHit;
  };

  const trimPointsAtTouch = (points, touch) => {
    if (!touch) return points;

    const trimmed = points.slice(0, touch.segmentIndex + 1);
    const last = trimmed[trimmed.length - 1];

    if (!sameWorldPoint(last, touch.point)) {
      trimmed.push(touch.point);
    }

    return simplifyRoutePoints(trimmed);
  };

  const pointLiesOnSegment = (point, a, b) => {
    if (!point || !a || !b) return false;

    const px = snapToGrid(point.x);
    const py = snapToGrid(point.y);
    const ax = snapToGrid(a.x);
    const ay = snapToGrid(a.y);
    const bx = snapToGrid(b.x);
    const by = snapToGrid(b.y);

    if (ay === by && py === ay) {
      return px >= Math.min(ax, bx) - 0.001 && px <= Math.max(ax, bx) + 0.001;
    }

    if (ax === bx && px === ax) {
      return py >= Math.min(ay, by) - 0.001 && py <= Math.max(ay, by) + 0.001;
    }

    return false;
  };

  const pointLiesOnChunks = (point, chunks = []) =>
    chunks.some((chunk) =>
      getChunkSegments(chunk).some(({ a, b }) => pointLiesOnSegment(point, a, b))
    );

  const getEndpointPoints = (points = []) => {
    const valid = points.filter(
      (point) => point && Number.isFinite(point.x) && Number.isFinite(point.y)
    );

    if (!valid.length) return [];

    return getUniquePoints([
      valid[0],
      valid[valid.length - 1],
    ]);
  };

  const getTraceHandlePointsFromPlan = (trace, traceIndex, tracePlan) => {
    const renderedPoints =
      tracePlan?.renderedPoints || getRenderedTracePoints(trace, traceIndex);

    /*
      Auto support traces are generated helper wiring.
      Do not show edit/junction-looking dots at their elbow corners.
    */
    if (trace.autoSupport) {
      return getEndpointPoints(renderedPoints);
    }

    // Keep normal manual traces editable at their bends.
    if (trace.manual) {
      return renderedPoints.filter(
        (point) => point && Number.isFinite(point.x) && Number.isFinite(point.y)
      );
    }

    return getEndpointPoints(renderedPoints);
  };

  const getTraceDotPointsFromView = (trace, traceIndex, tracePlan) => {
    const renderedPoints =
      tracePlan?.renderedPoints || getRenderedTracePoints(trace, traceIndex);

    const lineChunks =
      tracePlan?.lineChunks?.length
        ? tracePlan.lineChunks
        : [renderedPoints];

    const traceView = tracePlan?.traceView || null;

    const baseDots =
      trace.manual && !trace.autoSupport
        ? getUniquePoints(
            lineChunks
              .flat()
              .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y))
          )
        : getEndpointPoints(renderedPoints);

    const rawJunctions = traceView?.junctions?.length
      ? traceView.junctions
      : traceView?.junction
        ? [traceView.junction]
        : [];

    const junctions = rawJunctions.filter((point) =>
      pointLiesOnChunks(point, lineChunks)
    );

    const byKey = new Map();

    const addDot = (point, isJunction, keyPrefix) => {
      if (!point || !Number.isFinite(point.x) || !Number.isFinite(point.y)) return;

      const x = snapToGrid(point.x);
      const y = snapToGrid(point.y);
      const key = `${x},${y}`;
      const existing = byKey.get(key);

      byKey.set(key, {
        ...point,
        x,
        y,
        key: `${keyPrefix}-${traceIndex}-${key}`,
        isJunction: Boolean(isJunction || existing?.isJunction),
      });
    };

    baseDots.forEach((point, index) => {
      addDot(point, false, `dot-${index}`);
    });

    junctions.forEach((point, index) => {
      addDot(point, true, `junction-${index}`);
    });

    return [...byKey.values()];
  };

  const svgPointsFrom = (points) => {
    return points
      .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y))
      .map((p) => `${p.x + 5000},${p.y + 5000}`)
      .join(" ");
  };

  const isWholeTraceSelected = (traceKind, traceIndex) => {
    return (
      selectedTrace?.type === "trace" &&
      selectedTrace?.traceKind === traceKind &&
      selectedTrace?.traceIndex === traceIndex
    );
  };

  const isTraceSegmentSelected = (traceKind, traceIndex, segmentIndex) => {
    return (
      selectedTrace?.type === "segment" &&
      selectedTrace?.traceKind === traceKind &&
      selectedTrace?.traceIndex === traceIndex &&
      selectedTrace?.segmentIndex === segmentIndex
    );
  };

  const selectWholeTrace = (e, traceKind, traceIndex) => {
    e.stopPropagation();

    setSelectedTrace({
      type: "trace",
      traceKind,
      traceIndex,
    });

    setTraceMenu(null);
  };

  const selectTraceSegment = (e, traceKind, traceIndex, segmentIndex) => {
    e.preventDefault();
    e.stopPropagation();

    setSelectedTrace({
      type: "segment",
      traceKind,
      traceIndex,
      segmentIndex,
    });

    setTraceMenu(null);
  };

  const clearTraceClickTimer = () => {
    if (traceClickTimerRef.current) {
      clearTimeout(traceClickTimerRef.current);
      traceClickTimerRef.current = null;
    }
  };

  const scheduleWholeTraceSelect = (e, traceKind, traceIndex) => {
    e.stopPropagation();

    if (mode === "trace") return;

    clearTraceClickTimer();
    if (netEditorActive) {
      setSelectedTrace({ type: "trace", traceKind, traceIndex });
      setTraceMenu(null);
      return;
    }

    traceClickTimerRef.current = setTimeout(() => {
      setSelectedTrace({
        type: "trace",
        traceKind,
        traceIndex,
      });

      setTraceMenu(null);
      traceClickTimerRef.current = null;
    }, 260);
  };

  const handleSegmentDoubleClick = (e, traceKind, traceIndex, segmentIndex) => {
    e.preventDefault();
    e.stopPropagation();

    if (mode === "trace") return;

    clearTraceClickTimer();

    setSelectedTrace({
      type: "segment",
      traceKind,
      traceIndex,
      segmentIndex,
    });

    setTraceMenu(null);
  };

  const handleTraceEndpointPointerDown = (e, point, traceKind, traceIndex) => {
    e.stopPropagation();

    if (mode === "trace") {
      addTracePointFromPoint({
        x: point.x,
        y: point.y,
      });
      return;
    }

    if (traceKind === "main") {
      startTraceDrag(e, "saved", traceIndex, "main");
    } else {
      selectWholeTrace(e, "strap", traceIndex);
    }
  };

  const openTraceMenu = (e, traceKind = "main", traceIndex = null, segmentIndex = null) => {
    e.preventDefault();
    e.stopPropagation();

    const type = segmentIndex === null ? "trace" : "segment";

    setSelectedTrace({
      type,
      traceKind,
      traceIndex,
      segmentIndex,
    });

    setTraceMenu({
      type,
      traceKind,
      traceIndex,
      segmentIndex,
      x: e.clientX,
      y: e.clientY,
    });
  };

  const deleteWholeTrace = (traceKind, traceIndex) => {
    if (traceKind === "strap") {
      setStrapTraces((current) => current.filter((_, index) => index !== traceIndex));
    } else {
      setTraces((current) => current.filter((_, index) => index !== traceIndex));
    }

    setSelectedTrace(null);
    setTraceMenu(null);
  };

  const deleteTraceSegment = (traceKind, traceIndex, segmentIndex) => {
    const setter = traceKind === "strap" ? setStrapTraces : setTraces;

    setter((current) => {
      const targetTrace = current[traceIndex];
      if (!targetTrace) return current;

      const routeIndex =
        traceKind === "strap" ? traces.length + traceIndex : traceIndex;

      const rendered = getRenderedTracePoints(targetTrace, routeIndex);
      if (rendered.length < 2) return current;

      const before = rendered.slice(0, segmentIndex + 1);
      const after = rendered.slice(segmentIndex + 1);

      const replacement = [];

      if (before.length > 1) {
        replacement.push(makeManualTrace(before));
      }

      if (after.length > 1) {
        replacement.push(makeManualTrace(after));
      }

      return current.flatMap((trace, index) =>
        index === traceIndex ? replacement : [trace]
      );
    });

    setSelectedTrace(null);
    setTraceMenu(null);
  };

  const handleContextDelete = () => {
    if (traceMenu?.type === "part") {
      deleteSchematicPart(traceMenu.partId);
      return;
    }

    if (traceMenu?.type === "segment") {
      deleteTraceSegment(
        traceMenu.traceKind,
        traceMenu.traceIndex,
        traceMenu.segmentIndex
      );
      return;
    }

    if (traceMenu?.type === "trace") {
      deleteWholeTrace(traceMenu.traceKind, traceMenu.traceIndex);
      return;
    }

    setTraces([]);
    setStrapTraces([]);
    setActiveTrace([]);
    setSelectedTrace(null);
    setTraceMenu(null);
  };

  const getContextDeleteLabel = () => {
    if (traceMenu?.type === "part") return "Delete Component";
    if (traceMenu?.type === "segment") return "Delete Segment";
    if (traceMenu?.type === "trace") return "Delete Trace";
    return "Delete";
  };

  const getContextPart = () => {
    if (traceMenu?.type !== "part") return null;
    return schematicParts.find((part) => part.id === traceMenu.partId) || null;
  };

  const allNetRecords = useMemo(
    () => collectNetRecords(traces, strapTraces),
    [traces, strapTraces],
  );

  const selectedTraceTarget = selectedTrace && ["trace", "segment"].includes(selectedTrace.type)
    ? { traceKind: selectedTrace.traceKind, traceIndex: selectedTrace.traceIndex }
    : null;

  const selectedNetTrace = selectedTraceTarget
    ? (selectedTraceTarget.traceKind === "strap" ? strapTraces[selectedTraceTarget.traceIndex] : traces[selectedTraceTarget.traceIndex])
    : null;

  const assignSelectedTraceToNet = (net) => {
    if (!selectedTraceTarget) return;
    const setter = selectedTraceTarget.traceKind === "strap" ? setStrapTraces : setTraces;
    setter((current) => assignTraceToNet(current, selectedTraceTarget.traceIndex, net));
    setHighlightedNetId(String(net?.netId || ""));
  };

  const renameSelectedNet = (label) => {
    const netId = String(selectedNetTrace?.netId || "").trim();
    const nextLabel = String(label || "").trim();
    if (!netId || !nextLabel) return;
    const renamed = renameNet(traces, strapTraces, netId, nextLabel);
    setTraces(renamed.traces);
    setStrapTraces(renamed.strapTraces);
  };

  const createAndAssignSelectedTrace = (label, netClass = "SIGNAL") => {
    const nextLabel = String(label || "").trim();
    if (!nextLabel || !selectedTraceTarget) return;
    const netId = nextNetId(nextLabel, allNetRecords.map((record) => record.netId), netClass);
    assignSelectedTraceToNet({ netId, label: nextLabel, netClass });
  };

  const renameSchematicPart = (partId) => {
    const part = schematicParts.find((item) => item.id === partId);
    if (!part) return;

    const nextName = prompt("Name this connector", part.label || part.name || "J?");
    if (!nextName) return;

    setSchematicParts((current) =>
      current.map((item) =>
        item.id === partId
          ? {
              ...item,
              label: nextName.trim(),
              name: nextName.trim(),
            }
          : item
      )
    );

    setTraceMenu(null);
  };

  const getManualPreviewPoints = () => {
    if (!cursorPoint || activeTrace.length === 0) return [];

    const last = resolveTracePoint(activeTrace[activeTrace.length - 1]);
    const next = cursorPoint;

    if (!Number.isFinite(last.x) || !Number.isFinite(last.y)) return [];
    if (sameWorldPoint(last, next)) return [];

    if (last.x === next.x || last.y === next.y) {
      return [last, next];
    }

    return [
      last,
      { x: next.x, y: last.y },
      next,
    ];
  };

  const getDatasheetPartFromPinId = (pinId) => {
    if (!pinId) return null;

    return (
      schematicParts.find(
        (part) =>
          part.type === "datasheet_ic" &&
          pinId.startsWith(`${part.id}-pin-`)
      ) || null
    );
  };

  const getSchematicPartFromPinId = (pinId) => {
    if (!pinId) return null;
    const componentId = pinTargetById.get(String(pinId))?.component;
    return componentId ? schematicPartById.get(String(componentId)) || null : null;
  };

  const isUploadedSensorPin = (pinId) => {
    if (!pinId) return false;

    if (pinId.startsWith(uploadedComponent.id)) return true;

    return Boolean(getDatasheetPartFromPinId(pinId));
  };

  const getPinExitDirection = (pinId) => {
    if (!pinId) return 1;

    if (pinId.startsWith("nano-left")) return -1;
    if (pinId.startsWith("nano-right")) return 1;

    // Uploaded components currently have pins on the left side
    if (pinId.startsWith(uploadedComponent.id)) return -1;

    const schematicPart = getSchematicPartFromPinId(pinId);
    if (schematicPart) {
      const pin = pinTargetById.get(String(pinId));

      if (!pin) return -1;

      return pin.x < schematicPart.x ? -1 : 1;
    }

    return 1;
  };

  const isNanoLeftPin = (pinId) => pinId?.startsWith("nano-left");

  const getNanoBounds = () => {
    const layout = getNanoLayout();

    return {
      left: layout.left,
      right: layout.left + NANO_VIEW_W * layout.scale,
      top: layout.top,
      bottom: layout.top + NANO_VIEW_H * layout.scale,
    };
  };

  const getPinRowIndex = (pinId) => {
    if (!pinId) return 0;

    if (pinId.startsWith("nano-left-")) {
      const num = pinId.replace("nano-left-", "");
      return leftPins.findIndex(([n]) => String(n) === String(num));
    }

    if (pinId.startsWith("nano-right-")) {
      const num = pinId.replace("nano-right-", "");
      return rightPins.findIndex(([n]) => String(n) === String(num));
    }

    if (pinId.startsWith(uploadedComponent.id)) {
      const num = pinId.replace(`${uploadedComponent.id}-pin-`, "");
      return uploadedComponent.pins.findIndex(
        (pin) => String(pin.number) === String(num)
      );
    }

    return 0;
  };

  const getPinNumberFromId = (pinId) => {
    if (!pinId) return null;

    if (pinId.startsWith("nano-left-")) {
      return pinId.replace("nano-left-", "");
    }

    if (pinId.startsWith("nano-right-")) {
      return pinId.replace("nano-right-", "");
    }

    if (pinId.startsWith(uploadedComponent.id)) {
      return pinId.replace(`${uploadedComponent.id}-pin-`, "");
    }

    return null;
  };

  const getNanoLeftLane = (pinId, fallbackIndex = 0) => {
    const pinNumber = getPinNumberFromId(pinId);
    const rowIndex = leftPins.findIndex(([number]) => String(number) === String(pinNumber));

    if (rowIndex < 0) return fallbackIndex;

    // For dense lower pins like D10/D11/D12, spread them wider.
    // D10 row 12, D11 row 13, D12 row 14 -> lanes 0, 1, 2.
    return Math.max(0, rowIndex - 12);
  };

  const simplifyRoutePoints = (points) => {
    const cleaned = [];

    points.forEach((point, index) => {
      const isEndpoint = index === 0 || index === points.length - 1;

      const p = isEndpoint
        ? { ...point }
        : {
            ...point,
            x: snapToGrid(point.x),
            y: snapToGrid(point.y),
          };

      const previous = cleaned[cleaned.length - 1];
      if (previous && sameWorldPoint(previous, p)) return;

      cleaned.push(p);
    });

    let changed = true;

    while (changed) {
      changed = false;

      for (let i = 1; i < cleaned.length - 1; i += 1) {
        const a = cleaned[i - 1];
        const b = cleaned[i];
        const c = cleaned[i + 1];

        const sameVertical = a.x === b.x && b.x === c.x;
        const sameHorizontal = a.y === b.y && b.y === c.y;

        if (sameVertical || sameHorizontal) {
          cleaned.splice(i, 1);
          changed = true;
          break;
        }
      }
    }

    return cleaned;
  };

  const getRouteInfoForPin = (pinId, resolvedPoint) => {
    const nanoBounds = getNanoBounds();

    if (pinId?.startsWith("nano-left")) {
      return {
        role: "nano",
        bounds: nanoBounds,
        side: -1,
        pin: resolvedPoint,
      };
    }

    if (pinId?.startsWith("nano-right")) {
      return {
        role: "nano",
        bounds: nanoBounds,
        side: 1,
        pin: resolvedPoint,
      };
    }

    if (pinId?.startsWith(uploadedComponent.id)) {
      return {
        role: "uploaded_sensor",
        bounds: getSensorBounds(),
        side: -1,
        pin: resolvedPoint,
      };
    }

    const schematicPart = getSchematicPartFromPinId(pinId);

    if (schematicPart) {
      const bounds = getPartBounds(schematicPart);
      const bodyCenterX = (bounds.left + bounds.right) / 2;
      const declaredSide = Math.sign(Number(pinTargetById.get(String(pinId))?.side) || 0);

      return {
        role: "schematic_part",
        part: schematicPart,
        bounds,
        side: declaredSide || (resolvedPoint.x < bodyCenterX ? -1 : 1),
        pin: resolvedPoint,
      };
    }

    return {
      role: "unknown",
      bounds: null,
      side: getPinExitDirection(pinId),
      pin: resolvedPoint,
    };
  };

  const isComponentRouteInfo = (info) => {
    return info?.role === "uploaded_sensor" || info?.role === "schematic_part";
  };

  const routeIsFacingEachOther = (nanoPoint, componentPoint, componentSide) => {
    if (componentSide < 0) {
      return nanoPoint.x < componentPoint.x;
    }

    return nanoPoint.x > componentPoint.x;
  };

  const getOrthogonalTracePoints = (points, traceIndex = 0) => {
    const resolved = points
      .map(resolveTracePoint)
      .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y));

    if (resolved.length <= 1) return resolved;
    if (resolved.length > 2) return makeRenderedOrthogonal(resolved);

    const start = snapPointToGrid(resolved[0]);
    const end = snapPointToGrid(resolved[1]);

    const startPinId = points[0]?.pinId || "";
    const endPinId = points[1]?.pinId || "";

    const startInfo = getRouteInfoForPin(startPinId, start);
    const endInfo = getRouteInfoForPin(endPinId, end);

    const lane = Math.max(0, Math.abs(traceIndex));
    const requestedRouteSide = Number(points?.routeSide || 0);

    /*
      Every generated trace gets its own horizontal and vertical lane.
      Do not make these smaller.
    */
    const STEM = GRID_SIZE * 2;
    const CLEARANCE = GRID_SIZE * 4;
    const X_LANE_SPACING = GRID_SIZE * 2;
    const Y_LANE_SPACING = GRID_SIZE * 2;

    const makeExit = (point, side) => {
      const snapped = snapPointToGrid(point);

      return {
        x: snapToGrid(snapped.x + side * STEM),
        y: snapped.y,
      };
    };

    const startExit = makeExit(start, startInfo.side);
    const endExit = makeExit(end, endInfo.side);

    const startBounds = startInfo.bounds;
    const endBounds = endInfo.bounds;

    const hasBounds = startBounds && endBounds;

    const startIsNano = startInfo.role === "nano";
    const endIsNano = endInfo.role === "nano";
    const startIsComponent = isComponentRouteInfo(startInfo);
    const endIsComponent = isComponentRouteInfo(endInfo);

    /*
      Best case:
      Nano and IC are separated horizontally and pins face each other.
      Route through the open gap with a unique vertical trunk per wire.
    */
    if (
      hasBounds &&
      ((startIsNano && endIsComponent) || (endIsNano && startIsComponent))
    ) {
      const startLeftOfEnd = startBounds.right < endBounds.left;
      const endLeftOfStart = endBounds.right < startBounds.left;

      let gapLeft = null;
      let gapRight = null;
      let startFacesGap = false;
      let endFacesGap = false;

      if (startLeftOfEnd) {
        gapLeft = startBounds.right + CLEARANCE;
        gapRight = endBounds.left - CLEARANCE;
        startFacesGap = startInfo.side > 0;
        endFacesGap = endInfo.side < 0;
      } else if (endLeftOfStart) {
        gapLeft = endBounds.right + CLEARANCE;
        gapRight = startBounds.left - CLEARANCE;
        startFacesGap = startInfo.side < 0;
        endFacesGap = endInfo.side > 0;
      }

      const hasUsableGap = gapLeft !== null && gapRight !== null && gapRight > gapLeft;

      const channelCount = hasUsableGap
        ? Math.max(
            0,
            Math.floor((gapRight - gapLeft - GRID_SIZE * 2) / X_LANE_SPACING) + 1
          )
        : 0;

      if (hasUsableGap && startFacesGap && endFacesGap && lane < channelCount) {
        const channelX = snapToGrid(
          gapLeft + GRID_SIZE + lane * X_LANE_SPACING
        );

        return simplifyRoutePoints([
          start,
          startExit,
          {
            x: channelX,
            y: snapToGrid(startExit.y),
          },
          {
            x: channelX,
            y: snapToGrid(endExit.y),
          },
          endExit,
          end,
        ]);
      }
    }

    /*
      Fallback:
      Pins do not face each other, or there is no safe gap.
      Route around both bodies with unique horizontal AND vertical lanes.
    */
    const getOutsideLaneX = (info, exitPoint) => {
      if (!info.bounds) {
        return snapToGrid(exitPoint.x + info.side * lane * X_LANE_SPACING);
      }

      if (info.side < 0) {
        return snapToGrid(
          info.bounds.left - CLEARANCE - lane * X_LANE_SPACING
        );
      }

      return snapToGrid(
        info.bounds.right + CLEARANCE + lane * X_LANE_SPACING
      );
    };

    const startLaneX = getOutsideLaneX(startInfo, startExit);
    const endLaneX = getOutsideLaneX(endInfo, endExit);

    const combinedTop = hasBounds
      ? Math.min(startBounds.top, endBounds.top)
      : Math.min(start.y, end.y);

    const combinedBottom = hasBounds
      ? Math.max(startBounds.bottom, endBounds.bottom)
      : Math.max(start.y, end.y);

    const routeAbove = requestedRouteSide
      ? requestedRouteSide < 0
      : start.y <= end.y;

    const corridorY = routeAbove
      ? snapToGrid(combinedTop - CLEARANCE - lane * Y_LANE_SPACING)
      : snapToGrid(combinedBottom + CLEARANCE + lane * Y_LANE_SPACING);

    return simplifyRoutePoints([
      start,
      startExit,
      {
        x: startLaneX,
        y: snapToGrid(startExit.y),
      },
      {
        x: startLaneX,
        y: corridorY,
      },
      {
        x: endLaneX,
        y: corridorY,
      },
      {
        x: endLaneX,
        y: snapToGrid(endExit.y),
      },
      endExit,
      end,
    ]);
  };

const normalizePin = (value) =>
  String(value || "")
    .toUpperCase()
    .replace(/²/g, "2")
    .replace(/[^\w+]/g, "");

const findSensorPinId = (wire) => {
  if (wire.sensor_pin_id) return wire.sensor_pin_id;

  const pinNumber = String(wire.sensor_pin_number || "").trim();

  if (pinNumber) {
    const byNumber = getPinTargets().find(
      (pin) =>
        pin.component === uploadedComponent.id &&
        String(pin.number) === pinNumber
    );

    if (byNumber) return byNumber.id;
  }

  const wanted = normalizePin(
    wire.sensor_pin ||
    wire.sensor_pin_name ||
    wire.from ||
    ""
  );

  if (!wanted) return null;

  return (
    getPinTargets().find((pin) => {
      if (pin.component !== uploadedComponent.id) return false;

      const label = normalizePin(pin.label);
      const fn = normalizePin(pin.function || "");

      if (label === wanted) return true;
      if (fn === wanted) return true;

      if (wanted === "SDA") return label === "SDA" || label === "SDASDI";
      if (wanted === "SDI") return label === "SDI" || label === "SDASDI";
      if (wanted === "SCL") return label === "SCL" || label === "SCLSCLK";
      if (wanted === "SCLK") return label === "SCLK" || label === "SCLSCLK";

      if (wanted === "VDD" || wanted === "VCC" || wanted === "VIN") {
        return label === "VDD" || label === "VCC" || label === "VIN";
      }

      if (wanted === "GND" || wanted === "GROUND") {
        return label === "GND" || label === "GROUND";
      }

      if (wanted === "INT" || wanted === "IRQ") {
        return label === "INT" || label === "IRQ";
      }

      return false;
    })?.id || null
  );
};

const findPartSensorPinId = (part, wire) => {
  if (!part) return null;

  const allPins = getPinTargets().filter((pin) => pin.component === part.id);

  if (wire.sensor_pin_id) {
    const direct = allPins.find((pin) => pin.id === wire.sensor_pin_id);
    if (direct) return direct.id;
  }

  const pinNumber = String(wire.sensor_pin_number || "").trim();

  if (pinNumber) {
    const byNumber = allPins.find(
      (pin) => String(pin.number) === pinNumber
    );

    if (byNumber) return byNumber.id;
  }

  const wanted = normalizePin(
    wire.sensor_pin ||
      wire.sensor_pin_name ||
      wire.from ||
      ""
  );

  if (!wanted) return null;

  return (
    allPins.find((pin) => {
      const label = normalizePin(pin.label);
      const fn = normalizePin(pin.function || "");

      if (label === wanted) return true;
      if (fn === wanted) return true;

      if (wanted === "SDA") return label === "SDA" || label === "SDASDI" || label === "SDI";
      if (wanted === "SDI") return label === "SDI" || label === "SDASDI" || label === "SDA";
      if (wanted === "SCL") return label === "SCL" || label === "SCLSCLK" || label === "SCLK";
      if (wanted === "SCLK") return label === "SCLK" || label === "SCLSCLK" || label === "SCL";

      if (wanted === "VDD" || wanted === "VCC" || wanted === "VIN") {
        return label === "VDD" || label === "VCC" || label === "VIN";
      }

      if (wanted === "GND" || wanted === "GROUND") {
        return label === "GND" || label === "GROUND" || label === "DGND" || label === "AGND";
      }

      if (wanted === "INT" || wanted === "IRQ") {
        return label === "INT" || label === "IRQ";
      }

      return false;
    })?.id || null
  );
};

const findTargetPinId = (wire) => {
  // Local sensor-to-sensor/IC-to-IC strap, like SHUTDOWN -> +VS.
  if (wire.target_sensor_pin_id) return wire.target_sensor_pin_id;

  // Existing exact pin id, like nano-right-17 or sensor-1-pin-8.
  if (wire.target_pin_id) return wire.target_pin_id;

  const target = normalizePin(wire.target_pin || wire.to || "");

  if (target.includes("A0")) return "nano-right-19";
  if (target.includes("A1")) return "nano-right-20";
  if (target.includes("A2")) return "nano-right-21";
  if (target.includes("A3")) return "nano-right-22";
  if (target.includes("A4")) return "nano-right-23";
  if (target.includes("A5")) return "nano-right-24";
  if (target.includes("GND")) return "nano-right-29";
  if (target.includes("3V3") || target.includes("3V")) return "nano-right-17";
  if (target.includes("5V")) return "nano-right-27";
  if (target.includes("D2")) return "nano-left-5";
  if (target.includes("D10")) return "nano-left-13";
  if (target.includes("D11")) return "nano-left-14";
  if (target.includes("D12")) return "nano-left-15";
  if (target.includes("D13")) return "nano-right-16";

  return null;
};

const getPinById = (pinId) => {
  if (!pinId) return null;
  return pinTargetById.get(String(pinId)) || null;
};

const makeSupportTrace = (points, sourcePartId = null) => {
  const trace = points.map((point) =>
    typeof point === "string" ? { pinId: point } : point
  );

  trace.manual = true;
  trace.autoSupport = true;
  trace.sourcePartId = sourcePartId;

  return trace;
};

const wirePurposeIncludes = (wire, words) => {
  const text = normalizePin(
    [
      wire.purpose,
      wire.sensor_pin,
      wire.target_pin,
      wire.reason_from_datasheet,
    ]
      .filter(Boolean)
      .join(" ")
  );

  return words.some((word) => text.includes(normalizePin(word)));
};

const makeDoglegTrace = (fromPin, toPin, viaX) => {
  const trace = makeSupportTrace(
    typeof fromPin === "string" ? fromPin : fromPin.id,
    {
      x: snapToGrid(viaX),
      y: snapToGrid(fromPin.y),
    },
    {
      x: snapToGrid(viaX),
      y: snapToGrid(toPin.y),
    },
    typeof toPin === "string" ? toPin : toPin.id
  );

  trace.manual = true;
  trace.autoSupport = true;
  return trace;
};

const buildSupportNetwork = (connections, options = {}) => {
  const sourcePart = options.part || null;
  const sourcePartId = sourcePart?.id || null;

  const extraParts = [];
  const extraTraces = [];

  const componentId = sourcePart ? sourcePart.id : uploadedComponent.id;

  const livePins = getPinTargets();

  const sensorPins = sourcePart
    ? getPartPins(sourcePart)
    : livePins.filter((pin) => pin.component === componentId);

  const getLocalPinById = (pinId) => {
    if (!pinId) return null;

    if (sourcePart) {
      return sensorPins.find((pin) => pin.id === pinId) || null;
    }

    return getPinById(pinId);
  };

  if (!sensorPins.length) {
    return { extraParts, extraTraces };
  }

  const sensorYs = sensorPins.map((pin) => pin.y);

  const sensorBodyBounds = sourcePart
    ? getPartBounds(sourcePart)
    : getSensorBounds();

    const sensorLeft = sensorBodyBounds.left;
    const sensorRight = sensorBodyBounds.right;
    const sensorTop = Math.min(...sensorYs);
    const sensorBottom = Math.max(...sensorYs);

    const nanoBounds = getNanoBounds();

    const getBetweenIcX = (lane = 0) => {
      const padding = GRID_SIZE * 7;

      let gapStart = null;
      let gapEnd = null;

      // Sensor/IC is left of Nano.
      if (sensorRight < nanoBounds.left) {
        gapStart = sensorRight + padding;
        gapEnd = nanoBounds.left - padding;
      }

      // Nano is left of Sensor/IC.
      if (nanoBounds.right < sensorLeft) {
        gapStart = nanoBounds.right + padding;
        gapEnd = sensorLeft - padding;
      }

      if (gapStart !== null && gapEnd !== null && gapEnd > gapStart) {
        return snapToGrid((gapStart + gapEnd) / 2 + lane * GRID_SIZE * 4);
      }

      // Fallback if bodies overlap horizontally.
      const sensorCenter = (sensorLeft + sensorRight) / 2;
      const nanoCenter = (nanoBounds.left + nanoBounds.right) / 2;
      return snapToGrid((sensorCenter + nanoCenter) / 2 + lane * GRID_SIZE * 4);
    };

  const findSensorId = (wire) =>
    sourcePart ? findPartSensorPinId(sourcePart, wire) : findSensorPinId(wire);

  const findConnectionPins = (matcher) => {
    return connections
      .filter(matcher)
      .map((wire) => {
        const sensorId = findSensorId(wire);
        return getLocalPinById(sensorId);
      })
      .filter(Boolean);
  };

  const getWireLocalPin = (wire) => {
    const sensorId = findSensorId(wire);
    return getLocalPinById(sensorId);
  };

  const getWireText = (wire) => {
    const pin = getWireLocalPin(wire);

    return normalizePin(
      [
        wire.purpose,
        wire.sensor_pin,
        wire.sensor_pin_name,
        wire.from,
        pin?.label,
        pin?.function,
      ]
        .filter(Boolean)
        .join(" ")
    );
  };

  const getWireTargetText = (wire) =>
    normalizePin(wire.target_pin || wire.to || "");

  const isReferenceWire = (wire) => {
    const text = getWireText(wire);

    return (
      text.includes("VREF") ||
      text.includes("REFERENCE") ||
      text.includes("ADCREFERENCE")
    );
  };

  const isSupplyTarget = (wire) => {
    const target = getWireTargetText(wire);

    return (
      target.includes("3V3") ||
      target.includes("3V") ||
      target.includes("5V") ||
      target.includes("VIN")
    );
  };

  const isTruePowerWire = (wire) => {
    if (isReferenceWire(wire)) return false;

    const text = getWireText(wire);

    return (
      isSupplyTarget(wire) &&
      (
        text.includes("VDD") ||
        text.includes("VCC") ||
        text.includes("VIN") ||
        text.includes("AVDD") ||
        text.includes("DVDD") ||
        text.includes("VDDIO") ||
        text.includes("IOPOWER") ||
        text.includes("POWER")
      )
    );
  };

  const isGroundWire = (wire) =>
    wirePurposeIncludes(wire, ["Ground"]) ||
    getWireTargetText(wire).includes("GND") ||
    getWireText(wire).includes("GND");

  const powerPins = findConnectionPins(isTruePowerWire);
  const groundPins = findConnectionPins(isGroundWire);

  const sdaPins = findConnectionPins((wire) =>
    wirePurposeIncludes(wire, ["I2C SDA", "SDA"]) ||
    getWireTargetText(wire).includes("A4")
  );

  const sclPins = findConnectionPins((wire) =>
    wirePurposeIncludes(wire, ["I2C SCL", "SCL"]) ||
    getWireTargetText(wire).includes("A5")
  );

  const powerPin = powerPins[0] || null;

  const groundPin =
    powerPin && groundPins.length
      ? [...groundPins].sort(
          (a, b) =>
            Math.abs(a.y - powerPin.y) - Math.abs(b.y - powerPin.y)
        )[0]
      : groundPins[0] || null;

  const sdaPin = sdaPins[0] || null;
  const sclPin = sclPins[0] || null;

  const powerTarget =
    connections.find((wire) => {
      const id = findSensorId(wire);
      return powerPin && id === powerPin.id;
    })?.target_pin || "3V3";

  const railLabel = normalizePin(powerTarget).includes("5V") ? "5V" : "3V3";

  const pinRef = (pinOrId) =>
    typeof pinOrId === "string" ? pinOrId : pinOrId.id;

  const addTrace = (...pts) => {
    extraTraces.push(makeSupportTrace(pts, sourcePartId));
  };

  const addTraceWithMeta = (meta, ...pts) => {
    const trace = makeSupportTrace(pts, sourcePartId);

    Object.assign(trace, meta);

    extraTraces.push(trace);
  };

  const addSupportBranchToPin = (partPin, targetPin, branchLane = 0) => {
    if (!partPin || !targetPin) return;

    const partX = snapToGrid(partPin.x);
    const partY = snapToGrid(partPin.y);
    const targetX = snapToGrid(targetPin.x);
    const targetY = snapToGrid(targetPin.y);

    const branchPoints = [pinRef(partPin)];

    /*
      Leave capacitors/resistors sideways from the terminal first.
      This prevents the support branch from stacking on top of the VCC/GND
      vertical trace that already touches the same cap/res node.
    */
    const pinIdText = String(partPin.id || "");
    const naturalSide = pinIdText.includes("-pin-A")
      ? -1
      : pinIdText.includes("-pin-B")
        ? 1
        : targetX < partX
          ? -1
          : 1;

    const stagger = GRID_SIZE * (2 + branchLane);
    const exitX = snapToGrid(partX + naturalSide * stagger);

    branchPoints.push({ x: exitX, y: partY });

    if (partY === targetY) {
      const jogDirection = branchLane % 2 === 0 ? -1 : 1;
      const jogY = snapToGrid(
        partY + jogDirection * GRID_SIZE * (2 + Math.floor(branchLane / 2))
      );

      branchPoints.push(
        { x: exitX, y: jogY },
        { x: targetX, y: jogY },
        pinRef(targetPin)
      );
    } else {
      branchPoints.push(
        { x: exitX, y: targetY },
        pinRef(targetPin)
      );
    }

    addTraceWithMeta(
      {
        trimAtFirstMainConnection: true,
        trimOnlyToPinId: targetPin.id,
      },
      ...branchPoints
    );
  };

  const addPullupSignalTap = (resistorPin, targetPin, lane = 0) => {
    if (!resistorPin || !targetPin) return;

    const tapX = snapToGrid(resistorPin.x - GRID_SIZE * (2 + lane));
    const resistorY = snapToGrid(resistorPin.y);
    const targetY = snapToGrid(targetPin.y);
    const targetX = snapToGrid(targetPin.x);

    addTraceWithMeta(
      {
        trimAtFirstMainConnection: true,
        trimOnlyToPinId: targetPin.id,
      },
      pinRef(resistorPin),
      { x: tapX, y: resistorY },
      { x: tapX, y: targetY },
      { x: targetX, y: targetY },
      pinRef(targetPin)
    );
  };

  const chooseClearSupportY = (preferredY, options = {}) => {
    const clearance = options.clearance ?? GRID_SIZE * 4;

    const occupiedRows = new Set(
      connections
        .flatMap((wire) => {
          const sensorId = findSensorId(wire);
          const sensorPin = getLocalPinById(sensorId);
          const targetPin = getPinById(findTargetPinId(wire));

          return [sensorPin?.y, targetPin?.y];
        })
        .filter((value) => Number.isFinite(value))
        .map((value) => snapToGrid(value))
    );

    const preferred = snapToGrid(preferredY);
    const candidates = [];

    for (let step = 0; step <= 36; step += 1) {
      if (step === 0) {
        candidates.push(preferred);
      } else {
        candidates.push(
          snapToGrid(preferred - step * GRID_SIZE),
          snapToGrid(preferred + step * GRID_SIZE)
        );
      }
    }

    return (
      candidates.find((candidateY) =>
        [...occupiedRows].every(
          (rowY) => Math.abs(rowY - candidateY) >= clearance
        )
      ) || preferred
    );
  };

  if (powerPin && groundPin) {
    const supportX = getBetweenIcX(0);

    const capY = chooseClearSupportY((powerPin.y + groundPin.y) / 2, {
      clearance: GRID_SIZE * 4,
    });
    const vccY = snapToGrid(capY - GRID_SIZE * 6);
    const gndY = snapToGrid(capY + GRID_SIZE * 6);

    const routeTopY = vccY;

    const cap = makeSupportPart("capacitor", "0.1uF", supportX, capY, sourcePartId);
    extraParts.push(cap);

    const [capA, capB] = getPartPins(cap);

    const vccLabel = makeSupportPart("vcc", railLabel, capA.x, vccY, sourcePartId);
    const gndLabel = makeSupportPart("gnd", "GND", capB.x, gndY, sourcePartId);

    extraParts.push(vccLabel, gndLabel);

    const [vccPin] = getPartPins(vccLabel);
    const [gndPinPart] = getPartPins(gndLabel);

    addTraceWithMeta(
      {
        allowSameNetPassThrough: true,
      },
      pinRef(vccPin),
      pinRef(capA)
    );

    addTraceWithMeta(
      {
        allowSameNetPassThrough: true,
      },
      pinRef(capB),
      pinRef(gndPinPart)
    );

    addSupportBranchToPin(capA, powerPin, 0);

// Do not add a separate branch from the GND symbol.
// The vertical capB -> GND symbol trace already passes through / touches
// the generated GND net and creates the needed junction.

    if (sdaPin && sclPin && powerPin) {
      const pullupX = getBetweenIcX(1);

      const topSignalY = Math.min(sdaPin.y, sclPin.y);

      const upperPullY = snapToGrid(topSignalY - GRID_SIZE * 10);
      const lowerPullY = snapToGrid(topSignalY - GRID_SIZE * 7);

      const sdaIsAboveScl = sdaPin.y <= sclPin.y;

      const sdaPullY = sdaIsAboveScl ? upperPullY : lowerPullY;
      const sclPullY = sdaIsAboveScl ? lowerPullY : upperPullY;

      const sdaPull = makeSupportPart(
        "resistor",
        "4.7k",
        pullupX,
        sdaPullY,
        sourcePartId
      );

      const sclPull = makeSupportPart(
        "resistor",
        "4.7k",
        pullupX,
        sclPullY,
        sourcePartId
      );

      extraParts.push(sdaPull, sclPull);

      const [sdaA, sdaB] = getPartPins(sdaPull);
      const [sclA, sclB] = getPartPins(sclPull);

      const pullupRailNetKey =
        railLabel === "5V" ? "NET:5V" : "NET:3V3";

      const pullupVcc = makeSupportPart(
        "vcc",
        railLabel,
        snapToGrid(sdaB.x),
        snapToGrid(Math.min(sdaB.y, sclB.y) - GRID_SIZE * 6),
        sourcePartId
      );

      extraParts.push(pullupVcc);

      const [pullupVccPin] = getPartPins(pullupVcc);

      const pullupBTopToBottom = [sdaB, sclB].sort((a, b) => a.y - b.y);

      addTraceWithMeta(
        {
          allowSameNetPassThrough: true,
          netKeys: [pullupRailNetKey],
          directSupportRail: true,
        },
        pinRef(pullupVccPin),
        ...pullupBTopToBottom.map((pin) => pinRef(pin))
      );

      addPullupSignalTap(sdaA, sdaPin, 0);
      addPullupSignalTap(sclA, sclPin, 1);
    }
  }

  return { extraParts, extraTraces };
};

const average = (values, fallback = 0) => {
  const nums = values.filter((value) => Number.isFinite(value));
  if (!nums.length) return fallback;
  return nums.reduce((sum, value) => sum + value, 0) / nums.length;
};

const getAutoPartPlacement = (part, connections = [], straps = []) => {
  const wires = [...connections, ...straps];

  const nanoBounds = getNanoBounds();
  const partBounds = getPartBounds(part);
  const partWidth = partBounds.right - partBounds.left;
  const partCenterX = (partBounds.left + partBounds.right) / 2;

  const targetPins = wires
    .map((wire) => getPinById(findTargetPinId(wire)))
    .filter(Boolean);

  const sourcePins = wires
    .map((wire) => getPinById(findPartSensorPinId(part, wire)))
    .filter(Boolean);

  const targetLeftCount = targetPins.filter((pin) =>
    pin.id?.startsWith("nano-left")
  ).length;

  const targetRightCount = targetPins.filter((pin) =>
    pin.id?.startsWith("nano-right")
  ).length;

  const sourceLeftCount = sourcePins.filter((pin) => pin.x < part.x).length;
  const sourceRightCount = sourcePins.filter((pin) => pin.x >= part.x).length;

  /*
    If most Nano targets are on the left, place IC on the left.
    If most Nano targets are on the right, place IC on the right.
    Also prefer the side where the IC pins face the Nano pins.
  */
  const leftPlacementScore = targetLeftCount + sourceRightCount;
  const rightPlacementScore = targetRightCount + sourceLeftCount;

  const placePartOnLeft = leftPlacementScore >= rightPlacementScore;

  /*
    Bigger gap for more wires.
    This is the main fix for clutter.
  */
  const wireGap = GRID_SIZE * (20 + Math.min(wires.length * 2, 24));

  const desiredPartCenterX = placePartOnLeft
    ? nanoBounds.left - wireGap - partWidth / 2
    : nanoBounds.right + wireGap + partWidth / 2;

  /*
    Vertically align the average IC pin used by wiring with the average Nano pin.
    This avoids huge top/bottom loops.
  */
  const currentY0 = getPlacedPartY(part);

  const sourceAverageOffsetY = average(
    sourcePins.map((pin) => pin.y - currentY0),
    0
  );

  const targetAverageY = average(
    targetPins.map((pin) => pin.y),
    currentY0
  );

  const desiredY0 = targetAverageY - sourceAverageOffsetY;

  const nextX = snapToGrid(part.x + (desiredPartCenterX - partCenterX));
  const nextY = snapToGrid(desiredY0 - PART_VERTICAL_NUDGE);

  return {
    ...part,
    x: nextX,
    y: nextY,
  };
};

const shiftSupportLayout = (parts, supportTraces, dx, dy) => {
  const shiftedParts = parts.map((part) => ({
    ...part,
    x: snapToGrid(part.x + dx),
    y: snapToGrid(part.y + dy),
  }));

  const shiftedTraces = supportTraces.map((trace) => {
    const shifted = trace.map((point) => {
      if (point.pinId) return point;

      return {
        ...point,
        x: snapToGrid(point.x + dx),
        y: snapToGrid(point.y + dy),
      };
    });

    /*
      Arrays do not preserve custom props through .map().
      Preserve every trace flag, especially trimAtFirstMainConnection.
    */
    Object.assign(shifted, {
      manual: trace.manual,
      autoSupport: trace.autoSupport,
      autoGenerated: trace.autoGenerated,
      sourcePartId: trace.sourcePartId,
      routeLane: trace.routeLane,
      trimAtFirstMainConnection: trace.trimAtFirstMainConnection,
      trimOnlyToPinId: trace.trimOnlyToPinId,
      allowSameNetPassThrough: trace.allowSameNetPassThrough,
      netKeys: trace.netKeys,
      directSupportRail: trace.directSupportRail,
    });

    return shifted;
  });

  return {
    extraParts: shiftedParts,
    extraTraces: shiftedTraces,
  };
};

const generateWiringForPart = async (partId) => {
  try {
    finishActiveTrace({ discardInvalid: true });
    setIsGenerating(true);
    setTraceMenu(null);
    setMode("select");

    const part = schematicParts.find((item) => item.id === partId);

    if (!part) {
      alert("Could not find this schematic part.");
      return;
    }

    if (part.type !== "datasheet_ic") {
      alert("Upload a datasheet/schematic for this component first.");
      return;
    }

    if (!part.sourcePdf) {
      alert("This component does not have its original PDF attached. Re-upload the schematic, then generate wiring.");
      return;
    }

    if (!part.pins?.length) {
      alert("This component has no extracted pins yet.");
      return;
    }

    const componentForBackend = {
      id: part.id,
      ref: part.ref || "U?",
      name: part.name || part.label || "Uploaded Component",
      type: part.type || "Sensor",
      protocols: part.protocols || [],
      pins: part.pins || [],
    };

    const formData = new FormData();
    formData.append("pdf", part.sourcePdf);
    formData.append("component", JSON.stringify(componentForBackend));

    const response = await apiFetch(apiUrl("api/upload-datasheet-wiring"), {
      method: "POST",
      body: formData,
    });

    const rawText = await response.text();
    console.log("PART WIRING RAW:", rawText);

    let data;

    try {
      data = JSON.parse(rawText);
    } catch {
      throw new Error(`Backend did not return JSON. Status: ${response.status}`);
    }

    if (!response.ok || data.error) {
      throw new Error(data.error || "Failed to generate wiring for this component");
    }

    const connections = data.pin_to_pin_connections || [];

    const strapMap = new Map();

    [
      ...(data.strap_connections || []),
      ...(data.optional_connections || []),
    ].forEach((wire) => {
      const key = `${wire.sensor_pin_id || wire.sensor_pin}->${wire.target_sensor_pin_id || wire.target_pin_id || wire.target_pin}`;
      strapMap.set(key, wire);
    });

    const straps = [...strapMap.values()];

    const movedPart = getAutoPartPlacement(part, connections, straps);

    console.log("PART MAIN CONNECTIONS:", connections);
    console.log("PART STRAP CONNECTIONS:", straps);

    const makeTraceFromPartWire = (wire, routeLane = 0) => {
      const sensorId = findPartSensorPinId(movedPart, wire);
      let targetId = findTargetPinId(wire);

      // Backend local strap IDs may come back as sensor-1-pin-N.
      // For placed schematic parts, convert that to the real part id.
      if (targetId?.startsWith("sensor-1-pin-")) {
        targetId = targetId.replace("sensor-1", movedPart.id);
      }

      console.log("PART MATCHED:", {
        partId,
        partName: part.name,
        purpose: wire.purpose,
        sensor_pin: wire.sensor_pin,
        sensor_pin_number: wire.sensor_pin_number,
        sensorId,
        target_pin: wire.target_pin,
        targetId,
      });

      const sensorPoint = getPinById(sensorId);
      const targetPoint = getPinById(targetId);

      if (!sensorPoint || !targetPoint) return null;

      return makeGeneratedTraceForPart(
        [
          { pinId: sensorPoint.id },
          { pinId: targetPoint.id },
        ],
        partId,
        routeLane
      );
    };

    const generatedTraces = connections
      .map((wire, index) => makeTraceFromPartWire(wire, index))
      .filter(Boolean);

    const generatedStrapTraces = straps
      .map((wire, index) =>
        makeTraceFromPartWire(wire, connections.length + index)
      )
      .filter(Boolean);

    if (!generatedTraces.length) {
      alert("Backend returned wiring, but frontend could not map pins for this component. Check PART MATCHED logs.");
      return;
    }

    const support = buildSupportNetwork(connections, {
      part: movedPart,
    });

    setSchematicParts((current) => [
      ...current
        .map((item) => (item.id === partId ? movedPart : item))
        .filter((item) => !(item.autoSupport && item.sourcePartId === partId)),
      ...support.extraParts,
    ]);

    setTraces((current) => [
      ...current.filter((trace) => trace.sourcePartId !== partId),
      ...support.extraTraces,
      ...generatedTraces,
    ]);

    setStrapTraces((current) => [
      ...current.filter((trace) => trace.sourcePartId !== partId),
      ...generatedStrapTraces,
    ]);

    setSelectedTrace(null);
    setTraceMenu(null);
    setActiveTrace([]);
  } catch (error) {
    console.error(error);
    alert(error.message || "Failed to generate wiring for this component");
  } finally {
    setIsGenerating(false);
    setTraceMenu(null);
  }
};

const generateWiring = async () => {
  try {
    finishActiveTrace({ discardInvalid: true });
    setIsGenerating(true);
    setTraceMenu(null);
    setMode("select");

    if (!uploadedPdf) {
      alert("Upload a datasheet PDF first.");
      return;
    }

    if (!uploadedComponent?.pins?.length) {
    alert("Wait for the datasheet pins to load before generating wiring.");
    return;
  }

    const formData = new FormData();
    formData.append("pdf", uploadedPdf);
    formData.append("component", JSON.stringify(uploadedComponent));

    const response = await apiFetch(apiUrl("api/upload-datasheet-wiring"), {
      method: "POST",
      body: formData,
    });

    const rawText = await response.text();
    console.log("WIRING RAW:", rawText);

    let data;
    try {
      data = JSON.parse(rawText);
    } catch {
      throw new Error(`Backend did not return JSON. Status: ${response.status}`);
    }

    if (!response.ok || data.error) {
      throw new Error(data.error || "Failed to generate wiring");
    }

    const connections = data.pin_to_pin_connections || [];

    const strapMap = new Map();

    [
      ...(data.strap_connections || []),
      ...(data.optional_connections || []),
    ].forEach((wire) => {
      const key = `${wire.sensor_pin_id || wire.sensor_pin}->${wire.target_sensor_pin_id || wire.target_pin_id || wire.target_pin}`;
      strapMap.set(key, wire);
    });

    const straps = [...strapMap.values()];

    console.log("MAIN CONNECTIONS:", connections);
    console.log("STRAP CONNECTIONS:", straps);

    console.table(
      connections.map((wire) => ({
        type: "main",
        sensor_pin: wire.sensor_pin,
        sensor_pin_id: wire.sensor_pin_id,
        target_pin: wire.target_pin,
        target_pin_id: wire.target_pin_id,
      }))
    );

    console.table(
      straps.map((wire) => ({
        type: "strap",
        sensor_pin: wire.sensor_pin,
        sensor_pin_id: wire.sensor_pin_id,
        target_pin: wire.target_pin,
        target_pin_id: wire.target_pin_id,
      }))
    );

    const makeTraceFromWire = (wire, routeLane = 0) => {
    const sensorId = findSensorPinId(wire);
    const targetId = findTargetPinId(wire);

    console.log("MATCHED:", {
      purpose: wire.purpose,
      sensorPin: wire.sensor_pin,
      sensorPinNumber: wire.sensor_pin_number,
      sensorId,
      targetPin: wire.target_pin,
      targetId,
    });

    const sensorPoint = getPinById(sensorId);
    const targetPoint = getPinById(targetId);

    if (!sensorPoint || !targetPoint) return null;

    return makeGeneratedTraceForPart(
      [
        { pinId: sensorPoint.id },
        { pinId: targetPoint.id },
      ],
      null,
      routeLane
    );
  };

  const generatedTraces = connections
    .map((wire, index) => makeTraceFromWire(wire, index))
    .filter(Boolean);

  const generatedStrapTraces = straps
    .map((wire, index) => makeTraceFromWire(wire, connections.length + index))
    .filter(Boolean);

    if (!generatedTraces.length) {
      alert("Backend returned wiring, but frontend could not map main pins. Check WIRE MAP logs.");
      return;
    }

    const nextSensorPos = getAutoSensorPlacement(connections, straps);

    const dx = nextSensorPos.x - uploadedComponent.x;
    const dy = nextSensorPos.y - uploadedComponent.y;

    const rawSupport = buildSupportNetwork(connections);

    const shiftedSupport = shiftSupportLayout(
      rawSupport.extraParts,
      rawSupport.extraTraces,
      dx,
      dy
    );

    setUploadedComponent((current) => ({
      ...current,
      x: nextSensorPos.x,
      y: nextSensorPos.y,
    }));

    setSchematicParts((current) => [
      ...current.filter((part) => !part.autoSupport),
      ...shiftedSupport.extraParts,
    ]);

    // Put support traces first so they render behind the main sensor wiring.
    // These are real electrical connections, so keep them solid in `traces`.
    setTraces([
      ...shiftedSupport.extraTraces,
      ...generatedTraces,
    ]);

    // Only optional/strap connections go here.
    setStrapTraces(generatedStrapTraces);

    setSelectedTrace(null);
    setTraceMenu(null);
    setActiveTrace([]);

  } catch (error) {
    console.error("Failed to generate wiring:", error);
    alert(error.message || "Failed to generate wiring");
  } finally {
    setIsGenerating(false);
  }
};

  const getWorldPoint = (e) => {
    const rect = canvasRef.current.getBoundingClientRect();

    const mouseX = e.clientX - rect.left;
    const mouseY = e.clientY - rect.top;

    const centerX = rect.width / 2;
    const centerY = rect.height / 2;

    const unsnappedPoint = {
      x: (mouseX - centerX - offsetRef.current.x) / zoomRef.current,
      y: (mouseY - centerY - offsetRef.current.y) / zoomRef.current,
    };

    const rawPoint = {
      x: snapToGrid(unsnappedPoint.x),
      y: snapToGrid(unsnappedPoint.y),
    };

    const pinTargets = getPinTargets();
    let closestPin = null;
    let closestDistance = Infinity;

    pinTargets.forEach((pin) => {
      const isPartPin = pin.id?.startsWith("part-");

      const radius = isPartPin
        ? PART_SNAP_RADIUS
        : 20;

      const distance = Math.hypot(
        unsnappedPoint.x - pin.x,
        unsnappedPoint.y - pin.y
      );

      if (distance < radius && distance < closestDistance) {
        closestPin = pin;
        closestDistance = distance;
      }
    });

    setHoveredPin(closestPin);

    return closestPin
      ? { x: closestPin.x, y: closestPin.y, pinId: closestPin.id }
      : rawPoint;
  };

  const getNearestPartPinFromEvent = (e, partId) => {
    const part = schematicParts.find((item) => item.id === partId);
    if (!part) return getWorldPoint(e);

    const rect = canvasRef.current.getBoundingClientRect();

    const mouseX = e.clientX - rect.left;
    const mouseY = e.clientY - rect.top;

    const centerX = rect.width / 2;
    const centerY = rect.height / 2;

    const worldPoint = {
      x: (mouseX - centerX - offsetRef.current.x) / zoomRef.current,
      y: (mouseY - centerY - offsetRef.current.y) / zoomRef.current,
    };

    const pins = getPartPins(part);

    let closestPin = null;
    let closestDistance = Infinity;

    pins.forEach((pin) => {
      const distance = Math.hypot(worldPoint.x - pin.x, worldPoint.y - pin.y);

      if (distance < closestDistance) {
        closestPin = pin;
        closestDistance = distance;
      }
    });

    if (!closestPin) {
      return getWorldPoint(e);
    }

    setHoveredPin(closestPin);

    return {
      x: closestPin.x,
      y: closestPin.y,
      pinId: closestPin.id,
    };
  };

  const addTracePointFromPoint = (nextPoint) => {
    setTraceMenu(null);
    setSelectedTrace(null);
    setTraceDraftNotice("");

    setActiveTrace((current) => {
      if (!current.length) return [nextPoint];

      const last = resolveTracePoint(current[current.length - 1]);
      const next = resolveTracePoint(nextPoint);

      if (sameWorldPoint(last, next)) return current;

      const pointsToAdd = [];

      // Force manual traces to stay 90-degree only.
      if (last.x !== next.x && last.y !== next.y) {
        const elbow = {
          x: next.x,
          y: last.y,
        };

        if (!sameWorldPoint(last, elbow) && !sameWorldPoint(elbow, next)) {
          pointsToAdd.push(elbow);
        }
      }

      pointsToAdd.push(nextPoint);

      return [...current, ...pointsToAdd];
    });
  };

  const addTracePoint = (e) => {
    addTracePointFromPoint(getWorldPoint(e));
  };

  const startTraceDrag = (e, traceType, traceIndex = null, traceKind = "main") => {
    if (e.button !== 0) return;

    e.stopPropagation();

    if (traceType === "saved") {
      selectWholeTrace(e, traceKind, traceIndex);
    }

    if (traceType === "saved") {
      setActiveTrace([]);
      setCursorPoint(null);
    }

    const startPoints =
      traceType === "active" ? activeTrace : traces[traceIndex];

    traceDragRef.current = {
      traceType,
      traceIndex,
      x: e.clientX,
      y: e.clientY,
      startPoints,
      manual: Boolean(startPoints?.manual),
    };

    canvasRef.current.setPointerCapture(e.pointerId);
    setTraceMenu(null);
  };

  const moveTraceDrag = (e) => {
    if (!traceDragRef.current) return false;

    const dx = snapToGrid((e.clientX - traceDragRef.current.x) / zoom);
    const dy = snapToGrid((e.clientY - traceDragRef.current.y) / zoom);

    const movedPoints = traceDragRef.current.startPoints.map((p) => {
      if (p.pinId) return p;

      return {
        ...p,
        x: p.x + dx,
        y: p.y + dy,
      };
    });

    if (traceDragRef.current.manual) {
      movedPoints.manual = true;
    }

    if (traceDragRef.current.traceType === "active") {
      setActiveTrace(movedPoints);
    } else {
      setTraces((current) =>
        current.map((trace, index) =>
          index === traceDragRef.current.traceIndex ? movedPoints : trace
        )
      );
    }

    return true;
  };

  const stopTraceDrag = (e) => {
    if (!traceDragRef.current) return;

    traceDragRef.current = null;

    try {
      canvasRef.current.releasePointerCapture(e.pointerId);
    } catch {}
  };

  const getTraceForKind = (traceKind, traceIndex) => {
    return traceKind === "strap"
      ? strapTraces[traceIndex]
      : traces[traceIndex];
  };

  const setTraceForKind = (traceKind, traceIndex, nextTrace) => {
    if (traceKind === "strap") {
      setStrapTraces((current) =>
        current.map((trace, index) =>
          index === traceIndex ? nextTrace : trace
        )
      );
      return;
    }

    setTraces((current) =>
      current.map((trace, index) =>
        index === traceIndex ? nextTrace : trace
      )
    );
  };

  const startSegmentDrag = (e, traceKind, traceIndex, segmentIndex) => {
    if (e.button !== 0 || mode === "trace") return;

    e.preventDefault();
    e.stopPropagation();
    clearTraceClickTimer();

    const sourceTrace = getTraceForKind(traceKind, traceIndex);
    if (!sourceTrace) return;

    const routeIndex =
      traceKind === "strap" ? traces.length + traceIndex : traceIndex;

    const renderedPoints = getRenderedTracePoints(sourceTrace, routeIndex);
    const a = renderedPoints[segmentIndex];
    const b = renderedPoints[segmentIndex + 1];

    if (!a || !b) return;

    const isVertical = Math.abs(a.x - b.x) < 0.001;
    const isHorizontal = Math.abs(a.y - b.y) < 0.001;

    if (!isVertical && !isHorizontal) return;

    setSelectedTrace({
      type: "segment",
      traceKind,
      traceIndex,
      segmentIndex,
    });

    segmentDragRef.current = {
      traceKind,
      traceIndex,
      segmentIndex,
      orientation: isVertical ? "vertical" : "horizontal",
      x: e.clientX,
      y: e.clientY,
      startPoints: renderedPoints.map((point) => ({ ...point })),
    };

    canvasRef.current.setPointerCapture(e.pointerId);
    setTraceMenu(null);
  };

  const moveSegmentDrag = (e) => {
    if (!segmentDragRef.current) return false;

    const drag = segmentDragRef.current;

    const dx = snapToGrid((e.clientX - drag.x) / zoom);
    const dy = snapToGrid((e.clientY - drag.y) / zoom);

    const movedPoints = drag.startPoints.map((point) => ({ ...point }));

    const i = drag.segmentIndex;
    const a = movedPoints[i];
    const b = movedPoints[i + 1];

    if (!a || !b) return false;

    if (drag.orientation === "vertical") {
      // Move vertical segment left/right.
      // Adjacent horizontal pieces stretch/shrink.
      movedPoints[i] = {
        ...a,
        x: a.x + dx,
      };

      movedPoints[i + 1] = {
        ...b,
        x: b.x + dx,
      };
    } else {
      // Move horizontal segment up/down.
      // Adjacent vertical pieces stretch/shrink.
      movedPoints[i] = {
        ...a,
        y: a.y + dy,
      };

      movedPoints[i + 1] = {
        ...b,
        y: b.y + dy,
      };
    }

    const nextTrace = makeManualTrace(movedPoints);
    setTraceForKind(drag.traceKind, drag.traceIndex, nextTrace);

    return true;
  };

  const stopSegmentDrag = (e) => {
    if (!segmentDragRef.current) return;

    segmentDragRef.current = null;

    try {
      canvasRef.current.releasePointerCapture(e.pointerId);
    } catch {}
  };

  const openPartMenu = (e, partId) => {
    e.preventDefault();
    e.stopPropagation();

    const part = schematicParts.find((item) => item.id === partId);

    setTraceMenu({
      type: "part",
      partId,
      partType: part?.type,
      x: e.clientX,
      y: e.clientY,
    });
  };

  const deleteSchematicPart = (partId) => {
    setSchematicParts((current) => current.filter((part) => part.id !== partId));

    const isConnectedToPart = (trace) =>
      trace.some((point) => point.pinId?.startsWith(`${partId}-`));

    setTraces((current) => current.filter((trace) => !isConnectedToPart(trace)));
    setStrapTraces((current) => current.filter((trace) => !isConnectedToPart(trace)));

    setActiveTrace((current) =>
      isConnectedToPart(current) ? [] : current
    );

    setTraceMenu(null);
  };

  const startPan = (e) => {
    if (mode === "trace") {
      addTracePoint(e);
      return;
    }

    setSelectedTrace(null);

    if (e.button !== 0 && e.button !== 1) return;

    setCanvasMovementActive(true);
    dragRef.current = {
      x: e.clientX,
      y: e.clientY,
      startOffset: { ...offsetRef.current },
    };

    canvasRef.current.setPointerCapture(e.pointerId);
    setTraceMenu(null);
  };

  const movePan = (e) => {
    if (mode === "trace") {
      setCursorPoint(getWorldPoint(e));
    }

    if (moveSegmentDrag(e)) return;
    if (moveTraceDrag(e)) return;

    if (!dragRef.current) return;

    const nextOffset = {
      x: dragRef.current.startOffset.x + (e.clientX - dragRef.current.x),
      y: dragRef.current.startOffset.y + (e.clientY - dragRef.current.y),
    };
    offsetRef.current = nextOffset;
    if (panFrameRef.current) window.cancelAnimationFrame(panFrameRef.current);
    panFrameRef.current = window.requestAnimationFrame(() => {
      panFrameRef.current = null;
      applyWorldTransform(zoomRef.current, nextOffset);
    });
  };

  const stopPan = (e) => {
    const wasPanning = Boolean(dragRef.current);
    dragRef.current = null;
    if (wasPanning) setOffset({ ...offsetRef.current });
    setCanvasMovementActive(false);
    stopSegmentDrag(e);
    stopTraceDrag(e);

    try {
      canvasRef.current.releasePointerCapture(e.pointerId);
    } catch {}
  };

  const startComponentDrag = (e, component) => {
    if (mode === "trace") {
      e.stopPropagation();

      if (component.startsWith("part:")) {
        const partId = component.replace("part:", "");
        addTracePointFromPoint(getNearestPartPinFromEvent(e, partId));
        return;
      }

      addTracePoint(e);
      return;
    }

    if (e.button !== 0) return;

    e.stopPropagation();

    let startPos;

    if (component.startsWith("part:")) {
      const partId = component.replace("part:", "");
      startPos = schematicParts.find((part) => part.id === partId);
    } else {
      startPos = component === "sensor" ? uploadedComponent : nanoPos;
    }

    if (!startPos) return;

    componentDragRef.current = {
      component,
      x: e.clientX,
      y: e.clientY,
      startPos: { ...startPos },
      moved: false,
    };

    e.currentTarget.setPointerCapture(e.pointerId);
    setTraceMenu(null);
  };

  const closestPointOnSegment = (point, a, b) => {
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const lengthSquared = dx * dx + dy * dy;

    if (!lengthSquared) return a;

    const t = Math.max(
      0,
      Math.min(1, ((point.x - a.x) * dx + (point.y - a.y) * dy) / lengthSquared)
    );

    return {
      x: a.x + t * dx,
      y: a.y + t * dy,
    };
  };

  const findPartTraceSnap = (part, nextPos) => {
    const movedPart = {
      ...part,
      x: nextPos.x,
      y: nextPos.y,
    };

    const movingPins = getPartPins(movedPart);
    const allTraces = [...traces, ...strapTraces, activeTrace].filter(
      (trace) => !trace.some((point) => point.pinId?.startsWith(`${part.id}-`))
    );

    let bestSnap = null;

    for (const trace of allTraces) {
      const routed = getRenderedTracePoints(trace, 0).filter(
        (p) => Number.isFinite(p.x) && Number.isFinite(p.y)
      );

      for (let i = 0; i < routed.length - 1; i += 1) {
        const a = routed[i];
        const b = routed[i + 1];

        for (const pin of movingPins) {
          const closest = closestPointOnSegment(pin, a, b);
          const distance = Math.hypot(pin.x - closest.x, pin.y - closest.y);

          if (distance <= PART_SNAP_RADIUS && (!bestSnap || distance < bestSnap.distance)) {
            bestSnap = {
              distance,
              x: snapToGrid(nextPos.x + (closest.x - pin.x)),
              y: snapToGrid(nextPos.y + (closest.y - pin.y)),
            };
          }
        }
      }
    }

    return bestSnap || nextPos;
  };

  const moveComponentDrag = (e) => {
    if (!componentDragRef.current) return;

    e.stopPropagation();

    const dx = (e.clientX - componentDragRef.current.x) / zoom;
    const dy = (e.clientY - componentDragRef.current.y) / zoom;

    const nextPos = {
      x: snapToGrid(componentDragRef.current.startPos.x + dx),
      y: snapToGrid(componentDragRef.current.startPos.y + dy),
    };

    if (componentDragRef.current.component.startsWith("part:")) {
      const partId = componentDragRef.current.component.replace("part:", "");
      const movingPart = schematicParts.find((part) => part.id === partId);

      if (!movingPart) return;

      const snappedPos = findPartTraceSnap(movingPart, {
        x: snapToGrid(nextPos.x),
        y: snapToGrid(nextPos.y),
      });

      setSchematicParts((current) =>
        current.map((part) =>
          part.id === partId
            ? markManualPartPosition(part, snappedPos.x, snappedPos.y, Number(part.manualPositionRevision || 0) + 1)
            : part
        )
      );
      componentDragRef.current.moved = true;

      return;
    }

    if (componentDragRef.current.component === "sensor") {
      setUploadedComponent((current) => ({
        ...current,
        x: nextPos.x,
        y: nextPos.y,
      }));

      setTraces((current) =>
        current.map((trace) =>
          trace.map((point) => (point.pinId ? { pinId: point.pinId } : point))
        )
      );

      setStrapTraces((current) =>
        current.map((trace) =>
          trace.map((point) => (point.pinId ? { pinId: point.pinId } : point))
        )
      );
    } else {
      setNanoPos(nextPos);
    }
  };

  const stopComponentDrag = (e) => {
    const drag = componentDragRef.current;
    if (import.meta.env.DEV && drag?.moved && drag.component.startsWith("part:") && window.localStorage.getItem("maverick:schematic-drag-debug") === "1") {
      const partId = drag.component.replace("part:", "");
      const committed = schematicParts.find((part) => part.id === partId);
      console.debug("[maverick schematic drag]", {
        partId,
        before: { x: drag.startPos.x, y: drag.startPos.y },
        committed: committed ? { x: committed.x, y: committed.y } : null,
        source: "manual_drag_commit",
        externalStateRevision,
      });
    }
    componentDragRef.current = null;

    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {}
  };

  const getSchematicPartStyle = (part) => {
    const y0 = getPartGridY(part);

    if (part.type === "resistor" || part.type === "capacitor") {
      return {
        transform: `translate(${part.x - 32}px, ${y0 - 16}px)`,
      };
    }

    if (["inductor", "led", "pushbutton", "switch"].includes(part.type)) {
      return {
        transform: `translate(${part.x - 40}px, ${y0 - 22}px)`,
      };
    }

    if (part.type === "datasheet_placeholder") {
      return {
        transform: `translate(${part.x - 90}px, ${y0 - 38}px)`,
      };
    }

    if (part.type === "potentiometer") {
      return {
        transform: `translate(${part.x - 48}px, ${y0 - 54}px)`,
      };
    }

    if (part.type === "connector" || part.type === "blank_connector") {
      const pinCount = part.pinCount || 4;
      const bodyH = pinCount * 24 + 18;

      return {
        transform: `translate(${part.x - 32}px, ${y0 - bodyH / 2 - 16}px)`,
      };
    }

    if (part.type === "blank_ic" || part.type === "datasheet_ic") {
      const { minX, minY } = getIcGeometry(part);

      return {
        transform: `translate(${part.x + minX}px, ${y0 + minY}px)`,
      };
    }

    if (part.type === "gnd") {
      return {
        transform: `translate(${part.x - 20}px, ${y0}px)`,
      };
    }

    if (part.type === "vcc") {
      return {
        // The SVG viewBox starts at y=-52. Align its electrical terminal
        // (local 0,0) exactly to the generated pin target, just like GND.
        transform: `translate(${part.x - 24}px, ${y0 - 52}px)`,
      };
    }

    if (part.type === "net_label") {
      const width = Math.max(88, Math.min(220, 42 + String(part.label || "NET").length * 8));
      return {
        width: `${width}px`,
        transform: `translate(${part.x - width / 2}px, ${y0 - 20}px)`,
      };
    }

    return {
      transform: `translate(${part.x}px, ${y0}px)`,
    };
  };

  const nanoLayout = getNanoLayout();
  const sensorLayout = getSensorLayout();
  const getTraceRenderPlan = () => {
    let occupiedSegments = [];
    const integrityIssues = [];
    let mainConnectionSegments = [];
    const allPartKeepouts = getPartKeepoutRects();
    const allPinKeepouts = getPinKeepoutRects();

    const netSegmentsByPinId = new Map();
    const netSegmentsByKey = new Map();

    const straps = Array.from({ length: strapTraces.length });
    const main = Array.from({ length: traces.length });

    const addSegmentsToMap = (map, key, segments) => {
      if (!key) return;
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(...segments);
    };

    const uniqueSegments = (segments) => {
      const byKey = new Map();
      segments.forEach((segment) => byKey.set(segmentKey(segment), segment));
      return [...byKey.values()];
    };

    const rememberTraceSegments = (trace, lineChunks) => {
      const segments = lineChunks.flatMap(getChunkSegments);
      getTracePinIds(trace).forEach((pinId) => addSegmentsToMap(netSegmentsByPinId, pinId, segments));
      if (trace.trimOnlyToPinId) addSegmentsToMap(netSegmentsByPinId, trace.trimOnlyToPinId, segments);
      getTraceNetKeys(trace).forEach((netKey) => addSegmentsToMap(netSegmentsByKey, netKey, segments));
      return segments;
    };

    const getSameNetSegments = (trace) => {
      const segments = [];
      getTracePinIds(trace).forEach((pinId) => segments.push(...(netSegmentsByPinId.get(pinId) || [])));
      if (trace.trimOnlyToPinId) segments.push(...(netSegmentsByPinId.get(trace.trimOnlyToPinId) || []));
      getTraceNetKeys(trace).forEach((netKey) => segments.push(...(netSegmentsByKey.get(netKey) || [])));
      return uniqueSegments(segments);
    };

    const getTrimCandidateSegments = (trace, sameNetSegments) => {
      if (!trace.trimAtFirstMainConnection) return [];
      const byExactPin = trace.trimOnlyToPinId
        ? netSegmentsByPinId.get(trace.trimOnlyToPinId) || []
        : [];
      return uniqueSegments([...byExactPin, ...sameNetSegments, ...mainConnectionSegments]);
    };

    const segmentsConflict = (a, b, c, d) => {
      const abHorizontal = a.y === b.y;
      const abVertical = a.x === b.x;
      const cdHorizontal = c.y === d.y;
      const cdVertical = c.x === d.x;

      if (abHorizontal && cdHorizontal && a.y === c.y) {
        return overlapAmount(a.x, b.x, c.x, d.x) > 0.001;
      }
      if (abVertical && cdVertical && a.x === c.x) {
        return overlapAmount(a.y, b.y, c.y, d.y) > 0.001;
      }

      const hit = getFirstIntersectionOnSegment(a, b, c, d);
      if (!hit) return false;
      const atCandidateEndpoint = sameWorldPoint(hit, a) || sameWorldPoint(hit, b);
      const atOccupiedEndpoint = sameWorldPoint(hit, c) || sameWorldPoint(hit, d);
      return !(atCandidateEndpoint && atOccupiedEndpoint);
    };

    const routeScore = (points, occupiedToAvoid, keepouts) => {
      const segments = getTraceSegments(points);
      let score = chunkDistance(points);

      for (const segment of segments) {
        for (const rect of keepouts) {
          if (segmentIntersectsRect(segment.a, segment.b, rect)) score += 10_000_000;
        }
        for (const occupied of occupiedToAvoid) {
          if (segmentsConflict(segment.a, segment.b, occupied.a, occupied.b)) score += 1_000_000;
        }
      }

      return score;
    };

    const routeConflictsOccupied = (points, occupiedToAvoid) =>
      getTraceSegments(points).some((segment) =>
        occupiedToAvoid.some((occupied) =>
          segmentsConflict(segment.a, segment.b, occupied.a, occupied.b)
        )
      );

    const traceWithLane = (trace, routeLane, routeSide = 0) => {
      const candidate = [...trace];
      Object.assign(candidate, trace, { routeLane, routeSide });
      return candidate;
    };

    const chooseBoundedRoute = ({
      trace,
      routeIndex,
      basePoints,
      occupiedToAvoid,
      keepouts,
      wireless,
    }) => {
      const candidates = [simplifyRoutePoints(basePoints)];

      // Generated two-endpoint traces can use progressively wider deterministic
      // lanes. This is bounded and avoids the combinatorial keepout splitting
      // that previously froze the renderer when opening Schematic.
      if (
        !wireless &&
        isAutoRoutedTrace(trace) &&
        !trace.autoSupport &&
        !trace.netLabelTrace &&
        !trace.trimAtFirstMainConnection
      ) {
        const baseLane = Number.isFinite(trace.routeLane) ? trace.routeLane : routeIndex;
        const candidateSpecs = [
          { lane: baseLane, side: -1 },
          { lane: baseLane, side: 1 },
        ];
        const laneSteps = traces.length > 36 ? 4 : traces.length > 22 ? 6 : 10;
        for (let step = 1; step <= laneSteps; step += 1) {
          candidateSpecs.push(
            { lane: baseLane + step, side: -1 },
            { lane: baseLane + step, side: 1 },
          );
        }
        candidateSpecs.forEach(({ lane, side }) => {
          candidates.push(
            simplifyRoutePoints(
              getOrthogonalTracePoints(traceWithLane(trace, lane, side), lane)
            )
          );
        });
      }

      let best = candidates[0] || [];
      let bestScore = Number.POSITIVE_INFINITY;

      for (const candidate of candidates) {
        if (!candidate || candidate.length < 2) continue;
        const score = routeScore(candidate, occupiedToAvoid, keepouts);
        if (score < bestScore) {
          best = candidate;
          bestScore = score;
        }
        if (score < 1_000_000) break;
      }

      // The bounded lane candidates are fast and handle the ordinary case.
      // Dense generated schematics can exhaust every local lane, though. In
      // that case use a deterministic grid router with component rectangles as
      // hard keepouts. Existing wires remain soft constraints, so connectivity
      // is preserved without ever drawing through an unrelated component.
      const needsObstacleRoute = shouldUseGeneratedObstacleRouter(trace, {
        wireless,
        autoRouted: isAutoRoutedTrace(trace),
        intersectsObstacles: routeIntersectsObstacles(best, keepouts),
        intersectsOccupied: routeConflictsOccupied(best, occupiedToAvoid),
      });

      if (needsObstacleRoute) {
        const resolved = getResolvedTracePoints(trace);
        const pinIds = getTracePinIds(trace);
        const start = resolved[0];
        const end = resolved[resolved.length - 1];
        const startInfo = getRouteInfoForPin(pinIds[0], start);
        const endInfo = getRouteInfoForPin(pinIds[pinIds.length - 1], end);
        const obstacleKey = keepouts
          .map((rect) => `${rect.id || ""}:${rect.x},${rect.y},${rect.width},${rect.height}`)
          .sort()
          .join(";");
        const occupiedKey = occupiedToAvoid
          .map(segmentKey)
          .sort()
          .join(";");
        const cacheKey = [
          pinIds.join("->"),
          `${start?.x},${start?.y}:${startInfo?.side || 0}`,
          `${end?.x},${end?.y}:${endInfo?.side || 0}`,
          routeIndex,
          obstacleKey,
          occupiedKey,
        ].join("|");

        let obstacleRoute = generatedRouteCacheRef.current.get(cacheKey);
        if (!obstacleRoute) {
          obstacleRoute = routeOrthogonalGrid({
            start,
            end,
            startSide: startInfo?.side || 0,
            endSide: endInfo?.side || 0,
            obstacles: keepouts,
            occupiedSegments: occupiedToAvoid,
            gridSize: GRID_SIZE,
            laneSeed: routeIndex,
          });
          if (obstacleRoute.length) {
            generatedRouteCacheRef.current.set(cacheKey, obstacleRoute);
            if (generatedRouteCacheRef.current.size > 300) {
              const oldestKey = generatedRouteCacheRef.current.keys().next().value;
              generatedRouteCacheRef.current.delete(oldestKey);
            }
          }
        }

        if (obstacleRoute?.length && !routeIntersectsObstacles(obstacleRoute, keepouts)) {
          const obstacleScore = routeScore(obstacleRoute, occupiedToAvoid, keepouts);
          const bestHitsComponent = routeIntersectsObstacles(best, keepouts);
          if (bestHitsComponent || obstacleScore < bestScore) {
            best = obstacleRoute;
            bestScore = obstacleScore;
          }
        } else {
          // Dense drawings can exhaust the occupied-wire lanes even though a
          // component-safe route still exists. Retry without treating existing
          // conductors as hard congestion, then at a finer grid. Component and
          // unrelated-pin keepouts remain authoritative in both passes.
          const relaxedRoute = routeOrthogonalGrid({
            start,
            end,
            startSide: startInfo?.side || 0,
            endSide: endInfo?.side || 0,
            obstacles: keepouts,
            occupiedSegments: [],
            gridSize: GRID_SIZE,
            laneSeed: routeIndex + 97,
          });
          const fineRoute = relaxedRoute?.length ? relaxedRoute : routeOrthogonalGrid({
            start,
            end,
            startSide: startInfo?.side || 0,
            endSide: endInfo?.side || 0,
            obstacles: keepouts,
            occupiedSegments: [],
            gridSize: Math.max(4, GRID_SIZE / 2),
            laneSeed: routeIndex + 211,
          });
          if (fineRoute?.length && !routeIntersectsObstacles(fineRoute, keepouts)) {
            best = fineRoute;
            bestScore = routeScore(fineRoute, occupiedToAvoid, keepouts);
          } else {
            // Never render a misleading trace through a component body or an
            // unrelated terminal. A genuine no-path condition remains visible
            // to the audit rather than producing a dangling half-wire.
            return [];
          }
        }
      }

      return best;
    };

    const buildTracePlan = (trace, traceIndex, routeIndex) => {
      // Long power/ground rails are intentionally replaced by local, explicit
      // net-label stubs. They remain in the logical model for validation, but
      // are not routed or treated as dangling rendered geometry.
      if (trace.renderAsNetLabel && !shouldRenderLogicalConnection(trace, connectionDisplayModes)) {
        return {
          traceView: { points: [], junction: null, junctions: [] },
          renderedPoints: [],
          lineChunks: [],
          segmentChunksByIndex: [],
          intentionallyHidden: true,
        };
      }
      if (
        (trace.netLabelTrace || trace.directNetLabelStub) &&
        !shouldRenderNetLabelStub(trace, connectionDisplayModes)
      ) {
        return {
          traceView: { points: [], junction: null, junctions: [] },
          renderedPoints: [],
          lineChunks: [],
          segmentChunksByIndex: [],
          intentionallyHidden: true,
        };
      }
      const baseView = {
        points: getRenderedTracePoints(trace, routeIndex),
        junction: null,
        junctions: [],
      };

      let renderedPoints = baseView.points;
      let junctions = [];
      const sameNetSegments = getSameNetSegments(trace);

      // A local GND/VCC label is an explicit endpoint-to-symbol connection.
      // Never trim it at a nearby wire: doing so can leave a convincing but
      // electrically floating symbol above the real net.
      if (!trace.directNetLabelStub && !trace.preserveEndpointContinuity && !trace.criticalRoute) {
        const trimTouch = getFirstTouchAgainstSegments(
          renderedPoints,
          getTrimCandidateSegments(trace, sameNetSegments)
        );

        if (trimTouch) {
          renderedPoints = trimPointsAtTouch(renderedPoints, trimTouch);
          junctions = getUniquePoints([...junctions, trimTouch.point]);
        } else {
          const sameNetTouch = getFirstTouchAgainstSegments(renderedPoints, sameNetSegments);
          if (sameNetTouch) {
            if (!trace.allowSameNetPassThrough) {
              renderedPoints = trimPointsAtTouch(renderedPoints, sameNetTouch);
            }
            junctions = getUniquePoints([...junctions, sameNetTouch.point]);
          }
        }
      }

      const wireless = Boolean(trace.wirelessLink || trace.nonConductiveRelationship);
      const shouldAvoidOccupied =
        !trace.directNetLabelStub &&
        !trace.directSupportRail &&
        !trace.trimAtFirstMainConnection &&
        !wireless;
      const occupiedToAvoid = shouldAvoidOccupied
        ? removeSameNetSegmentsFromOccupied(occupiedSegments, sameNetSegments)
        : [];
      // Keep source and destination bodies in the obstacle map. Pin anchors sit
      // outside their exact body rectangles, so the router has a legal portal
      // without granting the rest of the wire permission to cross either
      // endpoint component later in the route.
      const endpointPinIds = new Set(getTracePinIds(trace));
      const keepouts = wireless
        ? []
        : [
            ...allPartKeepouts,
            ...allPinKeepouts.filter((rect) => !endpointPinIds.has(String(rect.pinId || ""))),
          ];

      renderedPoints = chooseBoundedRoute({
        trace,
        routeIndex,
        basePoints: renderedPoints,
        occupiedToAvoid,
        keepouts,
        wireless,
      });

      const integrity = validateRenderedRoute(trace, renderedPoints, pinTargetById);
      const intersectsKeepout = integrity.valid && !wireless && routeIntersectsObstacles(integrity.points, keepouts);
      if (!integrity.valid || intersectsKeepout) {
        const rawIssues = intersectsKeepout
          ? [...integrity.issues, {
              code: "SCHEMATIC.ROUTE_INTERSECTS_COMPONENT",
              traceId: String(trace?.sourceArchitectureEdgeId || trace?.netId || routeIndex),
            }]
          : integrity.issues;
        integrityIssues.push(...routeIntegrityIssueRecords(rawIssues, trace));
        renderedPoints = [];
      } else {
        renderedPoints = integrity.points;
      }

      const lineChunks = renderedPoints.length > 1 ? [renderedPoints] : [];
      const finalSegments = rememberTraceSegments(trace, lineChunks);
      if (!wireless) occupiedSegments.push(...finalSegments);
      if (!trace.autoSupport && !wireless) mainConnectionSegments.push(...finalSegments);

      return {
        traceView: {
          ...baseView,
          points: renderedPoints,
          junction: junctions[0] || null,
          junctions,
        },
        renderedPoints,
        lineChunks,
        segmentChunksByIndex: [],
      };
    };

    traces.forEach((trace, traceIndex) => {
      if (trace.autoSupport) return;
      main[traceIndex] = buildTracePlan(trace, traceIndex, traceIndex);
    });

    strapTraces.forEach((trace, traceIndex) => {
      const routeIndex = traces.length + traceIndex;
      straps[traceIndex] = buildTracePlan(trace, traceIndex, routeIndex);
    });

    traces.forEach((trace, traceIndex) => {
      if (!trace.autoSupport) return;
      main[traceIndex] = buildTracePlan(trace, traceIndex, traceIndex);
    });

    return { straps, main, integrityIssues };
  };

  useEffect(() => {
    if (!focusRequest?.id) return;

    const issue = focusRequest.issue || focusRequest;
    const focus = issue?.focus || {};
    const requestedTraceIndex = Number.isInteger(focus.traceIndex) ? focus.traceIndex : null;
    const requestedSourceEdge = String(
      focus.sourceArchitectureEdgeId || issue.sourceArchitectureEdgeId || issue.source_connection_id || "",
    );
    const requestedSupportId = String(focus.supportRequirementId || issue.supportRequirementId || "");
    const requestedNetId = String(focus.netId || issue.netId || issue.net_id || "");
    const requestedPinId = String(focus.pinId || issue.pinId || issue.pin_id || "");
    const requestedPartId = String(
      focus.partId ||
        focus.targetPartId ||
        issue.partId ||
        issue.part_id ||
        issue.subjectId ||
        issue.subject_id ||
        "",
    );

    const traceIndex = traces.findIndex((trace, index) => {
      if (requestedTraceIndex !== null && index === requestedTraceIndex) return true;
      if (requestedSourceEdge && String(trace.sourceArchitectureEdgeId || "") === requestedSourceEdge) return true;
      if (requestedSupportId && String(trace.supportRequirementId || "") === requestedSupportId) return true;
      if (requestedNetId && String(trace.netId || "") === requestedNetId) return true;
      if (requestedPinId) {
        return trace.some((point) => String(point?.pinId || "") === requestedPinId);
      }
      return false;
    });

    const pinTargets = getPinTargets();
    let part = schematicParts.find(
      (candidate) =>
        String(candidate.id) === requestedPartId ||
        String(candidate.architectureNodeId || "") === requestedPartId ||
        String(candidate.supportRequirementId || "") === requestedSupportId,
    );

    if (!part && requestedPinId) {
      const pin = pinTargets.find((candidate) => candidate.id === requestedPinId);
      part = schematicParts.find((candidate) => String(candidate.id) === String(pin?.component || ""));
    }

    if (!part && traceIndex >= 0) {
      const endpointPinIds = traces[traceIndex]
        .map((point) => String(point?.pinId || ""))
        .filter(Boolean);
      const endpointPartId = endpointPinIds
        .map((pinId) => pinTargets.find((candidate) => candidate.id === pinId)?.component)
        .find(Boolean);
      part = schematicParts.find((candidate) => String(candidate.id) === String(endpointPartId || ""));
    }

    if (traceIndex >= 0) {
      setSelectedTrace({ type: "trace", traceKind: "main", traceIndex, segmentIndex: null });
    }

    let center = null;
    if (part) {
      center = { x: Number(part.x) || 0, y: getPartGridY(part) };
      setFocusedPartId(part.id);
    } else if (traceIndex >= 0) {
      const points = getResolvedTracePoints(traces[traceIndex]).filter(
        (point) => Number.isFinite(point?.x) && Number.isFinite(point?.y),
      );
      if (points.length) {
        center = {
          x: points.reduce((sum, point) => sum + point.x, 0) / points.length,
          y: points.reduce((sum, point) => sum + point.y, 0) / points.length,
        };
      }
    }

    if (center) {
      const nextZoom = Math.max(zoom, 0.9);
      setZoom(nextZoom);
      setOffset({ x: -center.x * nextZoom, y: -center.y * nextZoom });
    }

    if (focusClearTimerRef.current) window.clearTimeout(focusClearTimerRef.current);
    focusClearTimerRef.current = window.setTimeout(() => setFocusedPartId(null), 2800);

    return () => {
      if (focusClearTimerRef.current) window.clearTimeout(focusClearTimerRef.current);
    };
  }, [focusRequest?.id]);

  // Static generated routing is expensive. Keep it independent from cursor
  // movement and active trace previews so panning and drawing do not reroute
  // the complete schematic on every pointer event.
  const staticTraceRenderPlan = useMemo(
    () => getTraceRenderPlan(),
    [
      traces,
      strapTraces,
      schematicParts,
      nanoPos,
      uploadedComponent,
      showLegacyCore,
      connectionData,
      connectionDisplayModes,
    ],
  );


  useEffect(() => {
    const nextIssues = Array.isArray(staticTraceRenderPlan.integrityIssues)
      ? staticTraceRenderPlan.integrityIssues
      : [];
    setRenderedRouteIssues((current) => (
      JSON.stringify(current) === JSON.stringify(nextIssues) ? current : nextIssues
    ));
  }, [staticTraceRenderPlan.integrityIssues]);

  useLayoutEffect(() => {
    const pending = pendingHydrationReceiptRef.current;
    if (!pending || !pendingHydrationCommitId || pending.commitId !== pendingHydrationCommitId) return;
    // A layout effect runs only after React has committed the generated parts
    // and traces to the editor tree. A second-frame callback is unnecessary and
    // can be starved by dense route rendering, producing a false 30-second
    // timeout while the schematic is already visible.
    const issues = Array.isArray(pending.initialRouteIssues)
      ? pending.initialRouteIssues
      : [];
    const structuralIssues = issues.filter((issue) =>
      issue?.severity === "structural_blockers" ||
      issue?.criticalRoute ||
      issue?.requiredRenderedRoute ||
      issue?.renderState === "critical_reroute_required"
    );
    pendingHydrationReceiptRef.current = null;
    setPendingHydrationCommitId("");
    onHydratedState?.({
      ...pending,
      renderedRouteIssues: issues,
      renderedRouteIssueCount: issues.length,
      structuralRouteIssueCount: structuralIssues.length,
    });
  }, [onHydratedState, pendingHydrationCommitId]);

  const visibleNetLegend = useMemo(() => {
    const present = new Set(
      [...traces, ...strapTraces]
        .filter((trace) => !trace?.renderAsNetLabel)
        .map((trace) => semanticNetDescriptor(trace).id),
    );
    return SCHEMATIC_NET_CATEGORIES.filter((entry) => present.has(entry.id));
  }, [traces, strapTraces]);

  const interactiveTraceRenderPlan = useMemo(() => {
    const activePoints = makeRenderedOrthogonal(getResolvedTracePoints(activeTrace));
    const activeChunks = mode === "trace" && activeTrace.length > 1 ? [activePoints] : [];
    const previewPoints = mode === "trace" && cursorPoint && activeTrace.length > 0
      ? getManualPreviewPoints()
      : [];
    return {
      activeChunks,
      previewChunks: previewPoints.length > 1 ? [previewPoints] : [],
    };
  }, [activeTrace, cursorPoint, mode, schematicParts, nanoPos, uploadedComponent, showLegacyCore]);

  const traceRenderPlan = useMemo(
    () => ({ ...staticTraceRenderPlan, ...interactiveTraceRenderPlan }),
    [staticTraceRenderPlan, interactiveTraceRenderPlan],
  );

  const updateSelectedTraceAppearance = (patch) => {
    if (!selectedTrace || selectedTrace.type !== "trace") return;
    const setter = selectedTrace.traceKind === "strap" ? setStrapTraces : setTraces;
    setter((current) => current.map((trace, index) => index === selectedTrace.traceIndex ? traceWithPatch(trace, patch) : trace));
  };

  const selectedTraceRecord = selectedTraceTarget
    ? (selectedTraceTarget.traceKind === "strap" ? strapTraces[selectedTraceTarget.traceIndex] : traces[selectedTraceTarget.traceIndex])
    : null;

  useEffect(() => {
    onNetInspectorChange?.({
      nets: allNetRecords.map((item) => {
        const descriptor = semanticNetDescriptor(item);
        return { ...item, category: descriptor.label, cssClass: descriptor.cssClass, color: descriptor.color };
      }),
      selectedTrace: selectedTraceRecord ? {
        traceKind: selectedTraceTarget.traceKind,
        traceIndex: selectedTraceTarget.traceIndex,
        netId: String(selectedTraceRecord.netId || ""),
        label: String(selectedTraceRecord.label || selectedTraceRecord.netLabel || selectedTraceRecord.netId || ""),
        netClass: String(selectedTraceRecord.netClass || "SIGNAL"),
        traceId: String(selectedTraceRecord.id || selectedTraceRecord.traceId || ""),
      } : null,
      hiddenNetIds,
      highlightedNetId,
    });
  }, [allNetRecords, selectedTraceRecord, selectedTraceTarget?.traceKind, selectedTraceTarget?.traceIndex, hiddenNetIds, highlightedNetId, onNetInspectorChange]);

  useEffect(() => {
    onNetControllerReady?.({
      renameSelectedNet,
      assignSelectedTrace: assignSelectedTraceToNet,
      createAndAssignSelectedTrace,
      highlightNet: setHighlightedNetId,
      toggleHiddenNet: (netId) => setHiddenNetIds((current) => current.includes(netId) ? current.filter((id) => id !== netId) : [...current, netId]),
    });
  }, [onNetControllerReady, selectedTraceTarget?.traceKind, selectedTraceTarget?.traceIndex, selectedNetTrace, allNetRecords, traces, strapTraces]);

  return (
    <div
      ref={canvasRef}
      className={`nano-canvas ${mode === "trace" ? "trace-mode" : ""} ${
        placingPart ? "placing-part-mode" : ""
      }`}
      data-rendered-route-issue-count={staticTraceRenderPlan.integrityIssues.length}
      data-schematic-trace-count={traces.length + strapTraces.length}
      data-rendered-route-diagnostics={import.meta.env.DEV
        ? encodeURIComponent(JSON.stringify(staticTraceRenderPlan.integrityIssues.map((issue) => ({
            code: issue.code,
            subjectId: issue.subjectId,
            traceId: issue.focus?.traceId,
            routeId: issue.focus?.routeId,
            netId: issue.focus?.netId,
          }))))
        : undefined}
      onPointerDownCapture={(e) => {
        if (placeSelectedPart(e)) return;
      }}
      onPointerMoveCapture={(e) => {
        if (updatePlacingPreview(e)) {
          e.preventDefault();
          e.stopPropagation();
          return;
        }
      }}
      onPointerDown={startPan}
      onPointerMove={movePan}
      onPointerUp={stopPan}
      onPointerCancel={stopPan}
      onContextMenu={(e) => {
        e.preventDefault();

        if (mode === "trace") {
          clearTraceClickTimer();
          if (!finishActiveTrace()) return;
          setMode("select");
          setCursorPoint(null);
          setTraceMenu(null);
          setHoveredPin(null);
          setSelectedTrace(null);
        }
      }}
    >
      {showSchematicAuthority ? (
        <div
          className={`schematic-canvas-authority ${schematicAuthority.logicalDraft ? "is-logical-draft" : schematicAuthority.working ? "is-working-physical" : "is-canonical"}`}
          role="status"
          onPointerDown={(event) => event.stopPropagation()}
        >
          {generationState?.working === true ? (
            <div className="schematic-canvas-authority-toggle" role="group" aria-label="Schematic verification view">
              <button
                type="button"
                className={artifactViewMode === "verified" ? "active" : ""}
                onClick={() => setArtifactViewMode("verified")}
              >Verified</button>
              <button
                type="button"
                className={artifactViewMode === "working" ? "active" : ""}
                onClick={() => setArtifactViewMode("working")}
              >Working candidate</button>
            </div>
          ) : null}
          <strong>{schematicAuthority.artifactLabel}</strong>
          <span>{schematicAuthority.artifactDetail}</span>
          {schematicAuthority.verificationCoverage.total > 0 ? (
            <small>{schematicAuthority.verificationCoverageText} required implementations verified · {schematicAuthority.releaseBlockerCount} release blockers</small>
          ) : null}
        </div>
      ) : null}
      <div
        className={`schematic-canvas-dock ${dockCollapsed ? "is-collapsed" : ""}`}
        style={{ right: `calc(18px + ${Math.max(0, Number(assistantInset) || 0)}px)` }}
        onPointerDown={(event) => event.stopPropagation()}
        onWheel={(event) => event.stopPropagation()}
      >
        <div className="schematic-dock-toolbar">
          <button
            type="button"
            className="schematic-dock-collapse"
            onClick={toggleDockCollapsed}
            title={dockCollapsed ? "Expand schematic controls" : "Condense schematic controls"}
            aria-label={dockCollapsed ? "Expand schematic controls" : "Condense schematic controls"}
          ><SlidersHorizontal size={15} /></button>
          <span>{Math.round(zoom * 100)}%</span>
          {!dockCollapsed ? <>
            <button type="button" onClick={() => zoomAtCanvasCenter(0.84)} title="Zoom out"><Minus size={15} /></button>
            <button type="button" onClick={() => zoomAtCanvasCenter(1.19)} title="Zoom in"><Plus size={15} /></button>
            <button type="button" onClick={resetViewport} title="Reset view"><RotateCcw size={15} /></button>
            <button type="button" className={wireKeyOpen ? "active" : ""} onClick={() => toggleDockPanel("key")}>Key</button>
            <button
              type="button"
              className={connectionDisplayOpen ? "active" : ""}
              onClick={() => toggleDockPanel("connections")}
              title="Choose labels or direct connections"
            ><Cable size={15} /></button>
            <button type="button" className={traceStyleOpen ? "active" : ""} onClick={() => toggleDockPanel("trace")} title="Trace appearance"><Palette size={15} /></button>
          </> : null}
        </div>
        {wireKeyOpen && visibleNetLegend.length ? <div className="schematic-net-legend is-docked"><strong>Wire key</strong><div>{visibleNetLegend.map((entry) => <button key={entry.id} type="button" className={`${entry.cssClass} ${highlightedNetCategory === entry.id ? "active" : ""}`} onMouseEnter={() => setHighlightedNetCategory(entry.id)} onMouseLeave={() => setHighlightedNetCategory("")} onClick={() => setHighlightedNetCategory((current) => current === entry.id ? "" : entry.id)}><i /><span>{entry.label}</span></button>)}</div></div> : null}
        {connectionDisplayOpen ? <div className="schematic-connection-display-panel">
          <div className="schematic-connection-display-heading">
            <strong>Connection display</strong>
            <span>Choose compact probes or full editable traces.</span>
          </div>
          {[{ id: "power", label: "Power & ground" }, { id: "buses", label: "Communication buses" }].map((group) => (
            <div className="schematic-connection-display-row" key={group.id}>
              <span>{group.label}</span>
              <div>
                <button type="button" className={connectionDisplayModes[group.id] === "labels" ? "active" : ""} onClick={() => setConnectionDisplayMode(group.id, "labels")}>Labels</button>
                <button type="button" className={connectionDisplayModes[group.id] === "direct" ? "active" : ""} onClick={() => setConnectionDisplayMode(group.id, "direct")}>Direct</button>
              </div>
            </div>
          ))}
          <div className="schematic-connection-display-actions">
            <button type="button" onClick={() => setAllConnectionDisplayModes("direct")}>Show all directly</button>
            <button type="button" onClick={() => setAllConnectionDisplayModes("labels")}>Use compact labels</button>
          </div>
        </div> : null}
        {traceStyleOpen ? <div className="schematic-trace-style-panel"><strong>Trace appearance</strong>{selectedTraceRecord ? <><label>Color<input type="color" value={selectedTraceRecord.displayColor || "#4f8cff"} onChange={(event) => updateSelectedTraceAppearance({ displayColor: event.target.value })} /></label><label>Line<select value={selectedTraceRecord.lineStyle || "solid"} onChange={(event) => updateSelectedTraceAppearance({ lineStyle: event.target.value })}><option value="solid">Solid</option><option value="dashed">Dashed</option><option value="dotted">Dotted</option><option value="dash-dot">Dash-dot</option></select></label><label>Width<input type="range" min="1" max="6" step="0.5" value={selectedTraceRecord.lineWidth || 2} onChange={(event) => updateSelectedTraceAppearance({ lineWidth: Number(event.target.value) })} /></label><button type="button" onClick={() => updateSelectedTraceAppearance({ displayColor: "", lineStyle: "solid", lineWidth: 2 })}>Use semantic style</button></> : <p>Select a complete trace to edit its color, line pattern, and width.</p>}</div> : null}
      </div>

      <div
        ref={worldRef}
        className="nano-world"
        style={{
          transform: `translate(${offset.x}px, ${offset.y}px) scale(${zoom})`,
        }}
      >
        <div className="nano-grid-plane" />
        {schematicDomainFrames.map((domain) => (
          <div
            key={domain.id}
            className={`schematic-domain-frame ${domain.primary ? "is-primary" : ""}`}
            style={{
              transform: `translate(${domain.x}px, ${domain.y}px)`,
              width: `${domain.width}px`,
              height: `${domain.height}px`,
            }}
            aria-hidden="true"
          >
            <span>{domain.label}</span>
          </div>
        ))}

        <svg className="nano-trace-layer">
          {strapTraces.map((trace, traceIndex) => {
            if (hiddenNetIds.includes(String(trace?.netId || ""))) return null;
            const tracePlan = traceRenderPlan.straps[traceIndex];
            if (!tracePlan || tracePlan.intentionallyHidden) return null;
            const renderedPoints = tracePlan.renderedPoints;
            const wholeSelected = isWholeTraceSelected("strap", traceIndex);

            return (
              <g key={`strap-${traceIndex}`}>
                {renderedPoints.length > 1 && (
                  <>
                    {tracePlan.lineChunks.map((chunk, chunkIndex) => (
                      <polyline
                        key={`strap-visible-${traceIndex}-${chunkIndex}`}
                        className={`nano-trace-line nano-strap-line ${semanticNetDescriptor(trace).cssClass} ${
                          (highlightedNetCategory && highlightedNetCategory !== semanticNetDescriptor(trace).id) || (highlightedNetId && highlightedNetId !== String(trace.netId || "")) ? "nano-net-dimmed" : ""
                        } ${traceTouchesVerificationBlocker(trace) ? "nano-trace-verification-masked" : ""} ${wholeSelected ? "nano-trace-selected" : ""}`}
                        points={svgPointsFrom(chunk)}
                        data-trace-id={trace.id || trace.traceId || `strap-${traceIndex}`}
                        data-route-id={trace.routeId || `route_${trace.id || trace.traceId || `strap-${traceIndex}`}`}
                        data-segment-id={`${trace.routeId || `route_${trace.id || trace.traceId || `strap-${traceIndex}`}`}:chunk:${chunkIndex}`}
                        data-net-id={trace.netId || ""}
                        data-route-validation="valid"
                        style={traceInlineStyle(trace)}
                        onPointerDown={(e) => {
                          e.stopPropagation();

                          if (mode === "trace") {
                            addTracePoint(e);
                            return;
                          }

                          selectWholeTrace(e, "strap", traceIndex);
                        }}
                        onContextMenu={(e) => openTraceMenu(e, "strap", traceIndex)}
                      />
                    ))}

                    {(wholeSelected ? renderedPoints.slice(0, -1) : []).map((point, segmentIndex) => {
                      const nextPoint = renderedPoints[segmentIndex + 1];
                      const segmentSelected = isTraceSegmentSelected(
                        "strap",
                        traceIndex,
                        segmentIndex
                      );

                      return (
                        <g key={`strap-segment-${segmentIndex}`}>
                          <polyline
                            className="nano-trace-segment-hit"
                            points={svgPointsFrom([point, nextPoint])}
                            onPointerDown={(e) => {
                              e.stopPropagation();

                              if (mode === "trace") {
                                addTracePoint(e);
                                return;
                              }

                              if (segmentSelected) {
                                startSegmentDrag(e, "strap", traceIndex, segmentIndex);
                              }
                            }}
                            onClick={(e) => {
                              if (segmentSelected) {
                                e.stopPropagation();
                                return;
                              }

                              scheduleWholeTraceSelect(e, "strap", traceIndex);
                            }}
                            onDoubleClick={(e) =>
                              handleSegmentDoubleClick(e, "strap", traceIndex, segmentIndex)
                            }
                            onContextMenu={(e) => {
                              if (segmentSelected) {
                                openTraceMenu(e, "strap", traceIndex, segmentIndex);
                              } else {
                                openTraceMenu(e, "strap", traceIndex);
                              }
                            }}
                          />

                          {segmentSelected &&
                            (tracePlan.segmentChunksByIndex[segmentIndex] || []).map((chunk, chunkIndex) => (
                              <polyline
                                key={`strap-segment-selected-${segmentIndex}-${chunkIndex}`}
                                className="nano-trace-segment-selected"
                                points={svgPointsFrom(chunk)}
                                pointerEvents="none"
                              />
                            ))}
                        </g>
                      );
                    })}
                  </>
                )}

                {(trace.manual || wholeSelected ? renderedPoints : []).map(
                  (p, pointIndex) => (
                    <circle
                      key={pointIndex}
                      className={`nano-trace-point nano-strap-point ${
                        wholeSelected ? "nano-trace-selected-point" : ""
                      }`}
                      cx={p.x + 5000}
                      cy={p.y + 5000}
                      r={trace.manual ? 3 : 2.5}
                      onPointerDown={(e) =>
                        handleTraceEndpointPointerDown(e, p, "strap", traceIndex)
                      }
                      onContextMenu={(e) => openTraceMenu(e, "strap", traceIndex)}
                    />
                  )
                )}
              </g>
            );
          })}
          {traces.map((trace, traceIndex) => {
            if (hiddenNetIds.includes(String(trace?.netId || ""))) return null;
            const tracePlan = traceRenderPlan.main[traceIndex];
            if (!tracePlan || tracePlan.intentionallyHidden) return null;
            const traceView = tracePlan.traceView;
            const renderedPoints = tracePlan.renderedPoints;
            const wholeSelected = isWholeTraceSelected("main", traceIndex);

            return (
              <g key={traceIndex}>
                {renderedPoints.length > 1 && (
                  <>
                    {tracePlan.lineChunks.map((chunk, chunkIndex) => (
                      <polyline
                        key={`visible-${traceIndex}-${chunkIndex}`}
                        className={`nano-trace-line ${semanticNetDescriptor(trace).cssClass} ${
                          (highlightedNetCategory && highlightedNetCategory !== semanticNetDescriptor(trace).id) || (highlightedNetId && highlightedNetId !== String(trace.netId || "")) ? "nano-net-dimmed" : ""
                        } ${traceTouchesVerificationBlocker(trace) ? "nano-trace-verification-masked" : ""} ${
                          trace.wirelessLink || trace.nonConductiveRelationship
                            ? "nano-wireless-link"
                            : ""
                        } ${trace.directNetLabelStub ? "nano-net-label-stub" : ""} ${wholeSelected ? "nano-trace-selected" : ""}`}
                        points={svgPointsFrom(chunk)}
                        data-trace-id={trace.id || trace.traceId || `trace-${traceIndex}`}
                        data-route-id={trace.routeId || `route_${trace.id || trace.traceId || `trace-${traceIndex}`}`}
                        data-segment-id={`${trace.routeId || `route_${trace.id || trace.traceId || `trace-${traceIndex}`}`}:chunk:${chunkIndex}`}
                        data-net-id={trace.netId || ""}
                        data-route-validation="valid"
                        style={traceInlineStyle(trace)}
                        onPointerDown={(e) => {
                          e.stopPropagation();

                          if (mode === "trace") {
                            addTracePoint(e);
                            return;
                          }

                          startTraceDrag(e, "saved", traceIndex, "main");
                        }}
                        onContextMenu={(e) => openTraceMenu(e, "main", traceIndex)}
                      />
                    ))}

                    {(wholeSelected ? renderedPoints.slice(0, -1) : []).map((point, segmentIndex) => {
                      const nextPoint = renderedPoints[segmentIndex + 1];
                      const segmentSelected = isTraceSegmentSelected(
                        "main",
                        traceIndex,
                        segmentIndex
                      );

                      return (
                        <g key={`trace-segment-${traceIndex}-${segmentIndex}`}>
                          <polyline
                            className="nano-trace-segment-hit"
                            points={svgPointsFrom([point, nextPoint])}
                            onPointerDown={(e) => {
                              e.stopPropagation();

                              if (mode === "trace") {
                                addTracePoint(e);
                                return;
                              }

                              if (segmentSelected) {
                                startSegmentDrag(e, "main", traceIndex, segmentIndex);
                              }
                            }}
                            onClick={(e) => {
                              if (segmentSelected) {
                                e.stopPropagation();
                                return;
                              }

                              scheduleWholeTraceSelect(e, "main", traceIndex);
                            }}
                            onDoubleClick={(e) =>
                              handleSegmentDoubleClick(e, "main", traceIndex, segmentIndex)
                            }
                            onContextMenu={(e) => {
                              if (segmentSelected) {
                                openTraceMenu(e, "main", traceIndex, segmentIndex);
                              } else {
                                openTraceMenu(e, "main", traceIndex);
                              }
                            }}
                          />

                          {segmentSelected &&
                            (tracePlan.segmentChunksByIndex[segmentIndex] || []).map((chunk, chunkIndex) => (
                              <polyline
                                key={`segment-selected-${segmentIndex}-${chunkIndex}`}
                                className="nano-trace-segment-selected"
                                points={svgPointsFrom(chunk)}
                                pointerEvents="none"
                              />
                            ))}
                        </g>
                      );
                    })}
                  </>
                )}

                {(trace.manual || wholeSelected ? getTraceHandlePointsFromPlan(trace, traceIndex, tracePlan) : []).map((p, pointIndex) => (
                  <circle
                    key={pointIndex}
                    className={`nano-trace-point ${
                      wholeSelected ? "nano-trace-selected-point" : ""
                    }`}
                    cx={p.x + 5000}
                    cy={p.y + 5000}
                    r={trace.manual ? 4 : 3}
                    onPointerDown={(e) =>
                      handleTraceEndpointPointerDown(e, p, "main", traceIndex)
                    }
                    onContextMenu={(e) => openTraceMenu(e, "main", traceIndex)}
                  />
                ))}
              </g>
            );
          })}

          {mode === "trace" &&
            activeTrace.length > 1 &&
            traceRenderPlan.activeChunks.map((chunk, chunkIndex) => (
              <polyline
                key={`active-trace-${chunkIndex}`}
                className="nano-trace-line"
                points={svgPointsFrom(chunk)}
                onPointerDown={(e) => startTraceDrag(e, "active")}
                onContextMenu={openTraceMenu}
              />
            ))}

          {mode === "trace" && makeRenderedOrthogonal(getResolvedTracePoints(activeTrace)).map((p, index) => (
            <circle
              key={index}
              className="nano-trace-point"
              cx={p.x + 5000}
              cy={p.y + 5000}
              r="4"
              onPointerDown={(e) => startTraceDrag(e, "active")}
              onContextMenu={openTraceMenu}
            />
          ))}

          {mode === "trace" &&
            cursorPoint &&
            activeTrace.length > 0 &&
            traceRenderPlan.previewChunks.map((chunk, chunkIndex) => (
              <polyline
                key={`manual-preview-${chunkIndex}`}
                points={svgPointsFrom(chunk)}
                fill="none"
                stroke="rgba(37, 99, 235, 0.5)"
                strokeWidth="4"
                strokeLinecap="round"
                strokeLinejoin="round"
                pointerEvents="none"
              />
            ))}

          {mode === "trace" && hoveredPin && (
            <circle
              cx={hoveredPin.x + 5000}
              cy={hoveredPin.y + 5000}
              r="7"
              fill="rgba(37, 99, 235, 0.5)"
              pointerEvents="none"
            />
          )}

          {mode === "trace" && cursorPoint && (
            <>
              <circle
                cx={cursorPoint.x + 5000}
                cy={cursorPoint.y + 5000}
                r="5"
                fill="rgba(37, 99, 235, 0.5)"
                pointerEvents="none"
              />

              <circle
                cx={cursorPoint.x + 5000}
                cy={cursorPoint.y + 5000}
                r="11"
                fill="transparent"
                pointerEvents="none"
              />
            </>
          )}
          <g className="nano-trace-dot-overlay" pointerEvents="none">
            {strapTraces.flatMap((trace, strapIndex) => {
              const routeIndex = traces.length + strapIndex;
              const renderedPoints = getRenderedTracePoints(trace, routeIndex);
              const dots = trace.manual ? renderedPoints : getResolvedTracePoints(trace);

              return dots
                .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y))
                .map((p, dotIndex) => (
                  <circle
                    key={`strap-dot-${strapIndex}-${dotIndex}`}
                    className="nano-trace-overlay-dot"
                    cx={p.x + 5000}
                    cy={p.y + 5000}
                    r="5"
                  />
                ));
            })}

            {traces.flatMap((trace, traceIndex) =>
              getTraceDotPointsFromView(
                trace,
                traceIndex,
                traceRenderPlan.main[traceIndex]
              ).map((p) => (
                <circle
                  key={`main-${p.key}`}
                  className={
                    p.isJunction
                      ? "nano-trace-overlay-dot nano-trace-junction-dot"
                      : "nano-trace-overlay-dot"
                  }
                  cx={p.x + 5000}
                  cy={p.y + 5000}
                  r={p.isJunction ? 5.5 : 5}
                />
              ))
            )}
          </g>
        </svg>

        {showLegacyCore ? (
          <section
            className="nano-symbol"
            style={{
              transformOrigin: "0 0",
              transform: `translate(${nanoLayout.left}px, ${nanoLayout.top}px) scale(${nanoLayout.scale})`,
            }}
            onPointerDown={(e) => startComponentDrag(e, "nano")}
            onPointerMove={moveComponentDrag}
            onPointerUp={stopComponentDrag}
            onPointerCancel={stopComponentDrag}
          >
            <ArduinoNanoSymbol />
          </section>
        ) : null}

        {showLegacyCore && uploadedComponent?.pins?.length > 0 && (
          <section
            className="nano-symbol"
            style={{
              width: `${sensorLayout.metrics.viewW}px`,
              height: `${sensorLayout.metrics.viewH}px`,
              transformOrigin: "0 0",
              transform: `translate(${sensorLayout.left}px, ${sensorLayout.top}px) scale(${sensorLayout.scale})`,
            }}
            onPointerDown={(e) => startComponentDrag(e, "sensor")}
            onPointerMove={moveComponentDrag}
            onPointerUp={stopComponentDrag}
            onPointerCancel={stopComponentDrag}
          >
            <DatasheetSymbol component={uploadedComponent} />
          </section>
        )}
        {schematicParts.filter((part) => (
          !(part?.visualOnly && part?.generatedNetLabel) ||
          shouldShowGeneratedNetLabel(part, connectionDisplayModes)
        )).map((part) => {
          const projection = verificationProjectionByPartId.get(String(part.id)) || { part, masked: false };
          const displayPart = verificationProjectionActive ? projection.part : part;
          const masked = verificationProjectionActive && projection.masked === true;
          return (
            <section
              key={part.id}
              className={`schematic-part schematic-part-${part.type} ${focusedPartId === part.id ? "is-focused-issue" : ""} ${masked ? "is-verification-masked" : ""}`}
              style={getSchematicPartStyle(part)}
              onPointerDown={(e) => {
                e.stopPropagation();

                if (mode === "trace") {
                  addTracePointFromPoint(getNearestPartPinFromEvent(e, part.id));
                  return;
                }

                startComponentDrag(e, `part:${part.id}`);
              }}
              onPointerMove={moveComponentDrag}
              onPointerUp={stopComponentDrag}
              onPointerCancel={stopComponentDrag}
              onContextMenu={(e) => openPartMenu(e, part.id)}
            >
              {masked ? <span className="schematic-part-verification-badge">UNVERIFIED</span> : null}
              <SchematicPart part={displayPart} />
            </section>
          );
        })}
        {makePlacementPreviewPart() && (
          <section
            className={`schematic-part schematic-part-${makePlacementPreviewPart().type} placement-preview-part`}
            style={getSchematicPartStyle(makePlacementPreviewPart())}
          >
            <SchematicPart part={makePlacementPreviewPart()} />
          </section>
        )}
      </div>

      {title ? <div className="schematic-canvas-title">{title}</div> : null}
      {!showLegacyCore && schematicParts.length === 0 && !generationActive ? (
        <div className="schematic-canvas-empty">
          <strong>No schematic yet</strong>
          <p>Use the schematic agent or convert an architecture to place and wire the design automatically.</p>
        </div>
      ) : null}

      <div className="nano-toolbar" onPointerDown={(e) => e.stopPropagation()}>
        <button
          className={mode === "select" ? "active" : ""}
          onClick={() => {
            clearTraceClickTimer();
            if (!finishActiveTrace()) return;
            setMode("select");
            setCursorPoint(null);
            setHoveredPin(null);
            setTraceMenu(null);
          }}
        >
          Select
        </button>

        <button
          className={mode === "trace" ? "active" : ""}
          onClick={() => {
            clearTraceClickTimer();
            setSelectedTrace(null);
            if (mode === "trace" && activeTrace.length && !finishActiveTrace()) return;
            setCursorPoint(null);
            setHoveredPin(null);
            setTraceMenu(null);
            setTraceDraftNotice("");
            setMode("trace");
          }}
        >
          Trace
        </button>

        {traceDraftNotice ? <span className="nano-trace-draft-notice" role="status">{traceDraftNotice}</span> : null}

        <button onClick={generateWiring} disabled={isGenerating}>
          {isGenerating ? "Generating..." : "Generate Wiring"}
        </button>
      </div>

      <input
        ref={blankIcUploadInputRef}
        type="file"
        accept="application/pdf,.pdf"
        style={{
          position: "fixed",
          left: "-9999px",
          top: "-9999px",
          width: "1px",
          height: "1px",
          opacity: 0,
          pointerEvents: "none",
        }}
        onChange={handleBlankIcUploadChange}
      />

      {traceMenu && (
        <div
          className="nano-context-menu"
          style={{
            left: traceMenu.x,
            top: traceMenu.y,
          }}
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
        >
          {traceMenu.type === "part" &&
            ["blank_ic", "datasheet_placeholder", "datasheet_ic"].includes(getContextPart()?.type) && (
              <button
                type="button"
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  triggerBlankIcUpload(traceMenu.partId);
                }}
              >
                Upload Schematic
              </button>
            )}

          {traceMenu.type === "part" && getContextPart()?.type === "blank_connector" && (
            <button
              type="button"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                renameSchematicPart(traceMenu.partId);
              }}
            >
              Rename Connector
            </button>
          )}

          {traceMenu.type === "part" &&
            getContextPart()?.type === "datasheet_ic" && (
              <button
                type="button"
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  generateWiringForPart(traceMenu.partId);
                }}
              >
                Generate Wiring
              </button>
            )}


          <button
            type="button"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              handleContextDelete();
            }}
          >
            {getContextDeleteLabel()}
          </button>
        </div>
      )}

    </div>
  );
}
