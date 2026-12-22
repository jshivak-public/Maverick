import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { computeAnchoredPopoverPosition } from "./schematic/popoverPosition.js";
import {
  ArrowUp,
  Bot,
  Box,
  Blocks,
  Check,
  CircuitBoard,
  Cpu,
  Code2,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Grid3X3,
  Hand,
  History,
  FolderKanban,
  Focus,
  FileCode2,
  ExternalLink,
  GitBranch,
  Package,
  ListChecks,
  LoaderCircle,
  Maximize2,
  Menu,
  MessageSquareText,
  MousePointer2,
  Network,
  Plus,
  RotateCcw,
  Ruler,
  ScanLine,
  Search,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Tag,
  UserRound,
  Wrench,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import ArduinoNanoPage from "./ArduinoNanoPage";
import ArchitectureAssistant from "./ArchitectureAssistant";
import ArchitectureLanes from "./ArchitectureLanes";
import IssueFoldersPanel from "./IssueFoldersPanel";
import WorkspaceBuildOrderPanel from "./BuildOrderPanel";
import SchematicNetsPanel from "./SchematicNetsPanel";
import PCBReadinessPanel from "./schematic/PCBReadinessPanel.jsx";
import MaverickChat from "./MaverickChat";
import MaverickMark from "./MaverickMark";
import VirtualPrototype, { PrototypeInspector, PrototypeOverviewPanel } from "./VirtualPrototype.jsx";
import VirtualPrototypeAssistant from "./VirtualPrototypeAssistant.jsx";
import CadWorkspacePanel from "./CadWorkspacePanel.jsx";
import SoftwareWorkspace from "./SoftwareWorkspace.jsx";
import { normalizeSoftwareWorkspace, softwareWorkspaceHasContent } from "./softwareWorkspace.js";
import { runArtifactGenerationExclusive } from "./artifactGenerationCoordinator.js";
import { buildArtifactManifest, stampGeneratedArtifact } from "./artifactRevision.js";
import AgentComposer from "./AgentComposer";
import UnifiedProjectNavigation from "./UnifiedProjectNavigation.jsx";
import UnifiedProjectWorkspace from "./UnifiedProjectWorkspace.jsx";
import ProjectLibraryWorkspace from "./ProjectLibraryWorkspace.jsx";
import ArtifactGenerationGate from "./ArtifactGenerationGate.jsx";
import { deriveWorkspaceShellTransition, isEngineeringEditorView } from "./workspaceShellTransition.js";
import { mergeExtractedRequirements } from "./chatRequirementExtraction.js";
import {
  ConfirmDialog,
  ItemActionsMenu,
  TextInputDialog,
  WorkspaceAccount,
  WorkspaceSectionBadge,
} from "./WorkspaceChrome";
import { apiFetch, apiUrl } from "./apiConfig";
import {
  createWorkspace,
  formatWorkspaceUpdatedAt,
  hasMeaningfulConnectionProgress,
  hasMeaningfulWorkspaceProgress,
  loadActiveWorkspaceId,
  loadWorkspaces,
  makeWorkspaceId,
  mergeArchitectureSnapshot,
  normalizeChangeWorkflowMemory,
  saveActiveWorkspaceId,
  saveWorkspaces,
  renameLinkedWorkspaceGroup,
  stripFileReferences,
  workspaceSummary,
} from "./workspacePersistence";
import { summarizeProjectWorkspace } from "./projectWorkspace.js";
import { summarizeChangeSynchronization } from "./projectWorkflow.js";
import {
  architectureToCanvas,
  normalizeEdge,
  summarizeArchitectureValidation,
} from "./architectureUtils";
import {
  affectedSystemPatchNodeIds,
  mergePatchedCanvasNodes,
} from "./systemPatch";
import {
  hasUsefulSystemMap,
  defaultArchitectureViewMode,
  layoutSystemMap,
  normalizeSystemMap,
  resolveCanonicalComponentId,
  systemMapNodesForFit,
} from "./systemMap.js";
import {
  defaultPrototypeViewState,
  fittedPrototypeCamera,
  mergePrototypeWithOverrides,
  normalizeVirtualPrototype,
  prototypeSceneProfile,
} from "./virtualPrototype.js";
import {
  EMPTY_AUDITOR_STATE,
  architectureForAudit,
  auditorStateFromResponse,
  auditorStateFromReviewResult,
  nextSchematicSyncState,
  normalizeAuditorState,
  operationForDismissal,
  operationForPhysicalTest,
  toggleAuditorOperationSelection,
} from "./auditor.js";
import {
  architectureAllowsDraftGeneration,
  architectureAllowsDownstreamGeneration,
  architectureHasUsableGraph,
  architectureStructuralBlockers,
  markArchitectureWorking,
} from "./architectureResponsePolicy.js";
import {
  getArchitectureNodeDimensions,
  layoutArchitectureGraph,
  pointsToRoundedPath,
  routeArchitectureEdges,
} from "./architectureLayout";
import {
  classifyConnection,
  connectionClassLabel,
  connectionVisual,
} from "./architectureVisuals";
import {
  applySchematicSupportRequirements,
  aiSchematicPlanToState,
  schematicExternalStateRevision,
  schematicStateHasGeneratedContent,
  schematicValidationFingerprint,
  serializeSchematicState,
  compactSchematicStateForApi,
} from "./schematic/architectureToSchematic.js";
import { buildArchitectureSchematicPrompt } from "./schematic/schematicPrompt.js";
import {
  canonicalSchematicStateFromConnections,
  downstreamCanonicalSchematic,
  isCanonicalSchematicState,
  normalizeSchematicGenerationProgress,
  normalizeSchematicGenerationStatus,
  normalizeSchematicRootBlockers,
  stampCanonicalSchematic,
  stampWorkingSchematicCandidate,
} from "./schematic/generationState.js";
import { buildPcbReadinessReport, pcbReadinessIssuePrompt } from "./schematic/pcbReadiness.js";
import { compactArchitectureForSchematicRequest } from "./schematic/schematicPayload.js";
import {
  mergeSchematicValidationSummaries,
  requestSchematicValidation,
  schematicValidationUnavailable,
} from "./schematic/schematicValidation.js";
import {
  applySemanticEvidencePatch,
  materialEvidenceFingerprint,
  mergeEvidenceBomSections,
  mergeEvidenceMaterials,
  structuralBlockerCount,
} from "./schematic/evidenceReview.js";
import { classifyRepairScope } from "./schematic/repairScope.js";
import {
  EMPTY_SCHEMATIC_AUDITOR_STATE,
  normalizeSchematicAuditorState,
  schematicAuditorStateFromResponse,
  currentSchematicReviewIssues,
  schematicGenerationIssues,
  schematicStructuralBlockerCount,
  toggleSchematicAuditorOperation,
} from "./schematic/schematicAuditor.js";
import {
  compactSchematicPatchHistory,
  normalizeSchematicPatchHistory,
  schematicPatchHighlightRequest,
} from "./schematic/schematicPatch.js";
import {
  initialGenerationSupportRequirements,
  inspectSchematicHydrationReceipt,
  mergeGeneratedSchematicWithProtectedEdits,
  mergeSchematicStateManualPositions,
  schematicEditorEmissionMatchesGeneration,
} from "./schematic/editorState.js";
import "./ArduinoNanoPage.css";

const INITIAL_NODES = [];

const INITIAL_EDGES = [];

export function buildCanonicalSoftwareGenerationRequest(architecture = {}) {
  const title = String(architecture?.title || architecture?.summary || "the active project").trim();
  return [
    `Generate the complete project software required by ${title} from the current canonical system model.`,
    "Create only firmware, onboard services, configuration, diagnostics, tests, and documentation justified by represented controllers, compute modules, interfaces, requirements, decisions, and verification obligations.",
    "Choose each target, framework, protocol, and file structure from the canonical architecture rather than from a generic template.",
    "Implement fail-closed startup and safety behavior wherever the system model requires it, and preserve the represented control authority and communication topology.",
    "Do not invent pins, buses, voltage or current limits, timing thresholds, hardware capabilities, third-party APIs, or completed verification. Keep unresolved hardware mappings as explicit TODOs and blocking verification items.",
    "Return a coherent buildable workspace with complete source files, a concise README, requirement and interface traceability, and locally checkable preflight validation.",
  ].join(" ");
}

export function buildArtifactSynchronizationRequest({ artifactId, architecture = {}, latestChange = null, reason = "" } = {}) {
  const revision = Number(
    latestChange?.design_revision_after
      || architecture?.architecture_revision
      || architecture?.revision
      || 1,
  ) || 1;
  const history = latestChange?.history_record && typeof latestChange.history_record === "object"
    ? latestChange.history_record
    : {};
  const changeSummary = String(
    history.user_request
      || history.intent_summary
      || latestChange?.intent_summary
      || latestChange?.message
      || `the approved architecture changes in revision ${revision}`,
  ).replace(/\s+/g, " ").trim();
  const artifact = String(artifactId || "artifact").toLowerCase();
  const common = [
    `Synchronize the ${artifact.replaceAll("_", " ")} to canonical architecture revision ${revision}.`,
    `Apply the already-approved project change: ${changeSummary}`,
    reason ? `The synchronization queue reports: ${String(reason).replace(/\s+/g, " ").trim()}` : "",
    "Treat the current canonical architecture as authoritative. Preserve unrelated, still-valid work and user-authored edits; change only what the approved revision requires.",
    "Do not ask the user to restate the change and do not create a second architecture proposal for facts already present in the canonical model.",
  ].filter(Boolean);

  if (artifact === "virtual_prototype") {
    return [
      ...common,
      "Patch or generate the Virtual Prototype so its parts, dimensions, constraints, mounting, clearances, mass properties, and center-of-gravity estimate reflect the current architecture.",
      "Add, remove, resize, or reposition only the physical items affected by the approved change. Preserve valid unaffected placements and traceability IDs wherever possible.",
      "Re-run physical overlap, support, propeller or motion-envelope, service-access, battery-retention, lead-routing, mass, and center-of-gravity checks before committing the updated artifact.",
      "Return the best safe committed prototype. Keep measurements or test-dependent claims unresolved when evidence is unavailable.",
    ].join(" ");
  }
  if (artifact === "schematic") {
    return [
      ...common,
      "Regenerate the editable schematic from the current architecture while preserving protected manual placement where component identity is unchanged.",
      "Update only affected parts, nets, ratings, interfaces, support circuitry, and architecture traceability, then run deterministic schematic validation before committing.",
    ].join(" ");
  }
  if (artifact === "software_workspace") {
    return [
      ...common,
      buildCanonicalSoftwareGenerationRequest(architecture),
      "Update the existing firmware workspace rather than producing a disconnected project. Preserve valid files and edits where their hardware and interface contracts remain unchanged.",
    ].join(" ");
  }
  return common.join(" ");
}

const EMPTY_SCHEMATIC_EVIDENCE = {
  status: "idle",
  jobId: "",
  fingerprint: "",
  counts: null,
  error: "",
  resolvedAt: "",
  reviewMessage: "",
  reviewIssues: [],
  chatMessages: [],
  pendingProposal: null,
  attachments: [],
  progressEvents: [],
  busyStartedAt: null,
};

function appendEvidenceIssues(summary, rawIssues) {
  const issues = Array.isArray(rawIssues) ? rawIssues : [];
  if (!issues.length) return summary;
  const base = summary && typeof summary === "object" ? summary : { issues: [], counts: {} };
  const normalized = issues.map((issue, index) => ({
    ...issue,
    id: String(issue?.id || `EVIDENCE.REVIEW:${index + 1}`),
    code: String(issue?.code || "EVIDENCE.REVIEW"),
    severity: String(issue?.severity || "verification"),
    subjectId: String(issue?.subjectId || issue?.subject_id || "schematic"),
    subjectType: String(issue?.subjectType || issue?.subject_type || "schematic"),
    message: String(issue?.message || "Review this evidence-backed schematic item."),
    source: "evidence",
  }));
  const merged = [...(Array.isArray(base.issues) ? base.issues : [])];
  const seen = new Set(merged.map((issue) => `${issue.code}:${issue.subjectId}:${issue.message}`));
  normalized.forEach((issue) => {
    const key = `${issue.code}:${issue.subjectId}:${issue.message}`;
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(issue);
    }
  });
  const counts = {
    structural_blockers: merged.filter((issue) => issue.severity === "structural_blockers").length,
    verification: merged.filter((issue) => issue.severity === "verification").length,
    advisory: merged.filter((issue) => issue.severity === "advisory").length,
    information: merged.filter((issue) => issue.severity === "information").length,
  };
  return {
    ...base,
    status: counts.structural_blockers
      ? "needs_structural_fix"
      : counts.verification
        ? "needs_verification"
        : "structurally_complete",
    counts,
    issues: merged,
  };
}

function humanizeAuditorIssue(issue = {}) {
  const message = String(issue?.message || "").trim();
  const rule = String(issue?.rule_id || issue?.code || "").trim();
  if (/unresolved bom choice|bom selection verification/i.test(message) || rule === "BOM.UNRESOLVED_CHOICE") {
    return "the unresolved BOM selection";
  }
  if (message) {
    const sentence = message.split(/(?<=[.!?])\s+/)[0].replace(/[.!?]+$/, "");
    if (sentence && sentence.length <= 140) return sentence;
  }
  if (rule && !/^service_validation_/i.test(rule)) {
    return rule.replace(/[._-]+/g, " ").toLowerCase();
  }
  return "the selected architecture blocker";
}

const NODE_TYPES = ["MCU", "Sensor", "Display", "Power"];

const makeLibraryPins = (labels) =>
  labels.map((label, index) => {
    const normalized = label.toUpperCase();

    return {
      number: String(index + 1),
      label,
      function: label,
      electrical_type: normalized.includes("GND")
        ? "ground"
        : normalized.includes("VIN") ||
          normalized.includes("VBUS") ||
          normalized.includes("3V3") ||
          normalized.includes("5V")
        ? "power"
        : normalized.includes("RESET") || normalized === "EN"
        ? "input"
        : "bidirectional",
    };
  });

const ARDUINO_NANO_LIBRARY_PINS = makeLibraryPins([
  "D1/TX",
  "D0/RX",
  "RESET",
  "GND",
  "D2",
  "D3",
  "D4",
  "D5",
  "D6",
  "D7",
  "D8",
  "D9",
  "D10",
  "D11",
  "D12",
  "VIN",
  "GND",
  "RESET",
  "+5V",
  "A7",
  "A6",
  "A5/SCL",
  "A4/SDA",
  "A3",
  "A2",
  "A1",
  "A0",
  "AREF",
  "3V3",
  "D13",
]);

const EDGE_LEGEND_ORDER = [
  "unknown",
  "positive_power",
  "ground",
  "uart",
  "digital_control",
  "wireless",
  "mechanical",
  "structural",
  "i2c",
  "spi",
  "differential",
  "analog",
  "fluid",
  "high_voltage_power",
];

const ESP32_LIBRARY_PINS = makeLibraryPins([
  "EN",
  "VP/GPIO36",
  "VN/GPIO39",
  "GPIO34",
  "GPIO35",
  "GPIO32",
  "GPIO33",
  "GPIO25",
  "GPIO26",
  "GPIO27",
  "GPIO14",
  "GPIO12",
  "GND",
  "GPIO13",
  "GPIO2",
  "VIN",
  "GND",
  "GPIO23",
  "GPIO22/SCL",
  "TX0/GPIO1",
  "RX0/GPIO3",
  "GPIO21/SDA",
  "GND",
  "GPIO19",
  "GPIO18",
  "GPIO5",
  "GPIO17",
  "GPIO16",
  "GPIO4",
  "GPIO15",
]);

const CONNECTION_PART_LIBRARY = [
  {
    title: "Core Components",
    items: [
      { type: "resistor", label: "10k", name: "Resistor", icon: "R" },
      { type: "capacitor", label: "0.1uF", name: "Capacitor", icon: "C" },
      { type: "inductor", label: "L", name: "Inductor", icon: "L" },
      { type: "potentiometer", label: "10k", name: "Potentiometer", icon: "POT" },
      { type: "led", label: "LED", name: "LED", icon: "LED" },
      { type: "pushbutton", label: "SW", name: "Push Button", icon: "BTN" },
      { type: "switch", label: "SW", name: "Switch", icon: "SW" },
    ],
  },
  {
    title: "Microcontrollers",
    items: [
      {
        type: "datasheet_ic",
        label: "Nano",
        name: "Arduino Nano",
        icon: "Nano",
        ref: "U?",
        pinCount: ARDUINO_NANO_LIBRARY_PINS.length,
        protocols: ["UART", "I2C", "SPI"],
        pins: ARDUINO_NANO_LIBRARY_PINS,
      },
      {
        type: "datasheet_ic",
        label: "ESP32",
        name: "ESP32 DevKit",
        icon: "ESP32",
        ref: "U?",
        pinCount: ESP32_LIBRARY_PINS.length,
        protocols: ["UART", "I2C", "SPI", "Wi-Fi", "Bluetooth"],
        pins: ESP32_LIBRARY_PINS,
      },
    ],
  },
  {
    title: "Connectors",
    items: [
      { type: "connector", label: "J?", name: "2 Pin Connector", icon: "J2", pinCount: 2 },
      { type: "connector", label: "J?", name: "3 Pin Connector", icon: "J3", pinCount: 3 },
      { type: "connector", label: "J?", name: "4 Pin Connector", icon: "J4", pinCount: 4 },
      { type: "blank_connector", label: "J?", name: "Blank Connector", icon: "J?", pinCount: 4 },
    ],
  },
  {
    title: "ICs",
    items: [
      { type: "blank_ic", label: "U?", name: "Blank IC", pinCount: 8 },
      { type: "datasheet_placeholder", label: "Upload Datasheet", name: "Upload Datasheet", pinCount: 0 },
    ],
  },
  {
    title: "Power",
    items: [
      { type: "vcc", label: "3V3", name: "3.3V Rail", icon: "3V3" },
      { type: "vcc", label: "5V", name: "5V Rail", icon: "5V" },
      { type: "vcc", label: "VIN", name: "VIN Rail", icon: "VIN" },
      { type: "gnd", label: "GND", name: "Ground", icon: "GND" },
    ],
  },
];

const GRID_SIZE = 32;
const SIDEBAR_WIDTH_KEY = "maverick.workspace.sidebarWidth.v1";
const BOM_PANE_HEIGHT_KEY = "maverick.workspace.bomPaneHeight.v1";
const ASSISTANT_WIDTH_KEY = "maverick.workspace.assistantWidth.v1";
const ARCH_CONTROLS_COLLAPSED_KEY = "maverick.workspace.archControlsCollapsed.v1";
const NODE_WIDTH = 220;
const NODE_HEIGHT = 100;
const ARCH_NODE_WIDTH = 260;
const ARCH_NODE_HEIGHT = 130;
const ARCH_NODE_PORT_PADDING = 22;

function getNodeDimensions(node) {
  if (Number.isFinite(Number(node?.width)) && Number.isFinite(Number(node?.height))) {
    return { width: Number(node.width), height: Number(node.height) };
  }
  if (node.overview) {
    return getArchitectureNodeDimensions(node);
  }
  return { width: NODE_WIDTH, height: NODE_HEIGHT };
}

const NANO_LEFT_PINS = [
  ["1", "D1/TX"],
  ["2", "D0/RX"],
  ["3", "RESET"],
  ["4", "GND"],
  ["5", "D2"],
  ["6", "D3"],
  ["7", "D4"],
  ["8", "D5"],
  ["9", "D6"],
  ["10", "D7"],
  ["11", "D8"],
  ["12", "D9"],
  ["13", "D10"],
  ["14", "D11"],
  ["15", "D12"],
];

const NANO_RIGHT_PINS = [
  ["30", "VIN"],
  ["29", "GND"],
  ["28", "RESET"],
  ["27", "+5V"],
  ["26", "A7"],
  ["25", "A6"],
  ["24", "A5"],
  ["23", "A4"],
  ["22", "A3"],
  ["21", "A2"],
  ["20", "A1"],
  ["19", "A0"],
  ["18", "AREF"],
  ["17", "3V3"],
  ["16", "D13"],
];

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function getViewportCenter(viewport) {
  const rect = viewport.getBoundingClientRect();
  return { x: rect.width / 2, y: rect.height / 2 };
}

function screenToWorld(localPoint, viewport, zoom, offset) {
  const center = getViewportCenter(viewport);
  return {
    x: (localPoint.x - center.x - offset.x) / zoom,
    y: (localPoint.y - center.y - offset.y) / zoom,
  };
}

function parsePinList(text) {
  return text
    .split(/[,;\n]+/)
    .map((pin) => pin.trim())
    .filter(Boolean);
}

function createNodeId() {
  return `node-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function HardwareNode({ node, selected, highlighted, detailMode = "macro", onPointerDown, onSelect }) {
  const { width, height } = getNodeDimensions(node);

  if (node.overview) {
    return (
      <div
        className={`arch-block arch-block-${String(node.type || "other").toLowerCase().replace(/\s+/g, "-")} arch-block-${detailMode} ${
          selected ? "selected" : ""
        } ${highlighted ? "workflow-highlight" : ""} ${node.is_coordinator ? "arch-block-coordinator" : ""} ${node.optional ? "arch-block-optional" : ""} ${node.layout_zone === "support" ? "arch-block-support" : ""}`}
        style={{
          left: `${node.x}px`,
          top: `${node.y}px`,
          width: `${width}px`,
          height: `${height}px`,
          minHeight: `${height}px`,
          boxSizing: "border-box",
          transform: "translate(-50%, -50%)",
        }}
        onPointerDown={(e) => onPointerDown(e, node)}
        onClick={(e) => {
          e.stopPropagation();
          onSelect(node.id);
        }}
        onContextMenu={(e) => e.stopPropagation()}
      >
        <span className="arch-block-type">{node.type}</span>
        {Number(node.quantity || 1) > 1 ? <span className="arch-block-quantity">{node.quantity}x</span> : null}
        {node.verification_status && !["verified", "passed"].includes(String(node.verification_status).toLowerCase()) ? (
          <span className="arch-block-verification">Verify</span>
        ) : null}
        <p className="arch-block-label">{node.label}</p>
        {detailMode === "micro" && (node.exact_part || node.part_id) ? (
          <p className="arch-block-part">{node.exact_part || node.part_id}</p>
        ) : null}
        {detailMode === "micro" && node.voltage ? <p className="arch-block-meta">{node.voltage}</p> : null}
        {detailMode === "micro" && node.role ? <p className="arch-block-role">{node.role}</p> : null}
        {detailMode === "micro" && node.ports?.length ? (
          <p className="arch-block-port-summary">{node.ports.length} connection terminal{node.ports.length === 1 ? "" : "s"}</p>
        ) : null}
      </div>
    );
  }

  return (
    <div
      className={`node node-${node.type.toLowerCase()} ${selected ? "selected" : ""} ${
        highlighted ? "workflow-highlight" : ""
      }`}
      style={{
        left: `${node.x}px`,
        top: `${node.y}px`,
        width: `${width}px`,
        minHeight: `${height}px`,
        transform: "translate(-50%, -50%)",
      }}
      onPointerDown={(e) => onPointerDown(e, node)}
      onClick={(e) => {
        e.stopPropagation();
        onSelect(node.id);
      }}
      onContextMenu={(e) => e.stopPropagation()}
    >
      <div className="node-title">
        <Cpu size={16} />
        <span>{node.label}</span>
      </div>

      <div className="node-type">{node.type}</div>

      <div className="pins">
        {node.pins.map((pin) => (
          <span key={pin}>{pin}</span>
        ))}
      </div>
    </div>
  );
}

const ARCH_WIRE_LANE_SPACING = 64;
const ARCH_WIRE_PARALLEL_LANE_SPACING = 48;
const ARCH_WIRE_EXIT_LENGTH = 36;
const ARCH_WIRE_MAX_LANE_STEPS = 4;
const ARCH_WIRE_EPSILON = 0.001;

const ARCH_LABEL_HEIGHT = 32;
const ARCH_LABEL_MAX_WIDTH = 280;
const ARCH_LABEL_MIN_WIDTH = 88;
const ARCH_LABEL_NODE_MARGIN = 30;
const ARCH_LABEL_WIRE_OFFSET = 32;

function samePoint(a, b) {
  return (
    Math.abs(a.x - b.x) < ARCH_WIRE_EPSILON &&
    Math.abs(a.y - b.y) < ARCH_WIRE_EPSILON
  );
}

function compactRoutePoints(points) {
  const compacted = [];

  points.forEach((point) => {
    const previous = compacted[compacted.length - 1];
    if (!previous || !samePoint(previous, point)) {
      compacted.push(point);
    }
  });

  return compacted;
}

function pointsToSvgPath(points) {
  if (!points.length) return "";

  return points
    .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x} ${point.y}`)
    .join(" ");
}

function buildLaneOffsets(baseOffset = 0) {
  const offsets = [baseOffset];

  for (let step = 1; step <= ARCH_WIRE_MAX_LANE_STEPS; step += 1) {
    offsets.push(baseOffset + step * ARCH_WIRE_LANE_SPACING);
    offsets.push(baseOffset - step * ARCH_WIRE_LANE_SPACING);
  }

  return offsets;
}

function laneBaseOffsetForEdge(edge) {
  const kind = String(edge?.wire_kind || edge?.kind || edge?.primary_kind || edge?.edge_color_token || "").toLowerCase();
  if (kind === "power" || kind === "resource" || kind === "regulated_resource") return -ARCH_WIRE_PARALLEL_LANE_SPACING;
  if (kind === "mechanical" || kind === "spatial") return ARCH_WIRE_PARALLEL_LANE_SPACING;
  return 0;
}

function getDistributedPortOffset(index = 0, total = 1, span = 0) {
  if (total <= 1 || span <= 0) return 0;
  const safeIndex = clamp(index, 0, total - 1);
  const step = span / total;
  return -span / 2 + step / 2 + safeIndex * step;
}

function getRouteSegments(points) {
  const segments = [];

  for (let i = 0; i < points.length - 1; i += 1) {
    const a = points[i];
    const b = points[i + 1];

    if (!a || !b || samePoint(a, b)) continue;

    const horizontal = Math.abs(a.y - b.y) < ARCH_WIRE_EPSILON;
    const vertical = Math.abs(a.x - b.x) < ARCH_WIRE_EPSILON;

    if (!horizontal && !vertical) continue;

    segments.push({
      a,
      b,
      orientation: horizontal ? "horizontal" : "vertical",
      fixed: horizontal ? a.y : a.x,
      start: horizontal ? Math.min(a.x, b.x) : Math.min(a.y, b.y),
      end: horizontal ? Math.max(a.x, b.x) : Math.max(a.y, b.y),
    });
  }

  return segments;
}

function rangesOverlap(aStart, aEnd, bStart, bEnd) {
  const overlapStart = Math.max(aStart, bStart);
  const overlapEnd = Math.min(aEnd, bEnd);

  // Touching at a single endpoint is okay. Shared visible length is not.
  return overlapEnd - overlapStart > ARCH_WIRE_EPSILON;
}

function sameAxisSegmentsOverlap(a, b) {
  if (a.orientation !== b.orientation) return false;
  if (Math.abs(a.fixed - b.fixed) > ARCH_WIRE_EPSILON) return false;

  return rangesOverlap(a.start, a.end, b.start, b.end);
}

function sameNetOrBus(a, b) {
  if (!a || !b) return false;
  return a === b;
}

function getEdgeNetKey(edge) {
  return String(
    edge.net_id ||
      edge.netId ||
      edge.net_name ||
      edge.netName ||
      edge.wire_label ||
      edge.wireLabel ||
      edge.short_label ||
      edge.shortLabel ||
      edge.id ||
      ""
  )
    .trim()
    .toLowerCase();
}

function routeOverlapsOccupied(points, occupiedSegments, edge) {
  const routeSegments = getRouteSegments(points);
  const netKey = getEdgeNetKey(edge);

  return routeSegments.some((segment) =>
    occupiedSegments.some(
      (occupied) =>
        !sameNetOrBus(netKey, occupied.netKey) &&
        sameAxisSegmentsOverlap(segment, occupied)
    )
  );
}

function reserveRoute(points, occupiedSegments, edge) {
  const netKey = getEdgeNetKey(edge);
  occupiedSegments.push(
    ...getRouteSegments(points).map((segment) => ({
      ...segment,
      netKey,
      routeId: edge?.id || "",
    }))
  );
}

function sideNormal(side) {
  if (side === "left") return { x: -1, y: 0 };
  if (side === "right") return { x: 1, y: 0 };
  if (side === "top") return { x: 0, y: -1 };
  return { x: 0, y: 1 };
}

function sideSpan(size, side) {
  return side === "left" || side === "right" ? size.height : size.width;
}

function getSideAnchor(node, size, side, offset = 0) {
  if (side === "left") return { x: node.x - size.width / 2, y: node.y + offset, side };
  if (side === "right") return { x: node.x + size.width / 2, y: node.y + offset, side };
  if (side === "top") return { x: node.x + offset, y: node.y - size.height / 2, side };
  return { x: node.x + offset, y: node.y + size.height / 2, side: "bottom" };
}

function getSidePairs(start, end) {
  const dx = end.x - start.x;
  const dy = end.y - start.y;

  const horizontalFirst =
    dx >= 0
      ? [["right", "left"], ["bottom", "top"], ["top", "bottom"], ["left", "right"]]
      : [["left", "right"], ["bottom", "top"], ["top", "bottom"], ["right", "left"]];

  const verticalFirst =
    dy >= 0
      ? [["bottom", "top"], ["right", "left"], ["left", "right"], ["top", "bottom"]]
      : [["top", "bottom"], ["right", "left"], ["left", "right"], ["bottom", "top"]];

  return Math.abs(dx) >= Math.abs(dy) ? horizontalFirst : verticalFirst;
}

function makeSideRoutePoints(startAnchor, endAnchor, corridorOffset = 0) {
  const startNormal = sideNormal(startAnchor.side);
  const endNormal = sideNormal(endAnchor.side);

  const startExit = {
    x: startAnchor.x + startNormal.x * ARCH_WIRE_EXIT_LENGTH,
    y: startAnchor.y + startNormal.y * ARCH_WIRE_EXIT_LENGTH,
  };

  const endExit = {
    x: endAnchor.x + endNormal.x * ARCH_WIRE_EXIT_LENGTH,
    y: endAnchor.y + endNormal.y * ARCH_WIRE_EXIT_LENGTH,
  };

  const startHorizontal = startAnchor.side === "left" || startAnchor.side === "right";
  const endHorizontal = endAnchor.side === "left" || endAnchor.side === "right";

  if (startHorizontal && endHorizontal) {
    const midX = (startExit.x + endExit.x) / 2 + corridorOffset;
    return compactRoutePoints([
      startAnchor,
      startExit,
      { x: midX, y: startExit.y },
      { x: midX, y: endExit.y },
      endExit,
      endAnchor,
    ]);
  }

  if (!startHorizontal && !endHorizontal) {
    const midY = (startExit.y + endExit.y) / 2 + corridorOffset;
    return compactRoutePoints([
      startAnchor,
      startExit,
      { x: startExit.x, y: midY },
      { x: endExit.x, y: midY },
      endExit,
      endAnchor,
    ]);
  }

  return compactRoutePoints([
    startAnchor,
    startExit,
    { x: endExit.x, y: startExit.y + corridorOffset },
    endExit,
    endAnchor,
  ]);
}

function segmentIntersectsRect(segment, rect) {
  if (!segment) return false;

  if (segment.orientation === "horizontal") {
    const y = segment.fixed;
    if (y < rect.y || y > rect.y + rect.height) return false;
    return rangesOverlap(segment.start, segment.end, rect.x, rect.x + rect.width);
  }

  if (segment.orientation === "vertical") {
    const x = segment.fixed;
    if (x < rect.x || x > rect.x + rect.width) return false;
    return rangesOverlap(segment.start, segment.end, rect.y, rect.y + rect.height);
  }

  return false;
}

function routeCrossesOtherNode(points, nodes, startId, endId, margin = 28) {
  const segments = getRouteSegments(points);

  return nodes.some((node) => {
    if (!node || node.id === startId || node.id === endId) return false;

    const box = getNodeBox(node, margin);

    return segments.some((segment) => segmentIntersectsRect(segment, box));
  });
}

function routeArchitectureEdge(start, end, startSize, endSize, occupiedSegments, edge, nodes = []) {
  const sidePairs = getSidePairs(start, end);
  const corridorOffsets = buildLaneOffsets(laneBaseOffsetForEdge(edge));

  const parallelIndex = edge.parallelIndex || 0;
  const parallelTotal = edge.parallelTotal || 1;

  for (const [startSide, endSide] of sidePairs) {
    const span = Math.max(
      0,
      Math.min(sideSpan(startSize, startSide), sideSpan(endSize, endSide)) - ARCH_NODE_PORT_PADDING * 2
    );

    const portOffset = getDistributedPortOffset(parallelIndex, parallelTotal, span);
    const startAnchor = getSideAnchor(start, startSize, startSide, portOffset);
    const endAnchor = getSideAnchor(end, endSize, endSide, portOffset);

    for (const corridorOffset of corridorOffsets) {
      const points = makeSideRoutePoints(startAnchor, endAnchor, corridorOffset);

      if (
        !routeOverlapsOccupied(points, occupiedSegments, edge) &&
        !routeCrossesOtherNode(points, nodes, start.id, end.id)
      ) {
        return points;
      }
    }
  }

  const outerOffsets = [
    ARCH_WIRE_MAX_LANE_STEPS * ARCH_WIRE_LANE_SPACING * 1.8,
    -ARCH_WIRE_MAX_LANE_STEPS * ARCH_WIRE_LANE_SPACING * 1.8,
    ARCH_WIRE_MAX_LANE_STEPS * ARCH_WIRE_LANE_SPACING * 2.6,
    -ARCH_WIRE_MAX_LANE_STEPS * ARCH_WIRE_LANE_SPACING * 2.6,
  ];

  for (const [startSide, endSide] of sidePairs) {
    for (const corridorOffset of outerOffsets) {
      const points = makeSideRoutePoints(
        getSideAnchor(start, startSize, startSide, 0),
        getSideAnchor(end, endSize, endSide, 0),
        corridorOffset
      );

      if (!routeCrossesOtherNode(points, nodes, start.id, end.id, 42)) {
        return points;
      }
    }
  }

  const [fallbackStartSide, fallbackEndSide] = sidePairs[0];
  return makeSideRoutePoints(
    getSideAnchor(start, startSize, fallbackStartSide, 0),
    getSideAnchor(end, endSize, fallbackEndSide, 0),
    laneBaseOffsetForEdge(edge) || ARCH_WIRE_LANE_SPACING
  );
}

function getRouteLabelPoint(points) {
  const segments = getRouteSegments(points);
  const totalLength = segments.reduce((sum, segment) => {
    return sum + Math.abs(segment.a.x - segment.b.x) + Math.abs(segment.a.y - segment.b.y);
  }, 0);

  if (totalLength <= ARCH_WIRE_EPSILON) {
    return points[Math.floor(points.length / 2)] || { x: 0, y: 0 };
  }

  let remaining = totalLength / 2;

  for (const segment of segments) {
    const length =
      Math.abs(segment.a.x - segment.b.x) + Math.abs(segment.a.y - segment.b.y);

    if (remaining <= length) {
      const t = length <= ARCH_WIRE_EPSILON ? 0 : remaining / length;

      return {
        x: segment.a.x + (segment.b.x - segment.a.x) * t,
        y: segment.a.y + (segment.b.y - segment.a.y) * t,
      };
    }

    remaining -= length;
  }

  const last = points[points.length - 1];
  return last || { x: 0, y: 0 };
}

function getRouteLabelAnchorCandidates(points) {
  const segments = getRouteSegments(points);
  const totalLength = segments.reduce((sum, segment) => {
    return sum + Math.abs(segment.a.x - segment.b.x) + Math.abs(segment.a.y - segment.b.y);
  }, 0);

  if (totalLength <= ARCH_WIRE_EPSILON) {
    return [{ point: points[Math.floor(points.length / 2)] || { x: 0, y: 0 }, segment: null }];
  }

  const ratios = [0.5, 0.38, 0.62, 0.25, 0.75, 0.16, 0.84];

  return ratios.map((ratio) => {
    let remaining = totalLength * ratio;

    for (const segment of segments) {
      const length =
        Math.abs(segment.a.x - segment.b.x) + Math.abs(segment.a.y - segment.b.y);

      if (remaining <= length) {
        const t = length <= ARCH_WIRE_EPSILON ? 0 : remaining / length;
        return {
          point: {
            x: segment.a.x + (segment.b.x - segment.a.x) * t,
            y: segment.a.y + (segment.b.y - segment.a.y) * t,
          },
          segment,
        };
      }

      remaining -= length;
    }

    return { point: getRouteLabelPoint(points), segment: segments[segments.length - 1] || null };
  });
}

function rectsOverlap(a, b) {
  return !(
    a.x + a.width <= b.x ||
    b.x + b.width <= a.x ||
    a.y + a.height <= b.y ||
    b.y + b.height <= a.y
  );
}

function getNodeBox(node, margin = 0) {
  const size = getNodeDimensions(node);
  return {
    x: node.x - size.width / 2 - margin,
    y: node.y - size.height / 2 - margin,
    width: size.width + margin * 2,
    height: size.height + margin * 2,
  };
}

function labelCollidesWithNode(labelBox, nodes) {
  return nodes.some((node) => rectsOverlap(labelBox, getNodeBox(node, ARCH_LABEL_NODE_MARGIN)));
}

function labelCollidesWithExistingLabel(labelBox, placedLabels) {
  return placedLabels.some((placed) => rectsOverlap(labelBox, placed));
}

function makeLabelBox(center, width, height = ARCH_LABEL_HEIGHT) {
  return {
    x: center.x - width / 2,
    y: center.y - height / 2,
    width,
    height,
  };
}

function chooseLabelPosition(routePoints, nodes, placedLabels, labelWidth, labelHeight = ARCH_LABEL_HEIGHT) {
  const anchors = getRouteLabelAnchorCandidates(routePoints);
  const offsets = [
    ARCH_LABEL_WIRE_OFFSET,
    -ARCH_LABEL_WIRE_OFFSET,
    ARCH_LABEL_WIRE_OFFSET + 18,
    -(ARCH_LABEL_WIRE_OFFSET + 18),
    ARCH_LABEL_WIRE_OFFSET + 34,
    -(ARCH_LABEL_WIRE_OFFSET + 34),
  ];

  for (const anchor of anchors) {
    const segment = anchor.segment;
    const isHorizontal = !segment || segment.orientation === "horizontal";

    for (const offset of offsets) {
      const center = isHorizontal
        ? { x: anchor.point.x, y: anchor.point.y + offset }
        : { x: anchor.point.x + offset, y: anchor.point.y };
      const box = makeLabelBox(center, labelWidth, labelHeight);

      if (
        !labelCollidesWithNode(box, nodes) &&
        !labelCollidesWithExistingLabel(box, placedLabels)
      ) {
        placedLabels.push(box);
        return { ...center, box };
      }
    }
  }

  const fallbackPoint = getRouteLabelPoint(routePoints);
  const fallback = { x: fallbackPoint.x, y: fallbackPoint.y - ARCH_LABEL_WIRE_OFFSET };
  const box = makeLabelBox(fallback, labelWidth, labelHeight);
  placedLabels.push(box);
  return { ...fallback, box };
}

function getWireHighlightState(fromId, toId, highlightedNodeIds, showAllWiresActive) {
  // Macro view should show every semantic wire color at full opacity.
  // Do not mark every edge as active because global active-wire styling is
  // reserved for selection/highlight states.
  if (showAllWiresActive) return "wire-normal";
  if (highlightedNodeIds.size === 0) return "wire-normal";

  const touchesFrom = highlightedNodeIds.has(fromId);
  const touchesTo = highlightedNodeIds.has(toId);

  if (touchesFrom && touchesTo) return "wire-active";
  if (touchesFrom || touchesTo) return "wire-related";
  return "wire-dim";
}

function edgeDisplayLabel(kind) {
  return connectionClassLabel(kind);
}

function getEdgeVisual(edge) {
  return connectionVisual(edge);
}

const GENERIC_EDGE_LABELS = new Set([
  "resource",
  "signal",
  "control",
  "data",
  "mechanical",
  "structural",
  "dependency",
  "connection",
  "link",
  "power",
  "material",
  "safety",
  "unknown",
]);

function cleanEdgeLabel(value) {
  return String(value || "").replace(/\s+/g, " ").trim();
}

function nonGenericEdgeLabel(value) {
  const text = cleanEdgeLabel(value);
  if (!text) return "";
  if (GENERIC_EDGE_LABELS.has(text.toLowerCase())) return "";
  return text;
}

function realInlineEdgeLabel(edge) {
  return (
    nonGenericEdgeLabel(edge.short_label) ||
    nonGenericEdgeLabel(edge.shortLabel) ||
    nonGenericEdgeLabel(edge.wire_label) ||
    nonGenericEdgeLabel(edge.wireLabel) ||
    nonGenericEdgeLabel(edge.net_name) ||
    nonGenericEdgeLabel(edge.netName) ||
    nonGenericEdgeLabel(edge.label) ||
    nonGenericEdgeLabel(edge.interface) ||
    nonGenericEdgeLabel(edge.from_pin && edge.to_pin ? `${edge.from_pin} -> ${edge.to_pin}` : "") ||
    nonGenericEdgeLabel(edge.wire)
  );
}

function truncateEdgeLabel(text, maxLength = 30) {
  if (text.length <= maxLength) return text;
  return `${text.slice(0, maxLength - 3)}...`;
}

function compactEdgeLabel(edge) {
  const realLabel = realInlineEdgeLabel(edge);

  // Never show generic visual-role labels like Resource, Control, Data, Dependency.
  // If the backend did not provide a real net/wire label, render no inline label.
  if (!realLabel) return "";

  const status = String(edge.compatibility_status || "").toLowerCase();
  const statusTag =
    status && !["compatible", "passed", "verified"].includes(status)
      ? ` (${status})`
      : "";

  return truncateEdgeLabel(`${realLabel}${statusTag}`, 18);
}

function EdgeLegend({ edges, collapsed, onToggle }) {
  const kinds = Array.from(
    new Set(
      edges
        .map((edge) => classifyConnection(edge))
        .filter(Boolean)
    )
  ).sort((left, right) => {
    const leftIndex = EDGE_LEGEND_ORDER.indexOf(left);
    const rightIndex = EDGE_LEGEND_ORDER.indexOf(right);

    if (leftIndex !== -1 && rightIndex !== -1) return leftIndex - rightIndex;
    if (leftIndex !== -1) return -1;
    if (rightIndex !== -1) return 1;

    return edgeDisplayLabel(left).localeCompare(edgeDisplayLabel(right));
  });
  if (kinds.length === 0) return null;
  return (
    <div className={`edge-legend ${collapsed ? "is-collapsed" : ""}`} onPointerDown={(event) => event.stopPropagation()}>
      <button type="button" className="edge-legend-toggle" onClick={onToggle} aria-expanded={!collapsed}>
        Wire colors
        <ChevronDown size={14} />
      </button>
      {!collapsed ? (
        <div className="edge-legend-items">
          {kinds.map((kind) => {
            const visual = getEdgeVisual({ connection_class: kind });
            return (
              <span key={kind} className="edge-legend-item">
                <i
                  style={{
                    color: visual.color,
                    borderTopColor: visual.color,
                    borderTopStyle: visual.dash ? "dashed" : "solid",
                  }}
                />
                <b>{visual.glyph}</b>
                {edgeDisplayLabel(kind)}
              </span>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

function edgeStrokeWidth(edge) {
  const kind = edge.connection_class || classifyConnection(edge);
  if (kind === "mechanical" || kind === "structural") return 1.5;
  if (["positive_power", "high_voltage_power", "ground"].includes(kind)) return 2.5;
  return 1.8;
}

function edgeGlowWidth(edge) {
  return edgeStrokeWidth(edge) + 6;
}

function longestRouteSegmentPoint(points) {
  const segments = getRouteSegments(points);
  const segment = segments
    .slice()
    .sort((left, right) => {
      const leftLength = Math.abs(left.a.x - left.b.x) + Math.abs(left.a.y - left.b.y);
      const rightLength = Math.abs(right.a.x - right.b.x) + Math.abs(right.a.y - right.b.y);
      return rightLength - leftLength;
    })[0];
  if (!segment) return getRouteLabelPoint(points);
  return {
    x: (segment.a.x + segment.b.x) / 2,
    y: (segment.a.y + segment.b.y) / 2,
    orientation: segment.orientation,
  };
}

function ArchitecturePortLabel({ port }) {
  if (!port) return null;
  const horizontalOffset = port.side === "left" ? -10 : port.side === "right" ? 10 : 0;
  const verticalOffset = port.side === "top" ? -10 : port.side === "bottom" ? 15 : 4;
  const textAnchor = port.side === "left" ? "end" : port.side === "right" ? "start" : "middle";
  return (
    <text
      className="architecture-port-label"
      x={port.x + horizontalOffset}
      y={port.y + verticalOffset}
      textAnchor={textAnchor}
    >
      {truncateEdgeLabel(port.label || port.pin || port.interface_id || "Port", 18)}
    </text>
  );
}

function WireLayer({
  nodes,
  edges,
  highlightedNodeIds,
  showAllWiresActive,
  detailMode = "macro",
  showLabels = false,
  selectedEdgeId,
  onSelectEdge,
}) {
  const routedGraph = useMemo(() => routeArchitectureEdges(nodes, edges), [nodes, edges]);
  const nodeMap = useMemo(
    () => Object.fromEntries(routedGraph.nodes.map((node) => [node.id, node])),
    [routedGraph.nodes]
  );
  const routedEdges = useMemo(
    () =>
      routedGraph.edges
        .map((edge, index) => {
          const normalized = normalizeEdge(edge);
          // Keep the same semantic class used by the macro legend.
          // normalizeEdge() may reduce a typed power/RF/UART/mechanical edge to
          // a generic control kind, which previously made every rendered wire orange.
          const sourceConnectionClass = classifyConnection(edge);
          const normalizedEdge = {
            ...normalized,
            connection_class: sourceConnectionClass,
          };
          const { from: fromId, to: toId } = normalizedEdge;
          const start = nodeMap[fromId];
          const end = nodeMap[toId];
          if (!start || !end) return null;
          const points = Array.isArray(normalizedEdge.route_points)
            ? normalizedEdge.route_points
            : routeArchitectureEdge(
                start,
                end,
                getNodeDimensions(start),
                getNodeDimensions(end),
                [],
                normalizedEdge,
                routedGraph.nodes
              );
          const labelPoint = longestRouteSegmentPoint(points);
          return {
            routeKey:
              normalizedEdge.id ||
              [fromId, toId, normalizedEdge.kind, normalizedEdge.label, index].join("-"),
            normalizedEdge,
            fromId,
            toId,
            fromNode: start,
            toNode: end,
            pathD: pointsToRoundedPath(points),
            points,
            startPoint: points[0],
            endPoint: points[points.length - 1],
            labelPoint,
            label: compactEdgeLabel(normalizedEdge),
          };
        })
        .filter(Boolean),
    [routedGraph.edges, routedGraph.nodes, nodeMap]
  );

  return (
    <svg
      className={`wire-layer world-wire-layer wire-layer-${detailMode}`}
      viewBox="-4000 -4000 8000 8000"
      preserveAspectRatio="none"
    >
      <defs>
        <marker
          id="wire-arrow"
          markerWidth="6"
          markerHeight="6"
          refX="5"
          refY="3"
          orient="auto"
          markerUnits="strokeWidth"
        >
          <path d="M0,0 L6,3 L0,6 Z" fill="context-stroke" />
        </marker>
        <marker
          id="wire-arrow-active"
          markerWidth="6"
          markerHeight="6"
          refX="5"
          refY="3"
          orient="auto"
          markerUnits="strokeWidth"
        >
          <path d="M0,0 L6,3 L0,6 Z" fill="context-stroke" />
        </marker>
      </defs>

      {routedEdges.map(({ routeKey, normalizedEdge, fromId, toId, fromNode, toNode, pathD, startPoint, endPoint, labelPoint, label }) => {
        const isSelected = selectedEdgeId === routeKey;
        const highlightState = selectedEdgeId
          ? isSelected
            ? "wire-active"
            : "wire-dim"
          : getWireHighlightState(fromId, toId, highlightedNodeIds, showAllWiresActive);
        const isActive = highlightState === "wire-active" || isSelected;
        const visual = getEdgeVisual(normalizedEdge);
        const strokeWidth = edgeStrokeWidth(normalizedEdge);
        const connectionClass = normalizedEdge.connection_class || classifyConnection(normalizedEdge);

        return (
          <g key={routeKey} className={`wire-group wire-group-${connectionClass}`}>
            <path
              d={pathD}
              className={`wire wire-glow ${highlightState} ${connectionClass === "ground" ? "wire-ground-halo" : ""}`}
              style={{
                "--wire-color": visual.color,
                "--wire-glow-color": visual.glow,
                stroke: visual.glow,
                strokeWidth: edgeGlowWidth(normalizedEdge),
              }}
              strokeDasharray={visual.dash}
            />

            <path
              d={pathD}
              className={
                'wire ' +
                highlightState +
                ' wire-kind-' +
                connectionClass +
                (isSelected ? " wire-selected" : "")
              }
              style={{
                "--wire-color": visual.color,
                "--wire-glow-color": visual.glow,
                stroke: visual.color,
                strokeWidth,
              }}
              strokeDasharray={visual.dash}
              markerEnd={isActive ? "url(#wire-arrow-active)" : "url(#wire-arrow)"}
            />

            <path
              d={pathD}
              className="wire-hit-target"
              onPointerDown={(e) => {
                e.stopPropagation();
                onSelectEdge?.({
                  id: routeKey,
                  edge: normalizedEdge,
                  fromNode,
                  toNode,
                });
              }}
            />

            {startPoint ? (
              <circle
                className={`wire-port-dot ${isSelected ? "wire-port-dot-selected" : ""}`}
                cx={startPoint.x}
                cy={startPoint.y}
                r={4.5}
                style={{ fill: visual.color }}
              />
            ) : null}

            {endPoint ? (
              <circle
                className={`wire-port-dot ${isSelected ? "wire-port-dot-selected" : ""}`}
                cx={endPoint.x}
                cy={endPoint.y}
                r={4.5}
                style={{ fill: visual.color }}
              />
            ) : null}

            {detailMode === "micro" ? <ArchitecturePortLabel port={normalizedEdge.source_port} /> : null}
            {detailMode === "micro" ? <ArchitecturePortLabel port={normalizedEdge.target_port} /> : null}

            {showLabels && label && labelPoint ? (
              <g className="architecture-edge-label" transform={`translate(${labelPoint.x} ${labelPoint.y})`}>
                <rect x={-(label.length * 3.5 + 10)} y={-12} width={label.length * 7 + 20} height={24} rx={7} />
                <text y={4} textAnchor="middle">{label}</text>
              </g>
            ) : null}

            <title>
              {[normalizedEdge.detailed_label || normalizedEdge.description || normalizedEdge.wire || normalizedEdge.interface || normalizedEdge.label || "Connection", normalizedEdge.reason]
                .filter(Boolean)
                .join(" - ")}
            </title>
          </g>
        );
      })}
    </svg>
  );
}

function NanoPin({ side, number, label }) {
  return (
    <div className={`nano-pin-row ${side}`}>
      {side === "left" ? (
        <>
          <span className="nano-pin-number">{number}</span>
          <span className="nano-pin-line" />
          <span className="nano-pin-label">{label}</span>
        </>
      ) : (
        <>
          <span className="nano-pin-label">{label}</span>
          <span className="nano-pin-line" />
          <span className="nano-pin-number">{number}</span>
        </>
      )}
    </div>
  );
}

const VALIDATION_SEVERITY_LABELS = {
  structural_blockers: "Blocking",
  verification_items: "Verification",
  build_time_tests: "Build check",
  advisories: "Advisory",
  informational: "Information",
};

function ValidationSeverityTag({ severity }) {
  const label = VALIDATION_SEVERITY_LABELS[severity] || String(severity || "Review").replace(/_/g, " ");
  return (
    <span className={`validation-severity-tag validation-severity-tag-${severity || "unknown"}`}>
      {label}
    </span>
  );
}

function materialReferenceLinks(item) {
  const documentation = item?.documentation || {};
  const explicitDocuments = Array.isArray(documentation.documents)
    ? documentation.documents
    : [];
  const fallbackDocuments = [
    documentation.datasheet_url
      ? { title: "Datasheet", url: documentation.datasheet_url, kind: "reference" }
      : null,
    documentation.manufacturer_product_url
      ? { title: "Manufacturer", url: documentation.manufacturer_product_url, kind: "reference" }
      : null,
  ].filter(Boolean);
  const procurementLinks = Array.isArray(item?.procurement?.distributor_links)
    ? item.procurement.distributor_links.map((link) => ({
        title: link.provider || "Supplier",
        url: link.url,
        kind: "purchase",
      }))
    : [];
  const query = String(item?.exact_part || item?.name || "").trim();
  const searchLinks = query
    ? [
        {
          title: "Datasheet search",
          url: `https://www.google.com/search?q=${encodeURIComponent(`${query} datasheet pdf`)}`,
          kind: "reference",
        },
        {
          title: "Supplier search",
          url: `https://www.google.com/search?q=${encodeURIComponent(`${query} buy`)}`,
          kind: "purchase",
        },
        {
          title: "Amazon",
          url: `https://www.amazon.com/s?k=${encodeURIComponent(query)}`,
          kind: "purchase",
        },
      ]
    : [];

  return [...explicitDocuments, ...fallbackDocuments, ...procurementLinks, ...searchLinks]
    .filter((link) => /^https?:\/\//i.test(String(link?.url || "")))
    .filter((link, index, all) => all.findIndex((candidate) => candidate.url === link.url) === index)
    .slice(0, 5);
}

function buildPlanStepEntries(steps) {
  return (Array.isArray(steps) ? steps : [])
    .map((step, sourceIndex) => ({ step, sourceIndex }))
    .filter(({ step }) => {
      const title = String(step?.title || "").trim().toLowerCase();
      return !step?.macro_view && title !== "macro view";
    });
}

function BuildKitPanel({
  materials,
  bomSections,
  assumptions,
  safetyNotes,
  onFocusGraphTarget,
}) {
  const safeMaterials = Array.isArray(materials) ? materials : [];
  const [bomQuery, setBomQuery] = useState("");
  const [bomFilter, setBomFilter] = useState("all");
  const [expandedMaterialIds, setExpandedMaterialIds] = useState([]);
  if (!safeMaterials.length) return null;
  const isSupportMaterial = (item) => {
    const category = String(item?.category || "").toLowerCase();
    return ["wiring", "tool", "support", "passive"].includes(category) || /wire|cable|screw|standoff|heat shrink|mount|jumper/.test(String(item?.name || "").toLowerCase());
  };
  const normalizedSections = bomSections || {};
  const materialGroups = {
    selected: normalizedSections.selected?.length
      ? normalizedSections.selected
      : safeMaterials.filter(
          (item) =>
            (!item.selected_status ||
              item.selected_status === "selected") &&
            !item.alternatives?.length &&
            !isSupportMaterial(item)
        ),

    external: normalizedSections.external?.length
      ? normalizedSections.external
      : safeMaterials.filter(
          (item) => item.selected_status === "external"
        ),

    unresolved: normalizedSections.unresolved?.length
      ? normalizedSections.unresolved
      : safeMaterials.filter(
          (item) =>
            item.selected_status !== "external" &&
            (
              item.selected_status === "uncertain" ||
              item.alternatives?.length
            )
        ),

    optional: normalizedSections.optional?.length
      ? normalizedSections.optional
      : safeMaterials.filter(
          (item) => item.selected_status === "optional"
        ),

    alternatives: normalizedSections.alternatives?.length
      ? normalizedSections.alternatives
      : safeMaterials.filter(
          (item) => item.selected_status === "alternative"
        ),

    support: normalizedSections.support?.length
      ? normalizedSections.support
      : safeMaterials.filter(
          (item) =>
            (!item.selected_status ||
              item.selected_status === "selected") &&
            !item.alternatives?.length &&
            isSupportMaterial(item)
        ),
  };

  const queryToken = bomQuery.trim().toLowerCase();
  const filterItems = (items, groupId) => items.filter((item) => {
    if (bomFilter !== "all" && bomFilter !== groupId) return false;
    if (!queryToken) return true;
    return [item?.name, item?.exact_part, item?.category, item?.why, item?.notes]
      .filter(Boolean).join(" ").toLowerCase().includes(queryToken);
  });
  const unresolvedCount = materialGroups.unresolved.length;
  const documentedCount = safeMaterials.filter((item) => item?.documentation?.datasheet_url || item?.documentation?.documents?.length).length;
  const toggleExpanded = (id) => setExpandedMaterialIds((current) => current.includes(id) ? current.filter((value) => value !== id) : [...current, id]);

  const renderMaterialCards = (title, items, className = "", groupId = "selected") => {
    const visibleItems = filterItems(items, groupId);
    if (!visibleItems.length) return null;
    return (
      <>
        <div className="bom-section-title">{title}</div>
        {visibleItems.map((item) => {
          const itemId = item.id || item.name;
          const expanded = expandedMaterialIds.includes(itemId);
          return (
          <article
            className={"material-card material-card-focusable " + className}
            key={itemId}
            role="button"
            tabIndex={0}
            onClick={() => onFocusGraphTarget?.({ subjectId: item.component_id || item.id, partId: item.id })}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                onFocusGraphTarget?.({ subjectId: item.component_id || item.id, partId: item.id });
              }
            }}
          >
            <div className="material-card-copy">
              <strong>
                {item.quantity || 1}x {item.name}
              </strong>

              {item.exact_part ? <p>{item.exact_part}</p> : null}
              {item.alternatives?.length ? <p>Options: {item.alternatives.join("; ")}</p> : null}
              {item.uncertainty?.length ? <p>{item.uncertainty[0]?.issue || "Choice needs review before purchase."}</p> : null}

              {(() => {
                const links = materialReferenceLinks(item);
                return links.length ? (
                  <div className="material-document-links" aria-label={`References and purchasing links for ${item.name}`}>
                    {links.map((link) => (
                      <a
                        key={`${link.title}-${link.url}`}
                        className={`material-document-link material-document-link-${link.kind || "reference"}`}
                        href={link.url}
                        target="_blank"
                        rel="noreferrer"
                        onPointerDown={(event) => event.stopPropagation()}
                        onClick={(event) => event.stopPropagation()}
                      >
                        <ExternalLink size={11} aria-hidden="true" />
                        {link.title || "Open link"}
                      </a>
                    ))}
                  </div>
                ) : null;
              })()}
            </div>

            <div className="material-card-meta">
              <span>{item.category || "Uncategorized"}</span>
              <button type="button" aria-expanded={expanded} onClick={(event) => { event.stopPropagation(); toggleExpanded(itemId); }}>
                {expanded ? "Less" : "Details"}<ChevronDown size={13} />
              </button>
            </div>
            {expanded ? (
              <div className="material-card-details">
                {item.why ? <p><b>Why</b>{item.why}</p> : null}
                {item.notes ? <p><b>Notes</b>{item.notes}</p> : null}
                <p><b>Status</b>{item.selected_status || (item.required === false ? "optional" : "required")}</p>
                <p><b>Evidence</b>{item.documentation?.datasheet_url || item.documentation?.documents?.length ? "Reference available" : "Not yet attached"}</p>
              </div>
            ) : null}
          </article>
          );
        })}
      </>
    );
  };

  return (
    <div className="bom-list" onPointerDown={(e) => e.stopPropagation()}>
      <header className="bom-panel-header">
        <div><span>Bill of Materials</span><strong>{safeMaterials.length} items</strong></div>
        <div className="bom-panel-metrics"><span>{unresolvedCount} unresolved</span><span>{documentedCount} documented</span></div>
        <label className="bom-search"><Search size={14} /><input value={bomQuery} onChange={(event) => setBomQuery(event.target.value)} placeholder="Search parts" /></label>
        <div className="bom-filter-tabs" role="group" aria-label="BoM filter">
          {[['all','All'],['selected','Selected'],['unresolved','Unresolved'],['external','External'],['support','Support']].map(([id,label]) => (
            <button key={id} type="button" className={bomFilter === id ? "active" : ""} onClick={() => setBomFilter(id)}>{label}</button>
          ))}
        </div>
      </header>
      <div className="materials-list">
        {renderMaterialCards(
          "Selected parts",
          materialGroups.selected,
          "",
          "selected"
        )}

        {renderMaterialCards(
          "External / user-supplied",
          materialGroups.external,
          "",
          "external"
        )}

        {renderMaterialCards(
          "Unresolved choices",
          materialGroups.unresolved,
          "warning",
          "unresolved"
        )}

        {renderMaterialCards(
          "Optional add-ons",
          materialGroups.optional,
          "",
          "optional"
        )}

        {renderMaterialCards(
          "Alternatives",
          materialGroups.alternatives,
          "",
          "alternatives"
        )}

        {renderMaterialCards(
          "Support materials",
          materialGroups.support,
          "",
          "support"
        )}

        {assumptions?.length > 0 && (
          <article className="material-card bom-note-card">
            <strong>Assumptions</strong>
            {assumptions.slice(0, 3).map((note, index) => (
              <p key={index}>Review: {note}</p>
            ))}
          </article>
        )}

        {safetyNotes?.length > 0 && (
          <article className="material-card bom-note-card warning">
            <strong>Safety</strong>
            {safetyNotes.slice(0, 4).map((note, index) => (
              <p key={index}>Review: {note}</p>
            ))}
          </article>
        )}
      </div>
    </div>
  );
}

function StandaloneImplementationPageHeader({ eyebrow = "Implementation", title, description, actions = null }) {
  return (
    <header className="standalone-implementation-header">
      <div>
        <span>{eyebrow}</span>
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
      {actions ? <div className="standalone-implementation-actions">{actions}</div> : null}
    </header>
  );
}

function StandaloneBomWorkspace({
  materials,
  bomSections,
  assumptions,
  safetyNotes,
  onFocusGraphTarget,
  onOpenSystemMap,
  onOpenChanges,
}) {
  const itemCount = Array.isArray(materials) ? materials.length : 0;
  return (
    <section className="standalone-implementation-workspace standalone-bom-workspace">
      <StandaloneImplementationPageHeader
        title="Bill of Materials"
        description="Review selected parts, unresolved choices, support materials, documentation, and sourcing state without leaving the project workflow."
        actions={(
          <>
            <button type="button" onClick={onOpenSystemMap}>Open System Map</button>
            <button type="button" className="primary" onClick={onOpenChanges}>Review synchronization</button>
          </>
        )}
      />
      <div className="standalone-implementation-summary">
        <div><span>Tracked items</span><strong>{itemCount || "Not defined"}</strong></div>
        <div><span>Source</span><strong>Canonical system revision</strong></div>
        <div><span>Purpose</span><strong>Selection and sourcing</strong></div>
      </div>
      <div className="standalone-implementation-content">
        {itemCount ? (
          <BuildKitPanel
            materials={materials}
            bomSections={bomSections}
            assumptions={assumptions}
            safetyNotes={safetyNotes}
            onFocusGraphTarget={onFocusGraphTarget}
          />
        ) : (
          <div className="standalone-implementation-empty">
            <Package size={24} />
            <strong>No BOM has been generated</strong>
            <p>Create or update the System Map before selecting implementation parts.</p>
            <button type="button" className="primary" onClick={onOpenSystemMap}>Open System Map</button>
          </div>
        )}
      </div>
    </section>
  );
}

function buildPlanEntityLabel(item, fallback) {
  if (!item || typeof item !== "object") return fallback;
  return item.label || item.name || item.title || item.id || fallback;
}

function relevantBuildPlanSafetyNotes(step, safetyNotes) {
  const notes = Array.isArray(safetyNotes) ? safetyNotes : [];
  if (!step || !notes.length) return [];
  const tokens = `${step.title || ""} ${step.goal || ""} ${step.description || ""}`
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter((token) => token.length > 4);
  const relevant = notes.filter((note) => tokens.some((token) => String(note || "").toLowerCase().includes(token)));
  return (relevant.length ? relevant : notes).slice(0, 3);
}

function StandaloneBuildPlanWorkspace({
  steps,
  activeStep,
  onStepChange,
  onOpenSystemMap,
  onOpenChanges,
  architecture,
  materials,
  safetyNotes,
}) {
  const stepEntries = buildPlanStepEntries(steps);
  const requestedSourceIndex = Number(activeStep || 0);
  const selectedDisplayIndex = Math.max(
    0,
    stepEntries.findIndex((entry) => entry.sourceIndex === requestedSourceIndex),
  );
  const selectedEntry = stepEntries[selectedDisplayIndex] || null;
  const selected = selectedEntry?.step || null;
  const visibleSteps = stepEntries.map((entry) => entry.step);
  const [agentInput, setAgentInput] = useState("");
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentMessages, setAgentMessages] = useState(() => [{
    id: "build-plan-welcome",
    role: "assistant",
    content: "Ask me about sequence, dependencies, wiring, parts, safety gates, or verification for the selected build step. I will answer from the canonical project context and call out missing evidence.",
  }]);
  const agentThreadRef = useRef(null);
  const components = Array.isArray(architecture?.components) ? architecture.components : [];
  const connections = Array.isArray(architecture?.connections) ? architecture.connections : [];
  const safeMaterials = Array.isArray(materials) ? materials : [];

  const handleVisibleStepChange = (displayIndex) => {
    const entry = stepEntries[displayIndex];
    if (entry) onStepChange?.(entry.sourceIndex);
  };

  useEffect(() => {
    if (!agentThreadRef.current) return;
    agentThreadRef.current.scrollTop = agentThreadRef.current.scrollHeight;
  }, [agentMessages, agentBusy]);

  const selectedComponentIds = Array.isArray(selected?.component_ids) ? selected.component_ids : [];
  const selectedMaterialIds = Array.isArray(selected?.material_ids) ? selected.material_ids : [];
  const selectedConnectionIds = Array.isArray(selected?.connections_to_make) ? selected.connections_to_make : [];
  const selectedDependencies = Array.isArray(selected?.dependencies) ? selected.dependencies : [];
  const selectedComponents = selectedComponentIds.map((id) => ({ id, label: buildPlanEntityLabel(components.find((item) => item?.id === id), id) }));
  const selectedMaterials = selectedMaterialIds.map((id) => ({ id, label: buildPlanEntityLabel(safeMaterials.find((item) => item?.id === id), id) }));
  const selectedConnections = selectedConnectionIds.map((id) => {
    const connection = connections.find((item) => item?.id === id);
    const label = connection?.label || (connection ? `${connection.from || "source"} → ${connection.to || "target"}` : id);
    return { id, label };
  });
  const relevantSafety = relevantBuildPlanSafetyNotes(selected, safetyNotes);

  const askBuildPlanAgent = async (question = agentInput) => {
    const trimmed = String(question || "").trim();
    if (!trimmed || agentBusy) return;
    const userMessage = { id: `build-user-${Date.now()}`, role: "user", content: trimmed };
    const conversation = [...agentMessages, userMessage];
    setAgentMessages(conversation);
    setAgentInput("");
    setAgentBusy(true);
    try {
      const response = await apiFetch(apiUrl("api/build-plan/chat"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question: trimmed,
          selected_step: selected,
          build_steps: visibleSteps,
          architecture,
          materials: safeMaterials,
          safety_notes: safetyNotes,
          conversation: conversation.slice(-8).map((message) => ({ role: message.role, content: message.content })),
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload?.error || "The Build Plan agent could not answer that question.");
      setAgentMessages((current) => [...current, {
        id: `build-agent-${Date.now()}`,
        role: "assistant",
        content: payload.answer || "The canonical project does not contain enough information to answer that yet.",
      }]);
    } catch (error) {
      setAgentMessages((current) => [...current, {
        id: `build-agent-error-${Date.now()}`,
        role: "assistant",
        error: true,
        content: error?.message || "The Build Plan agent could not answer that question.",
      }]);
    } finally {
      setAgentBusy(false);
    }
  };

  return (
    <section className="standalone-implementation-workspace standalone-build-plan-workspace">
      <StandaloneImplementationPageHeader
        title="Build Plan"
        description="Follow a dependency-aware integration sequence with explicit parts, interfaces, safety gates, evidence, and exit criteria derived from the trusted architecture."
        actions={(
          <>
            <button type="button" onClick={onOpenSystemMap}>Open System Map</button>
            <button type="button" className="primary" onClick={onOpenChanges}>Review synchronization</button>
          </>
        )}
      />
      <div className="standalone-implementation-summary">
        <div><span>Planned steps</span><strong>{visibleSteps.length || "Not defined"}</strong></div>
        <div><span>Current step</span><strong>{selected ? `${selectedDisplayIndex + 1} of ${visibleSteps.length}` : "Not started"}</strong></div>
        <div><span>Canonical references</span><strong>{selected ? `${selectedComponentIds.length} components · ${selectedConnectionIds.length} connections` : "None selected"}</strong></div>
      </div>
      <div className="standalone-build-plan-layout is-detailed">
        <div className="standalone-build-plan-list">
          <WorkspaceBuildOrderPanel steps={visibleSteps} activeStep={selectedDisplayIndex} onStepChange={handleVisibleStepChange} />
        </div>

        <main className="standalone-build-plan-detail is-expanded">
          {selected ? (
            <>
              <div className="build-plan-step-heading">
                <span>Integration step {selectedDisplayIndex + 1}</span>
                <h2>{selected.title || `Step ${selectedDisplayIndex + 1}`}</h2>
                <p>{selected.goal || "No goal has been defined for this step."}</p>
              </div>

              <section className="build-plan-work-package">
                <header><strong>Work instructions</strong><span>What to execute in this step</span></header>
                <p>{selected.description || selected.goal || "No detailed work instructions were recorded in the canonical build plan."}</p>
              </section>

              <div className="build-plan-detail-grid">
                <section>
                  <header><strong>Before you start</strong></header>
                  {selectedDependencies.length ? <ul>{selectedDependencies.map((dependency) => <li key={String(dependency)}>{String(dependency)}</li>)}</ul> : <p>No explicit dependencies were recorded. Confirm preceding steps are complete before proceeding.</p>}
                </section>
                <section>
                  <header><strong>Exit criteria</strong></header>
                  <p>{selected.output || selected.expected_output || selected.test || selected.verification || "The architecture does not yet define a measurable exit criterion."}</p>
                </section>
              </div>

              <section className="build-plan-reference-section">
                <header><strong>Required project references</strong><span>Exact canonical objects linked to this step</span></header>
                <div className="build-plan-reference-groups">
                  <div><b>Components</b>{selectedComponents.length ? selectedComponents.map((item) => <button type="button" key={item.id} onClick={onOpenSystemMap} title={item.id}>{item.label}</button>) : <em>None linked</em>}</div>
                  <div><b>Materials</b>{selectedMaterials.length ? selectedMaterials.map((item) => <span key={item.id} title={item.id}>{item.label}</span>) : <em>None linked</em>}</div>
                  <div><b>Connections</b>{selectedConnections.length ? selectedConnections.map((item) => <button type="button" key={item.id} onClick={onOpenSystemMap} title={item.id}>{item.id} · {item.label}</button>) : <em>No connection IDs linked</em>}</div>
                </div>
              </section>

              <section className="build-plan-verification-section">
                <header><strong>Verification and evidence</strong><span>What must be demonstrated before advancing</span></header>
                <div>
                  <span>Verification method</span>
                  <p>{selected.test || selected.verification || "No verification method defined."}</p>
                </div>
                <div>
                  <span>Evidence to capture</span>
                  <p>{selected.test ? `Record the setup, measured result, pass/fail decision, and any deviations for: ${selected.test}` : "Define the expected measurement, evidence owner, and pass/fail threshold before marking this step complete."}</p>
                </div>
              </section>

              <section className="build-plan-safety-section">
                <header><ShieldAlert size={15} /><strong>Safety gates</strong></header>
                {relevantSafety.length ? <ul>{relevantSafety.map((note, index) => <li key={`${index}-${note}`}>{note}</li>)}</ul> : <p>No safety note was linked to this step. Review the system safety notes before energizing or moving hardware.</p>}
              </section>
            </>
          ) : (
            <div className="standalone-implementation-empty compact">
              <ListChecks size={22} />
              <strong>No build plan yet</strong>
              <p>Generate a system architecture to create a vertical integration sequence.</p>
            </div>
          )}
        </main>

        <aside className="build-plan-agent-panel">
          <header>
            <span><Bot size={15} /> BUILD PLAN AGENT</span>
            <strong>Ask about this step</strong>
            <p>Answers are grounded in the selected step, canonical components, connections, requirements, and safety notes.</p>
          </header>
          <div className="build-plan-agent-suggestions">
            {["What can block this step?", "What should I verify before continuing?", "Which parts and connections are involved?"].map((prompt) => (
              <button type="button" key={prompt} onClick={() => askBuildPlanAgent(prompt)} disabled={agentBusy}>{prompt}</button>
            ))}
          </div>
          <div ref={agentThreadRef} className="build-plan-agent-thread">
            {agentMessages.map((message) => (
              <article key={message.id} className={`${message.role} ${message.error ? "error" : ""}`}>
                <div>{message.role === "assistant" ? <MaverickMark /> : <UserRound size={14} />}</div>
                <p>{message.content}</p>
              </article>
            ))}
            {agentBusy ? <article className="assistant"><div><MaverickMark /></div><p><LoaderCircle className="spin" size={13} /> Reading the canonical build context…</p></article> : null}
          </div>
          <div className="build-plan-agent-composer">
            <textarea
              value={agentInput}
              onChange={(event) => setAgentInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  askBuildPlanAgent();
                }
              }}
              placeholder="Ask about sequence, parts, wiring, safety, or verification…"
            />
            <button type="button" onClick={() => askBuildPlanAgent()} disabled={!agentInput.trim() || agentBusy} aria-label="Ask Build Plan agent"><ArrowUp size={16} /></button>
          </div>
          <small><MessageSquareText size={11} /> Read-only guidance · no project changes are applied here</small>
        </aside>
      </div>
    </section>
  );
}

function formatReviewElapsed(totalSeconds) {
  const safe = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  const minutes = Math.floor(safe / 60);
  const seconds = safe % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function reviewMessageId(prefix = "review") {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function mergeReviewProgressEvent(events, event) {
  const safeEvents = Array.isArray(events) ? events : [];
  if (!event?.id) return safeEvents.slice(-200);
  const index = safeEvents.findIndex((item) => item?.id === event.id);
  const merged = index < 0
    ? [...safeEvents, event]
    : safeEvents.map((item, itemIndex) => itemIndex === index ? { ...item, ...event } : item);
  return merged.slice(-200);
}

async function readNdjsonResponse(response, onProgress) {
  if (!response?.body) {
    const payload = await response.json().catch(() => null);
    if (!response.ok) throw new Error(payload?.error || payload?.message || `Request failed (HTTP ${response.status}).`);
    return payload;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalData = null;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) continue;
      const packet = JSON.parse(line);
      if (packet.type === "progress") onProgress?.(packet.event);
      if (packet.type === "error") throw new Error(packet.error || packet.data?.error || "The streamed review failed.");
      if (packet.type === "final") finalData = packet.data;
    }
  }
  if (buffer.trim()) {
    const packet = JSON.parse(buffer.trim());
    if (packet.type === "progress") onProgress?.(packet.event);
    if (packet.type === "error") throw new Error(packet.error || packet.data?.error || "The streamed review failed.");
    if (packet.type === "final") finalData = packet.data;
  }
  if (!response.ok) throw new Error(finalData?.error || finalData?.message || `Request failed (HTTP ${response.status}).`);
  if (!finalData) throw new Error("The evidence review stream ended without a final result.");
  return finalData;
}


function semanticPatchChangeCount(patch) {
  return (
    (Array.isArray(patch?.pin_patches) ? patch.pin_patches.length : 0) +
    (Array.isArray(patch?.support_requirements) ? patch.support_requirements.length : 0) +
    (Array.isArray(patch?.resolution_actions) ? patch.resolution_actions.length : 0)
  );
}

function semanticPatchChangeList(patch) {
  const explicit = Array.isArray(patch?.proposed_changes) ? patch.proposed_changes : [];
  if (explicit.length) return explicit;
  const changes = [];
  const pinCount = Array.isArray(patch?.pin_patches) ? patch.pin_patches.length : 0;
  const supportCount = Array.isArray(patch?.support_requirements) ? patch.support_requirements.length : 0;
  const actionCount = Array.isArray(patch?.resolution_actions) ? patch.resolution_actions.length : 0;
  if (pinCount) changes.push({ title: `Annotate ${pinCount} pin${pinCount === 1 ? "" : "s"}`, detail: "Apply datasheet-backed pin metadata." });
  if (supportCount) changes.push({ title: `Add ${supportCount} support network${supportCount === 1 ? "" : "s"}`, detail: "Place and connect deterministic decoupling or pull-up circuitry." });
  if (actionCount) changes.push({ title: `Apply ${actionCount} connectivity correction${actionCount === 1 ? "" : "s"}`, detail: "Use typed pin and trace operations, then rerun validation." });
  return changes;
}

function IssueActionCard({ issue, onFocus, onResolve, className = "", children }) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState({ left: 0, top: 0, width: 220 });
  const triggerRef = useRef(null);
  const menuRef = useRef(null);

  const placeMenu = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger || typeof window === "undefined") return;
    const rect = trigger.getBoundingClientRect();
    const measuredHeight = menuRef.current?.getBoundingClientRect?.().height || 92;
    setPosition(computeAnchoredPopoverPosition(rect, {
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
      menuHeight: measuredHeight,
    }));
  }, []);

  useEffect(() => {
    if (!open) return undefined;
    placeMenu();
    const onPointerDown = (event) => {
      if (triggerRef.current?.contains(event.target) || menuRef.current?.contains(event.target)) return;
      setOpen(false);
    };
    const onKeyDown = (event) => {
      if (event.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    const onViewportChange = () => placeMenu();
    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onViewportChange);
    window.addEventListener("scroll", onViewportChange, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onViewportChange);
      window.removeEventListener("scroll", onViewportChange, true);
    };
  }, [open, placeMenu]);

  const menu = open && typeof document !== "undefined"
    ? createPortal(
        <div
          ref={menuRef}
          className="schematic-issue-action-menu schematic-issue-action-menu-portal"
          role="menu"
          style={{ left: position.left, top: position.top, width: position.width }}
          onPointerDown={(event) => event.stopPropagation()}
        >
          <button
            type="button"
            role="menuitem"
            autoFocus
            onClick={() => {
              setOpen(false);
              onFocus?.(issue);
            }}
          >
            <MousePointer2 size={14} />
            Take me to the issue
          </button>
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false);
              onResolve?.(issue);
            }}
          >
            <Wrench size={14} />
            Resolve issue
          </button>
        </div>,
        document.body,
      )
    : null;

  return (
    <div className={`schematic-issue-action-card ${className}`.trim()}>
      <button
        ref={triggerRef}
        type="button"
        className="schematic-issue-action-trigger"
        onClick={() => {
          setOpen((value) => !value);
          window.requestAnimationFrame(placeMenu);
        }}
        aria-expanded={open}
        aria-haspopup="menu"
      >
        {children}
      </button>
      {menu}
    </div>
  );
}

function SchematicEvidencePanel({
  evidenceState,
  validationSummary,
  materials,
  hasSchematic,
  onGenerateVerified,
  onSendMessage,
  onApplyProposal,
  onDismissProposal,
  onUndoProposal,
  onFocusIssue,
  onResolveIssue,
  onReviewArchitecture,
  schematicRevision = 1,
  onAttachmentsChange,
  elapsedSeconds = 0,
}) {
  const [input, setInput] = useState("");
  const [localElapsed, setLocalElapsed] = useState(0);
  const [unsafeAcknowledged, setUnsafeAcknowledged] = useState(false);
  const fallbackStartedAtRef = useRef(0);
  const status = evidenceState?.status || "idle";
  const busy = status === "queued" || status === "running" || status === "reviewing" || status === "chatting";
  const busyStartedAt = Number(evidenceState?.busyStartedAt || 0);
  const progressEvents = Array.isArray(evidenceState?.progressEvents) ? evidenceState.progressEvents : [];

  useEffect(() => {
    if (!busy) {
      setLocalElapsed(0);
      fallbackStartedAtRef.current = 0;
      return undefined;
    }
    const origin = busyStartedAt > 0
      ? busyStartedAt
      : (fallbackStartedAtRef.current || Date.now());
    fallbackStartedAtRef.current = origin;
    const update = () => setLocalElapsed(Math.max(0, Math.floor((Date.now() - origin) / 1000)));
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [busy, busyStartedAt]);

  useEffect(() => {
    setUnsafeAcknowledged(false);
  }, [evidenceState?.pendingProposal?.id]);

  const displayedElapsed = Math.max(Number(elapsedSeconds || 0), localElapsed);
  const counts = evidenceState?.counts || {};
  const messages = Array.isArray(evidenceState?.chatMessages) ? evidenceState.chatMessages : [];
  const pendingProposal = evidenceState?.pendingProposal || null;
  const proposalSafeToApply = pendingProposal?.safeToApply !== false;
  const requiresArchitectureChange = pendingProposal?.requiresArchitectureChange === true;
  const statusCopy = {
    idle: ["Ready to verify", "Run an evidence-backed review, then ask follow-up questions in this thread."],
    queued: ["Evidence queued", "Maverick is waiting to resolve exact parts and datasheets."],
    running: ["Resolving documentation", "Manufacturer documentation and distributor records are being checked."],
    complete: ["Documentation ready", "Start the integrated review when you are ready."],
    reviewing: ["Reviewing schematic", "Maverick is checking the schematic and attempting safe resolutions."],
    chatting: ["Working on your request", "Maverick is using the current schematic, evidence, and validator results."],
    reviewed: ["Review complete", evidenceState?.reviewMessage || "Review findings are ready in the conversation."],
    proposal: ["Changes proposed", "Review the proposed edits below. Maverick will not change the schematic until you approve them."],
    applied: ["Changes applied", evidenceState?.reviewMessage || "The approved patch passed deterministic validation."],
    rejected: ["Changes not applied", evidenceState?.reviewMessage || "The current schematic was preserved."],
    failed: ["Review unavailable", evidenceState?.error || "The current deterministic schematic is unchanged."],
    disabled: ["Evidence mode is off", "Set SCHEMATIC_EVIDENCE_MODE=async or blocking to enable verification."],
  };
  const [title, description] = statusCopy[status] || statusCopy.idle;
  const resolvedCount = Number(counts.parsed_datasheets || 0);
  const datasheetCount = Number(counts.datasheets || 0);
  const materialCount = Number(counts.materials || materials?.length || 0);
  const eligibleCount = Number(counts.eligible_materials || materialCount);
  const unresolvedCount = Number(counts.unresolved || 0);

  const submit = () => {
    const value = input.trim();
    if (!value || busy) return;
    setInput("");
    onSendMessage?.(value);
  };

  return (
    <div className="schematic-evidence-panel schematic-review-chat-panel">
      <div className={`schematic-evidence-status-card status-${status}`}>
        <div className="schematic-evidence-status-heading">
          <ListChecks size={19} />
          <strong>{title}</strong>
          {busy ? <span className="schematic-review-live-time">{formatReviewElapsed(displayedElapsed)}</span> : null}
        </div>
        <p>{description}</p>
        {materialCount > 0 ? (
          <div className="schematic-evidence-counts">
            <span>{eligibleCount} electrical parts</span>
            <span>{datasheetCount} datasheets</span>
            <span>{resolvedCount} parsed</span>
            {unresolvedCount ? <span>{unresolvedCount} unresolved</span> : null}
          </div>
        ) : null}
      </div>

      <section className="schematic-evidence-agent-intro">
        <div className="schematic-evidence-agent-icon" aria-hidden="true"><ListChecks size={20} /></div>
        <div>
          <strong>Ask Evidence Review</strong>
          <p>Run verification from Blockers, then use this agent to inspect datasheets, understand findings, and propose typed changes.</p>
        </div>
      </section>

      <div className={`schematic-review-thread ${messages.length || busy ? "has-messages" : "is-empty"}`}>
        {messages.map((message, index) => (
          message.role === "user" ? (
            <div className="idea-message-row idea-message-user" key={message.id || `review-user-${index}`}>
              <div className="idea-user-bubble">{message.content}{Array.isArray(message.attachments) && message.attachments.length ? <div className="idea-message-attachments">{message.attachments.map((item) => <span key={item.attachment_id}>{item.filename || "PDF"}</span>)}</div> : null}</div>
            </div>
          ) : (
            <div className="idea-message-row idea-message-assistant" key={message.id || `review-assistant-${index}`}>
              <div className="idea-assistant-avatar"><MaverickMark className="idea-avatar-mark" /></div>
              <div className="idea-assistant-body">
                {Number.isFinite(message.elapsedSeconds) ? (
                  <div className="idea-response-time">Thought for {formatReviewElapsed(message.elapsedSeconds)}</div>
                ) : null}
                <div className="idea-assistant-copy">{message.content}</div>
              </div>
            </div>
          )
        ))}
        {busy ? (
          <div className="idea-message-row idea-message-assistant schematic-review-thinking-row" aria-live="polite">
            <div className="idea-assistant-avatar is-loading"><LoaderCircle size={16} /></div>
            <div className="idea-thinking">
              <div className="idea-thinking-heading">
                <span className="idea-thinking-shimmer">Thinking</span>
                <span>{formatReviewElapsed(displayedElapsed)}</span>
              </div>
              <p>{progressEvents.at(-1)?.message || (status === "reviewing" ? "Checking evidence, validator findings, and proposed repairs" : "Working through your schematic question")}</p>
              {progressEvents.length ? (
                <div className="schematic-review-progress-events">
                  {progressEvents.slice(-5).map((event) => (
                    <div key={event.id || `${event.message}-${event.elapsed}`}>
                      <span>{formatReviewElapsed(event.elapsed || 0)}</span>
                      <p>{event.message}</p>
                    </div>
                  ))}
                </div>
              ) : null}
            </div>
          </div>
        ) : null}
      </div>

      {pendingProposal ? (
        <section className="schematic-review-proposal">
          <div className="schematic-review-proposal-heading">
            <div><Wrench size={16} /><strong>Proposed changes</strong></div>
            <span>{requiresArchitectureChange ? "Architecture redesign" : `${pendingProposal.changeCount || 0} edit${pendingProposal.changeCount === 1 ? "" : "s"}`}</span>
          </div>
          <p>{pendingProposal.summary || "Maverick prepared a deterministic patch for your approval."}</p>
          {Array.isArray(pendingProposal.changes) && pendingProposal.changes.length ? (
            <div className="schematic-review-change-list">
              {pendingProposal.changes.map((change, index) => (
                <div key={`${change?.title || "change"}-${index}`}>
                  <strong>{change?.title || "Schematic update"}</strong>
                  {change?.detail ? <span>{change.detail}</span> : null}
                </div>
              ))}
            </div>
          ) : null}
          {!requiresArchitectureChange && !proposalSafeToApply ? (
            <label className="schematic-review-unsafe-approval">
              <input
                type="checkbox"
                checked={unsafeAcknowledged}
                onChange={(event) => setUnsafeAcknowledged(event.target.checked)}
              />
              <span>
                I understand this proposal may increase structural blockers. Apply it anyway and keep the resulting blockers visible.
              </span>
            </label>
          ) : null}
          <div className="schematic-review-proposal-actions">
            <button type="button" className="secondary" onClick={onDismissProposal}>Not now</button>
            {requiresArchitectureChange ? (
              <button type="button" className="primary" onClick={onReviewArchitecture}>
                <Wrench size={15} /> Review in Architecture
              </button>
            ) : (
              <button
                type="button"
                className={`primary ${proposalSafeToApply ? "" : "danger-override"}`}
                onClick={() => onApplyProposal?.({ allowUnsafe: !proposalSafeToApply })}
                disabled={!proposalSafeToApply && !unsafeAcknowledged}
              >
                {proposalSafeToApply ? <Check size={15} /> : <ShieldAlert size={15} />}
                {proposalSafeToApply ? "Apply changes" : "Apply anyway"}
              </button>
            )}
          </div>
        </section>
      ) : null}
      {!pendingProposal && evidenceState?.status === "applied" && evidenceState?.lastAppliedSnapshot ? (
        <section className="schematic-review-proposal-actions">
          <button type="button" className="secondary" onClick={onUndoProposal}>Undo repair</button>
        </section>
      ) : null}

      <AgentComposer
        value={input}
        onChange={setInput}
        onSubmit={submit}
        placeholder={messages.length ? "Ask about the review or request a change" : "Verify first, then ask Maverick about this schematic"}
        attachments={evidenceState?.attachments || []}
        onAttachmentsChange={onAttachmentsChange}
        attachmentScope="schematic_review"
        attachmentOwnerId={`schematic_revision_${schematicRevision}`}
        disabled={!hasSchematic}
        busy={busy}
        ariaLabel="Ask the schematic auditor"
        className="schematic-review-composer"
      />

      {evidenceState?.error && status !== "failed" ? (
        <p className="schematic-evidence-error">{evidenceState.error}</p>
      ) : null}
    </div>
  );
}

function SchematicBlockersPanel({
  validationSummary,
  onFocusIssue,
  onResolveIssue,
  auditorState,
  evidenceIssues = [],
  auditorBusy = false,
  auditorProgress = [],
  auditElapsed = 0,
  auditStartedAt = 0,
  auditActivityLabel = "",
  onRunAudit,
  onResolveSafe,
  onVerify,
  verifyBusy = false,
  verifyElapsed = 0,
  verifyStartedAt = 0,
  scope = "schematic",
  managedByAssistant = false,
  onOpenAssistant,
}) {
  return (
    <IssueFoldersPanel
      validationSummary={validationSummary}
      auditorState={auditorState}
      extraIssues={evidenceIssues}
      auditBusy={auditorBusy}
      auditProgress={auditorProgress}
      auditElapsed={auditElapsed}
      auditStartedAt={auditStartedAt}
      auditActivityLabel={auditActivityLabel}
      onRunAudit={onRunAudit}
      onResolveSafe={onResolveSafe}
      onFocusIssue={onFocusIssue}
      onResolveIssue={onResolveIssue}
      scope={scope}
      onVerify={onVerify}
      verifyBusy={verifyBusy}
      verifyElapsed={verifyElapsed}
      verifyStartedAt={verifyStartedAt}
      managedByAssistant={managedByAssistant}
      onOpenAssistant={onOpenAssistant}
    />
  );
}


function WorkspaceToolRail({
  items,
  activeTab,
  drawerOpen,
  onSelect,
  onProfile,
  profileActive = false,
  architectureViewMode = null,
  onArchitectureViewModeChange = null,
  onBrandClick = null,
}) {
  const showArchitectureViewSwitch =
    architectureViewMode && typeof onArchitectureViewModeChange === "function";

  return (
    <aside className="workspace-tool-rail" aria-label="Workspace tools">
      <button
        type="button"
        className="workspace-tool-rail-brand"
        onClick={onBrandClick}
        aria-label="Back to lifecycle workspace"
        title="Back to lifecycle workspace"
      >
        <MaverickMark />
      </button>
      {showArchitectureViewSwitch ? (
        <div className="workspace-architecture-view-switch" role="group" aria-label="Architecture view">
          <button
            type="button"
            className={architectureViewMode === "system_map" ? "active" : ""}
            onClick={() => onArchitectureViewModeChange("system_map")}
            aria-label="System Map"
            aria-pressed={architectureViewMode === "system_map"}
            title="System Map"
          >
            <Grid3X3 size={17} />
            <span>System Map</span>
          </button>
          <button
            type="button"
            className={architectureViewMode === "electrical_detail" ? "active" : ""}
            onClick={() => onArchitectureViewModeChange("electrical_detail")}
            aria-label="Electrical Detail"
            aria-pressed={architectureViewMode === "electrical_detail"}
            title="Electrical Detail"
          >
            <Cpu size={17} />
            <span>Electrical Detail</span>
          </button>
        </div>
      ) : null}
      <nav className="workspace-tool-rail-nav">
        {items.map((item) => {
          const Icon = item.icon;
          const active = drawerOpen && activeTab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              className={active ? "active" : ""}
              onClick={() => onSelect(item.id)}
              aria-label={item.label}
              title={item.label}
            >
              <Icon size={19} />
              {item.count ? <b>{item.count}</b> : null}
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>
      <button
        type="button"
        className={`workspace-tool-rail-profile ${profileActive ? "active" : ""}`}
        onClick={onProfile}
        aria-label="Account"
        title="Account"
      >
        <span>JS</span>
      </button>
    </aside>
  );
}

function WorkspaceDrawerHeader({ eyebrow, title, onClose }) {
  return (
    <header className="workspace-drawer-header">
      <div className="workspace-drawer-header-mark"><MaverickMark /></div>
      <div>
        <span>{eyebrow}</span>
        <h2>{title}</h2>
      </div>
      <button type="button" onClick={onClose} aria-label="Collapse workspace menu" title="Collapse menu">
        <X size={17} />
      </button>
    </header>
  );
}

function WorkspaceHistoryPanel({
  filteredWorkspaces,
  workspaceSummaries,
  activeWorkspaceId,
  workspaceSearch,
  setWorkspaceSearch,
  onOpen,
  onCreate,
  onRename,
  onDelete,
  onDelink,
}) {
  return (
    <div className="workspace-history-panel">
      <div className="architecture-history-header">
        <div>
          <History size={15} />
          <span>
            <strong>Project history</strong>
            <small>Saved after first change</small>
          </span>
        </div>
        <button type="button" onClick={onCreate} aria-label="New project" title="New project">
          <Plus size={15} />
        </button>
      </div>
      <label className="architecture-history-search">
        <Search size={14} />
        <input
          value={workspaceSearch}
          onChange={(event) => setWorkspaceSearch(event.target.value)}
          placeholder="Search projects"
        />
      </label>
      <div className="architecture-history-list">
        {filteredWorkspaces.map((workspace) => {
          const summary = workspaceSummaries[workspace.id];
          return (
            <div
              key={workspace.id}
              className={`architecture-history-item ${workspace.id === activeWorkspaceId ? "active" : ""}`}
            >
              <button type="button" className="architecture-history-open" onClick={() => onOpen(workspace.id)}>
                <span className="architecture-history-icon"><MaverickMark /></span>
                <span className="architecture-history-copy">
                  <strong>{workspace.title || "Untitled hardware project"}</strong>
                  <small>{formatWorkspaceUpdatedAt(workspace.updatedAt)}</small>
                </span>
                <WorkspaceSectionBadge sections={summary?.sections} compact />
              </button>
              <ItemActionsMenu
                label={workspace.title || "project"}
                onRename={() => onRename(workspace.id)}
                onDelete={() => onDelete(workspace.id)}
                onDelink={() => onDelink(workspace.id)}
                canDelink={Boolean(workspace.sourceConversationId)}
              />
            </div>
          );
        })}
        {filteredWorkspaces.length === 0 ? (
          <p className="architecture-history-empty">No saved projects found.</p>
        ) : null}
      </div>
    </div>
  );
}

function WorkspaceAccountPanel({ projectCount }) {
  return (
    <div className="workspace-account-panel">
      <div className="workspace-account-panel-identity">
        <span>JS</span>
        <div>
          <strong>Jim Shivak</strong>
          <small>Personal workspace</small>
        </div>
      </div>
      <button type="button"><UserRound size={16} /> Account profile</button>
      <button type="button"><FolderKanban size={16} /> {projectCount} saved project{projectCount === 1 ? "" : "s"}</button>
      <button type="button"><SlidersHorizontal size={16} /> Workspace settings</button>
      <p>Projects and linked section state are stored locally in this browser.</p>
    </div>
  );
}

function ArchitectureBlockersPanel(props) {
  return <SchematicBlockersPanel {...props} scope="architecture" />;
}

function ComponentTilePreview({ type, pinCount = 4, icon = "" }) {
  if (type === "resistor") {
    return (
      <svg viewBox="0 0 90 40" className="component-preview-svg">
        <line x1="4" y1="20" x2="20" y2="20" />
        <polyline points="20,20 25,10 30,30 35,10 40,30 45,10 50,30 55,10 60,30 65,20" />
        <line x1="65" y1="20" x2="86" y2="20" />
      </svg>
    );
  }

  if (type === "capacitor") {
    return (
      <svg viewBox="0 0 90 40" className="component-preview-svg">
        <line x1="4" y1="20" x2="35" y2="20" />
        <line x1="35" y1="8" x2="35" y2="32" />
        <line x1="51" y1="8" x2="51" y2="32" />
        <line x1="51" y1="20" x2="86" y2="20" />
      </svg>
    );
  }

  if (type === "inductor") {
    return (
      <svg viewBox="0 0 90 40" className="component-preview-svg">
        <line x1="4" y1="20" x2="18" y2="20" />
        <path d="M18 20 C18 7, 30 7, 30 20 C30 7, 42 7, 42 20 C42 7, 54 7, 54 20 C54 7, 66 7, 66 20" />
        <line x1="66" y1="20" x2="86" y2="20" />
      </svg>
    );
  }

  if (type === "potentiometer") {
    return (
      <svg viewBox="0 0 90 50" className="component-preview-svg">
        <line x1="4" y1="32" x2="20" y2="32" />
        <polyline points="20,32 25,22 30,42 35,22 40,42 45,22 50,42 55,22 60,42 65,32" />
        <line x1="65" y1="32" x2="86" y2="32" />
        <line x1="45" y1="8" x2="45" y2="24" />
        <path d="M39 16 L45 8 L51 16" />
      </svg>
    );
  }

  if (type === "led") {
    return (
      <svg viewBox="0 0 90 40" className="component-preview-svg">
        <line x1="4" y1="20" x2="30" y2="20" />
        <polygon points="30,8 30,32 54,20" fill="none" />
        <line x1="58" y1="8" x2="58" y2="32" />
        <line x1="58" y1="20" x2="86" y2="20" />
        <path d="M62 8 L76 0" />
        <path d="M66 14 L80 6" />
      </svg>
    );
  }

  if (type === "pushbutton" || type === "switch") {
    return (
      <svg viewBox="0 0 90 40" className="component-preview-svg">
        <line x1="4" y1="24" x2="32" y2="24" />
        <line x1="58" y1="24" x2="86" y2="24" />
        <circle cx="32" cy="24" r="3" />
        <circle cx="58" cy="24" r="3" />
        <line x1="36" y1="20" x2="54" y2="10" />
      </svg>
    );
  }

  if (type === "connector" || type === "blank_connector") {
    const pins = Array.from({ length: pinCount });
    return (
      <svg viewBox="0 0 90 70" className="component-preview-svg">
        <rect x="34" y="8" width="42" height="54" rx="4" />
        {pins.map((_, index) => {
          const y = 18 + index * (36 / Math.max(pinCount - 1, 1));
          return (
            <g key={index}>
              <line x1="12" y1={y} x2="34" y2={y} />
              <circle cx="42" cy={y} r="2.5" />
            </g>
          );
        })}
      </svg>
    );
  }

  if (type === "blank_ic" || type === "datasheet_ic") {
    return (
      <svg viewBox="0 0 100 70" className="component-preview-svg">
        <rect x="24" y="12" width="52" height="46" rx="3" />
        <text x="50" y="39" textAnchor="middle" className="component-preview-text">
          {type === "datasheet_ic" ? icon || "MCU" : "IC"}
        </text>
        {[0, 1, 2, 3].map((i) => (
          <g key={i}>
            <line x1="8" y1={18 + i * 11} x2="24" y2={18 + i * 11} />
            <line x1="76" y1={18 + i * 11} x2="92" y2={18 + i * 11} />
          </g>
        ))}
      </svg>
    );
  }

  if (type === "datasheet_placeholder") {
    return (
      <svg viewBox="0 0 110 60" className="component-preview-svg">
        <rect x="10" y="20" width="90" height="28" />
        <circle cx="20" cy="28" r="3.5" fill="#991b1b" />
        <text x="55" y="15" textAnchor="middle" className="component-preview-text">
          Upload
        </text>
      </svg>
    );
  }

  if (type === "gnd") {
    return (
      <svg viewBox="0 0 70 55" className="component-preview-svg">
        <line x1="35" y1="8" x2="35" y2="20" />
        <line x1="18" y1="25" x2="52" y2="25" />
        <line x1="25" y1="33" x2="45" y2="33" />
        <line x1="31" y1="41" x2="39" y2="41" />
      </svg>
    );
  }

  if (type === "vcc") {
    return (
      <svg viewBox="0 0 70 55" className="component-preview-svg">
        <line x1="35" y1="48" x2="35" y2="25" />
        <polygon points="35,8 20,25 50,25" fill="none" />
      </svg>
    );
  }

  return null;
}

function BuildOrderPanel({
  visible,
  open,
  onOpenChange,
  workflowSteps,
  workflowStep,
  onWorkflowStepChange,
}) {
  if (!visible || workflowSteps.length === 0) return null;

  const activeIndex = clamp(workflowStep, 0, workflowSteps.length - 1);

  const goToStep = (index) => {
    if (index < 0 || index >= workflowSteps.length) return;
    onWorkflowStepChange(index);
    onOpenChange(true);
  };

  if (!open) {
    return (
      <div className="build-order-dock is-collapsed" onPointerDown={(e) => e.stopPropagation()}>
        <button type="button" className="build-order-pill" onClick={() => onOpenChange(true)}>
          <ListChecks size={16} />
          <span>Build Order</span>
          <strong>{activeIndex + 1}/{workflowSteps.length}</strong>
          <ChevronUp size={15} />
        </button>
      </div>
    );
  }

  return (
    <section className="build-order-dock is-open" onPointerDown={(e) => e.stopPropagation()}>
      <div className="build-order-panel">
        <div className="build-order-header">
          <div>
            <p>Build Order</p>
            <h2>Build / Integration Order</h2>
          </div>

          <div className="build-order-header-actions">
            <span>{activeIndex + 1} / {workflowSteps.length}</span>
            <button type="button" aria-label="Minimize build order" onClick={() => onOpenChange(false)}>
              <ChevronDown size={16} />
            </button>
            <button type="button" aria-label="Close build order" onClick={() => onOpenChange(false)}>
              <X size={16} />
            </button>
          </div>
        </div>

        <ol className="build-order-list">
          {workflowSteps.map((step, index) => {
            const isActive = index === activeIndex;
            const isDone = index < activeIndex;
            const summary = step.goal || step.description || "";

            return (
              <li
                key={step.order ?? index}
                className={`build-order-step ${isActive ? "active" : ""} ${isDone ? "done" : ""}`}
              >
                <button type="button" onClick={() => goToStep(index)}>
                  <span className="build-order-step-index">{index + 1}</span>
                  <span className="build-order-step-copy">
                    <strong>{step.title || `Step ${index + 1}`}</strong>
                    {summary ? <span>{summary}</span> : null}
                    {isActive && step.test ? <em>{step.test}</em> : null}
                  </span>
                </button>
              </li>
            );
          })}
        </ol>

        <div className="build-order-controls">
          <button
            type="button"
            disabled={activeIndex <= 0}
            onClick={() => goToStep(activeIndex - 1)}
          >
            Previous
          </button>
          <button
            type="button"
            disabled={activeIndex >= workflowSteps.length - 1}
            onClick={() => goToStep(activeIndex + 1)}
          >
            Next
          </button>
        </div>
      </div>
    </section>
  );
}

function WireInspector({ selectedEdge, onClose }) {
  if (!selectedEdge) return null;

  const { edge, fromNode, toNode } = selectedEdge;

  function hasKnownValueFlag(role) {
    const candidates = [
      edge[`${role}_known`],
      edge[`${role}_verified`],
      edge[`${role}Known`],
      edge[`${role}Verified`],
      edge.electrical?.[`${role}_known`],
      edge.electrical?.[`${role}_verified`],
      edge.electrical?.[`${role}Known`],
      edge.electrical?.[`${role}Verified`],
      edge[`${role}_source`],
      edge.electrical?.[`${role}_source`],
      edge[`${role}_status`],
      edge.electrical?.[`${role}_status`],
    ];

    return candidates.some((candidate) => {
      if (candidate === true) return true;
      return /^(known|verified|measured|datasheet|specified|explicit)$/i.test(String(candidate || "").trim());
    });
  }

  function cleanKnownValue(value, role) {
    const text = String(value || "").trim();

    if (!text) return "";
    if (!hasKnownValueFlag(role)) return "";
    if (/^(n\/a|na|none|null|undefined|unknown|not specified|tbd|unverified)$/i.test(text)) return "";
    if (/must verify|needs_datasheet|depends|unknown|not verified|inferred|assumed|estimated|typical|nominal unless/i.test(text)) return "";

    return text;
  }

  const label =
    edge.wire_label ||
    edge.wireLabel ||
    edge.net_name ||
    edge.netName ||
    edge.short_label ||
    edge.shortLabel ||
    edge.label ||
    edge.interface ||
    "Connection";

  const voltage = cleanKnownValue(
    edge.expected_voltage ||
      edge.voltage_range ||
      edge.nominal_voltage ||
      edge.electrical?.voltage ||
      edge.voltage,
    "voltage"
  );

  const current = cleanKnownValue(
    edge.expected_current ||
      edge.current_range ||
      edge.max_current ||
      edge.current_rating ||
      edge.electrical?.current,
    "current"
  );

  const fromPin =
    edge.from_pin ||
    edge.fromPin ||
    edge.source_pin ||
    edge.sourcePin ||
    edge.source_port?.pin ||
    edge.source_port?.interface_name ||
    edge.source_port?.interface_id ||
    "Not specified";

  const toPin =
    edge.to_pin ||
    edge.toPin ||
    edge.target_pin ||
    edge.targetPin ||
    edge.target_port?.pin ||
    edge.target_port?.interface_name ||
    edge.target_port?.interface_id ||
    "Not specified";

  const status =
    edge.compatibility_status ||
    edge.validation_status ||
    edge.status ||
    "Unverified";

  const kind = connectionClassLabel(edge);
  const protocol = edge.protocol || edge.bus_protocol || edge.interface_protocol || "";
  const net = edge.net_name || edge.net_id || edge.bus_id || edge.wire_label || "";
  const sourceInterface = edge.from_interface_id || edge.source_port?.interface_id || "";
  const targetInterface = edge.to_interface_id || edge.target_port?.interface_id || "";

  return (
    <aside className="wire-inspector" onPointerDown={(e) => e.stopPropagation()}>
      <div className="wire-inspector-header">
        <div>
          <p>Selected wire</p>
          <h3>{label}</h3>
        </div>
        <button type="button" onClick={onClose} aria-label="Close wire details">
          ×
        </button>
      </div>

      <div className="wire-inspector-row">
        <span>From</span>
        <strong>{fromNode?.label || edge.from || "Unknown"} · {fromPin}</strong>
      </div>

      <div className="wire-inspector-row">
        <span>To</span>
        <strong>{toNode?.label || edge.to || "Unknown"} · {toPin}</strong>
      </div>

      <div className="wire-inspector-grid">
        {voltage ? (
          <div>
            <span>Voltage</span>
            <strong>{voltage}</strong>
          </div>
        ) : null}

        {current ? (
          <div>
            <span>Expected current</span>
            <strong>{current}</strong>
          </div>
        ) : null}

        <div>
          <span>Type</span>
          <strong>{kind}</strong>
        </div>

        <div>
          <span>Status</span>
          <strong>{status}</strong>
        </div>

        {protocol ? (
          <div>
            <span>Protocol</span>
            <strong>{protocol}</strong>
          </div>
        ) : null}

        {net ? (
          <div>
            <span>Net / bus</span>
            <strong>{net}</strong>
          </div>
        ) : null}

        {sourceInterface ? (
          <div>
            <span>Source interface</span>
            <strong>{sourceInterface}</strong>
          </div>
        ) : null}

        {targetInterface ? (
          <div>
            <span>Target interface</span>
            <strong>{targetInterface}</strong>
          </div>
        ) : null}
      </div>

      {edge.reason || edge.description || edge.detailed_label ? (
        <p className="wire-inspector-note">
          {edge.reason || edge.description || edge.detailed_label}
        </p>
      ) : null}
    </aside>
  );
}

function spreadArchitectureNodes(nodes, xScale = 1.0, yScale = 1.0) {
  if (!Array.isArray(nodes) || nodes.length <= 1) return nodes;

  const center = nodes.reduce(
    (acc, node) => ({
      x: acc.x + (Number(node.x) || 0),
      y: acc.y + (Number(node.y) || 0),
    }),
    { x: 0, y: 0 }
  );

  center.x /= nodes.length;
  center.y /= nodes.length;

  return nodes.map((node) => ({
    ...node,
    x: Math.round(center.x + ((Number(node.x) || 0) - center.x) * xScale),
    y: Math.round(center.y + ((Number(node.y) || 0) - center.y) * yScale),
  }));
}

function isSupportGraphNode(node) {
  const tokens = [node?.layout_zone, node?.visual_kind, node?.display_kind, node?.type, node?.layer]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return node?.support_only === true || /\b(support|tool|assembly support|bench tool)\b/.test(tokens);
}

function graphNodesForDisplay(nodes, showSupportItems) {
  return showSupportItems ? nodes : nodes.filter((node) => !isSupportGraphNode(node));
}

function readStoredNumber(key, fallback, min, max) {
  if (typeof window === "undefined") return fallback;
  const value = Number(window.localStorage.getItem(key));
  if (!Number.isFinite(value)) return fallback;
  return clamp(value, min, max);
}

function schematicDesignFingerprint(state) {
  if (!state || typeof state !== "object") return "";
  const traceShape = (trace) => ({
    id: trace?.id || trace?.traceId || "",
    netId: trace?.netId || "",
    netClass: trace?.netClass || "",
    label: trace?.label || "",
    lineStyle: trace?.lineStyle || "",
    displayColor: trace?.displayColor || "",
    points: Array.isArray(trace) ? trace.map((point) => ({ pinId: point?.pinId || "", x: point?.x, y: point?.y })) : (trace?.points || []),
  });
  return JSON.stringify({
    parts: (state.schematicParts || []).map((part) => ({ id: part.id, x: part.x, y: part.y, pins: part.pins, netId: part.netId })),
    traces: (state.traces || []).map(traceShape),
    straps: (state.strapTraces || []).map(traceShape),
  });
}

function App() {
  const viewportRef = useRef(null);
  const dragRef = useRef(null);
  const architectureSidebarRef = useRef(null);
  const restoringWorkspaceRef = useRef(false);
  const schematicValidationAbortRef = useRef(null);
  const schematicEvidenceAbortRef = useRef(null);
  const schematicEvidencePollRef = useRef(null);
  const schematicEvidenceRef = useRef({ ...EMPTY_SCHEMATIC_EVIDENCE });
  const schematicHydrationWaitersRef = useRef(new Map());
  const schematicCandidatePersistenceRef = useRef({ lastSavedAt: 0, pending: null, timerId: null });
  const schematicReviewGenerationRef = useRef("");
  const connectionWorkspaceStateRef = useRef(null);
  const canonicalSchematicStateRef = useRef(null);

  const promptingStateRef = useRef(false);
  const architecturePromptStartedAtRef = useRef(null);
  const pendingArchitectureCandidateRef = useRef(null);
  const workspaceBootstrapRef = useRef(null);

  if (!workspaceBootstrapRef.current) {
    const loadedWorkspaces = loadWorkspaces();
    const storedActiveId = loadActiveWorkspaceId();
    const activeWorkspace =
      loadedWorkspaces.find((workspace) => workspace.id === storedActiveId) || null;
    workspaceBootstrapRef.current = {
      workspaces: loadedWorkspaces,
      activeWorkspaceId: activeWorkspace?.id || null,
      activeWorkspace,
    };
  }

  const bootstrap = workspaceBootstrapRef.current;
  const initialArchitecture = bootstrap.activeWorkspace?.architecture || {};
  const initialConnections = bootstrap.activeWorkspace?.connections || {};
  const initialPrototype = bootstrap.activeWorkspace?.virtualPrototype || initialArchitecture.virtualPrototype || initialArchitecture.model?.virtual_prototype || null;
  const initialSoftwareWorkspace = bootstrap.activeWorkspace?.softwareWorkspace || null;
  const initialChangeWorkflowMemory = normalizeChangeWorkflowMemory(bootstrap.activeWorkspace?.changeWorkflow || {});

  const [workspaces, setWorkspaces] = useState(bootstrap.workspaces);
  const latestWorkspacesRef = useRef(bootstrap.workspaces);
  const [projectSaveStatus, setProjectSaveStatus] = useState("");
  const projectSaveStatusTimerRef = useRef(null);
  const [activeWorkspaceId, setActiveWorkspaceId] = useState(bootstrap.activeWorkspaceId);
  const [requestedChatConversationId, setRequestedChatConversationId] = useState(
    bootstrap.activeWorkspace?.sourceConversationId || null,
  );
  const [workspaceSearch, setWorkspaceSearch] = useState("");
  const [pendingWorkspaceDeleteId, setPendingWorkspaceDeleteId] = useState(null);
  const [pendingWorkspaceDelinkId, setPendingWorkspaceDelinkId] = useState(null);
  const [pendingWorkspaceRenameId, setPendingWorkspaceRenameId] = useState(null);
  const [workspaceLinkEvent, setWorkspaceLinkEvent] = useState(null);
  const [conversationLibrary, setConversationLibrary] = useState([]);
  const [pendingLibraryConversationDeleteId, setPendingLibraryConversationDeleteId] = useState(null);
  const [architectureAssistantMessages, setArchitectureAssistantMessages] = useState(
    Array.isArray(initialArchitecture.assistantMessages)
      ? initialArchitecture.assistantMessages
      : null,
  );
  const [architectureAssistantMode, setArchitectureAssistantMode] = useState(
    initialArchitecture.assistantMode === "advisor" ? "advisor" : "agent",
  );
  const [schematicAssistantMessages, setSchematicAssistantMessages] = useState(
    Array.isArray(initialConnections.assistantMessages)
      ? initialConnections.assistantMessages
      : null,
  );
  const [schematicAssistantMode, setSchematicAssistantMode] = useState(
    initialConnections.assistantMode === "advisor" ? "advisor" : "agent",
  );
  const [prototypeAssistantMessages, setPrototypeAssistantMessages] = useState(
    Array.isArray(bootstrap.activeWorkspace?.prototypeAssistantMessages)
      ? bootstrap.activeWorkspace.prototypeAssistantMessages
      : null,
  );
  const [prototypeAssistantMode, setPrototypeAssistantMode] = useState(
    ["agent", "advisor", "cad"].includes(bootstrap.activeWorkspace?.prototypeAssistantMode) ? bootstrap.activeWorkspace.prototypeAssistantMode : "agent",
  );
  const [schematicPatchHistory, setSchematicPatchHistory] = useState(
    normalizeSchematicPatchHistory(
      initialConnections.patchHistory || initialConnections.state?.schematicPatchHistory || [],
    ),
  );
  const [connectionWorkspaceState, setConnectionWorkspaceState] = useState(
    initialConnections.state || null,
  );
  const [canonicalSchematicState, setCanonicalSchematicState] = useState(
    () => canonicalSchematicStateFromConnections(initialConnections),
  );
  const [schematicGenerationState, setSchematicGenerationState] = useState(() => ({
    status: normalizeSchematicGenerationStatus(
      initialConnections.generation?.status
        || initialConnections.state?.schematicGenerationStatus
        || (canonicalSchematicStateFromConnections(initialConnections) ? "complete_reviewable" : "draft_projection"),
    ),
    progress: normalizeSchematicGenerationProgress(
      initialConnections.generation?.progress || initialConnections.state?.schematicGenerationProgress || {},
      canonicalSchematicStateFromConnections(initialConnections) ? "complete_reviewable" : "draft_projection",
    ),
    message: String(initialConnections.generation?.message || initialConnections.state?.candidateMessage || ""),
    working: initialConnections.state?.workingSchematicCandidate === true,
    rootBlockers: normalizeSchematicRootBlockers(
      initialConnections.generation?.rootBlockers
        || initialConnections.generation?.root_blockers
        || initialConnections.state?.schematicRootBlockers
        || [],
    ),
  }));
  connectionWorkspaceStateRef.current = connectionWorkspaceState;
  canonicalSchematicStateRef.current = canonicalSchematicState;
  const [schematicTitle, setSchematicTitle] = useState(initialConnections.title || "");
  const [schematicMaterials, setSchematicMaterials] = useState(initialConnections.materials || []);
  const [schematicBomSections, setSchematicBomSections] = useState(initialConnections.bomSections || {});
  const [schematicArchitectureValidationSummary, setSchematicArchitectureValidationSummary] = useState(
    initialConnections.architectureValidationSummary || initialConnections.validationSummary || null,
  );
  const [schematicConversionValidationSummary, setSchematicConversionValidationSummary] = useState(
    initialConnections.conversionValidationSummary || initialConnections.state?.postConversionValidation || null,
  );
  const schematicValidationSummary = useMemo(
    () => mergeSchematicValidationSummaries(
      schematicArchitectureValidationSummary,
      schematicConversionValidationSummary,
    ),
    [schematicArchitectureValidationSummary, schematicConversionValidationSummary],
  );
  const schematicValidationKey = useMemo(
    () => schematicValidationFingerprint(connectionWorkspaceState),
    [connectionWorkspaceState],
  );
  const schematicEvidenceFingerprint = useMemo(
    () => materialEvidenceFingerprint(schematicMaterials),
    [schematicMaterials],
  );
  const hasGeneratedSchematic = useMemo(
    () => schematicStateHasGeneratedContent(connectionWorkspaceState),
    [connectionWorkspaceState],
  );
  const [schematicSafetyNotes, setSchematicSafetyNotes] = useState(
    initialConnections.safetyNotes || [],
  );
  const [schematicAssumptions, setSchematicAssumptions] = useState(
    initialConnections.assumptions || [],
  );
  const [schematicEvidence, setSchematicEvidence] = useState(
    initialConnections.evidence || { ...EMPTY_SCHEMATIC_EVIDENCE },
  );
  const [schematicAuditorState, setSchematicAuditorState] = useState(
    normalizeSchematicAuditorState(
      initialConnections.schematicAuditor
      || initialConnections.state?.schematicAuditor
      || EMPTY_SCHEMATIC_AUDITOR_STATE,
    ),
  );
  const schematicOpenBlockerCount = useMemo(
    () => schematicStructuralBlockerCount(schematicValidationSummary, schematicAuditorState),
    [schematicValidationSummary, schematicAuditorState],
  );
  const [schematicAuditorBusy, setSchematicAuditorBusy] = useState(false);
  const [schematicPrompting, setSchematicPrompting] = useState(false);
  const [schematicAuditorProgress, setSchematicAuditorProgress] = useState([]);
  const [schematicAuditorStartedAt, setSchematicAuditorStartedAt] = useState(null);
  const [schematicAuditorElapsed, setSchematicAuditorElapsed] = useState(0);
  const [schematicAuditorActivityLabel, setSchematicAuditorActivityLabel] = useState("");
  const [schematicReviewStartedAt, setSchematicReviewStartedAt] = useState(null);
  const [schematicReviewElapsed, setSchematicReviewElapsed] = useState(0);
  const [schematicSidebarTab, setSchematicSidebarTab] = useState("components");
  const [architectureSidebarTab, setArchitectureSidebarTab] = useState("bom");
  const [prototypeSidebarTab, setPrototypeSidebarTab] = useState("assembly");
  const [prototypeViewCommand, setPrototypeViewCommand] = useState(null);
  const [schematicFocusRequest, setSchematicFocusRequest] = useState(null);
  const [schematicNetInspector, setSchematicNetInspector] = useState({ nets: [], selectedTrace: null, hiddenNetIds: [], highlightedNetId: "" });
  const schematicNetControllerRef = useRef(null);

  const [viewMode, setViewMode] = useState(() => {
    const stored = bootstrap.activeWorkspace?.activeSection || initialArchitecture.activeSection || "chat";
    const supported = [
      "chat", "overview", "requirements", "system_design", "implementation", "verification", "changes", "project_settings",
      "bom", "build_plan", "architecture", "connections", "virtual_prototype", "software_workspace",
    ];
    if (supported.includes(stored)) return stored;
    return bootstrap.activeWorkspace ? "overview" : "chat";
  });
  const previousWorkspaceShellViewRef = useRef(viewMode);
  const [workspaceShellTransition, setWorkspaceShellTransition] = useState(null);

  useLayoutEffect(() => {
    const previousView = previousWorkspaceShellViewRef.current;
    previousWorkspaceShellViewRef.current = viewMode;
    const transition = deriveWorkspaceShellTransition(previousView, viewMode);
    if (!transition) return undefined;

    setWorkspaceShellTransition({ ...transition, startedAt: Date.now() });
    const timer = window.setTimeout(() => setWorkspaceShellTransition(null), 620);
    return () => window.clearTimeout(timer);
  }, [viewMode]);

  const [chatWorkflowState, setChatWorkflowState] = useState(initialChangeWorkflowMemory);
  const [chatWorkflowAction, setChatWorkflowAction] = useState(null);
  const lastChatWorkflowPreviewRef = useRef(null);
  const [prototypeViewState, setPrototypeViewState] = useState(() =>
    defaultPrototypeViewState(bootstrap.activeWorkspace?.prototypeViewState || initialArchitecture.prototypeViewState || {}),
  );
  const [virtualPrototypeState, setVirtualPrototypeState] = useState(initialPrototype);
  const [softwareWorkspaceState, setSoftwareWorkspaceState] = useState(() => normalizeSoftwareWorkspace(initialSoftwareWorkspace));
  const [softwareWorkspaceGenerating, setSoftwareWorkspaceGenerating] = useState(false);
  const [softwareWorkspaceError, setSoftwareWorkspaceError] = useState("");
  const softwareAutoGenerationAttemptRef = useRef("");
  const [chatConversationStarted, setChatConversationStarted] = useState(false);
  const [tool, setTool] = useState("select");
  const [showGrid, setShowGrid] = useState(true);
  const [selectedId, setSelectedId] = useState(null);
  const [selectedEdge, setSelectedEdge] = useState(null);
  const initialSystemMap = initialArchitecture.systemMap || initialArchitecture.model?.system_map || null;
  const [architectureSystemMap, setArchitectureSystemMap] = useState(() => normalizeSystemMap(initialSystemMap));
  const [architectureViewMode, setArchitectureViewMode] = useState(
    defaultArchitectureViewMode(initialSystemMap, initialArchitecture.architectureViewMode),
  );
  const [selectedSystemMapNodeId, setSelectedSystemMapNodeId] = useState(null);
  const [selectedSystemMapRelationshipId, setSelectedSystemMapRelationshipId] = useState(null);
  const [nodes, setNodes] = useState(initialArchitecture.nodes || INITIAL_NODES);
  const [edges, setEdges] = useState(initialArchitecture.edges || INITIAL_EDGES);
  const [architectureModel, setArchitectureModel] = useState(initialArchitecture.model || null);
  const [resolvingPropagationNode, setResolvingPropagationNode] = useState("");
  const [architectureRevision, setArchitectureRevision] = useState(
    Number(initialArchitecture.architectureRevision || initialArchitecture.model?.architecture_revision || 1),
  );
  const [auditorState, setAuditorState] = useState(
    normalizeAuditorState(initialArchitecture.auditor || EMPTY_AUDITOR_STATE),
  );
  const [auditorBusy, setAuditorBusy] = useState(false);
  const [auditorProgress, setAuditorProgress] = useState([]);
  const [auditorChatStartedAt, setAuditorChatStartedAt] = useState(null);
  const [auditorChatElapsed, setAuditorChatElapsed] = useState(0);
  const [auditorActivityLabel, setAuditorActivityLabel] = useState("");
  const [schematicSourceRevision, setSchematicSourceRevision] = useState(
    Number(initialConnections.schematicSourceRevision || initialConnections.state?.architectureSourceRevision || 0),
  );
  const [schematicSyncStatus, setSchematicSyncStatus] = useState(
    initialConnections.schematicSyncStatus || (initialConnections.state ? "synced" : "not_generated"),
  );
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [queuedArchitecturePrompt, setQueuedArchitecturePrompt] = useState(null);
  const [queuedSchematicPrompt, setQueuedSchematicPrompt] = useState(null);
  const [queuedPrototypePrompt, setQueuedPrototypePrompt] = useState(null);
  const [prototypePrompting, setPrototypePrompting] = useState(false);
  const [workflowSteps, setWorkflowSteps] = useState(initialArchitecture.workflowSteps || []);
  const [workflowStep, setWorkflowStep] = useState(initialArchitecture.workflowStep || 0);
  const [buildOrderOpen, setBuildOrderOpen] = useState(false);
  const [isPromptingArchitecture, setIsPromptingArchitecture] = useState(false);
  const [architecturePromptStartedAt, setArchitecturePromptStartedAt] = useState(null);
  const [architectureElapsedMs, setArchitectureElapsedMs] = useState(0);
  const [architectureProgressEvents, setArchitectureProgressEvents] = useState([]);
  const [architectureTitle, setArchitectureTitle] = useState(initialArchitecture.title || "");
  const [contextMenu, setContextMenu] = useState(null);
  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const [pendingNodePosition, setPendingNodePosition] = useState({ x: 0, y: 0 });
  const [materials, setMaterials] = useState(initialArchitecture.materials || []);
  const [safetyNotes, setSafetyNotes] = useState(initialArchitecture.safetyNotes || []);
  const [assumptions, setAssumptions] = useState(initialArchitecture.assumptions || []);

  const [bomSections, setBomSections] = useState(initialArchitecture.bomSections || {});
  const [validationSummary, setValidationSummary] = useState(
    initialArchitecture.validationSummary || null,
  );
  const [createForm, setCreateForm] = useState({
    label: "",
    type: "MCU",
    pinsText: "",
  });
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sidebarWidth, setSidebarWidth] = useState(() =>
    readStoredNumber(SIDEBAR_WIDTH_KEY, 340, 280, 620),
  );
  const [bomPaneHeight, setBomPaneHeight] = useState(() =>
    readStoredNumber(BOM_PANE_HEIGHT_KEY, 500, 220, 900),
  );
  const [assistantPanelWidth, setAssistantPanelWidth] = useState(() =>
    readStoredNumber(ASSISTANT_WIDTH_KEY, 340, 280, 680),
  );

  const [zoom, setZoom] = useState(initialArchitecture.zoom || 1);
  const [offset, setOffset] = useState(initialArchitecture.offset || { x: 0, y: 0 });
  const [showSupportItems, setShowSupportItems] = useState(
    Boolean(initialArchitecture.showSupportItems),
  );
  const [showConnectionLabels, setShowConnectionLabels] = useState(
    Boolean(initialArchitecture.showConnectionLabels),
  );
  const [legendCollapsed, setLegendCollapsed] = useState(
    Boolean(initialArchitecture.legendCollapsed),
  );
  const [architectureControlsCollapsed, setArchitectureControlsCollapsed] = useState(() => {
    if (typeof window === "undefined") return false;
    return window.localStorage.getItem(ARCH_CONTROLS_COLLAPSED_KEY) === "1";
  });
  const [, forceRender] = useState(0);
  const [viewportReady, setViewportReady] = useState(false);

  const [connectionData, setConnectionData] = useState(initialConnections.connectionData || null);
  const [connectionLoading, setConnectionLoading] = useState(false);
  const [connectionError, setConnectionError] = useState("");
  const [uploadedPdf, setUploadedPdf] = useState(null);

  const selectedNode = nodes.find((node) => node.id === selectedId);
  const canonicalSystemModel = useMemo(
    () => architectureModel?.canonical_model
      || architectureModel?.system_model
      || architectureModel?.systemModel
      || null,
    [architectureModel],
  );
  const systemMap = useMemo(
    () => normalizeSystemMap(architectureSystemMap),
    [architectureSystemMap],
  );
  const systemMapLayout = useMemo(() => layoutSystemMap(systemMap), [systemMap]);
  const systemMapFitNodes = useMemo(() => systemMapNodesForFit(systemMapLayout), [systemMapLayout]);
  const systemMapAvailable = Boolean(
    (systemMapLayout?.map && systemMapLayout.nodes.length)
    || canonicalSystemModel?.requirements?.length
    || canonicalSystemModel?.subsystems?.length
    || canonicalSystemModel?.components?.length,
  );
  const canonicalCompletionGate = architectureModel?.canonical_completion_gate || canonicalSystemModel?.completion_gate || {};
  // architectureAllowsDownstreamGeneration is the single release-policy
  // authority. Do not independently reinterpret evidence labels such as
  // "Unverified" or require a frontend-only lifecycle promotion before users
  // can generate downstream engineering artifacts.
  const architectureArtifactReady = architectureAllowsDownstreamGeneration(architectureModel);
  const architectureDraftReady = architectureAllowsDraftGeneration(architectureModel);
  const architectureBlockerCount = architectureStructuralBlockers(architectureModel).length;
  const schematicConversionReady = architectureDraftReady;
  const prototypeArchitecture = useMemo(() => architectureModel || {
    title: architectureTitle,
    components: nodes,
    materials,
    system_map: architectureSystemMap,
  }, [architectureModel, architectureTitle, nodes, materials, architectureSystemMap]);
  const virtualPrototype = useMemo(
    () => normalizeVirtualPrototype(virtualPrototypeState, prototypeArchitecture, { deriveFallback: false }),
    [virtualPrototypeState, prototypeArchitecture],
  );
  const renderedVirtualPrototype = useMemo(
    () => mergePrototypeWithOverrides(virtualPrototype, prototypeViewState),
    [virtualPrototype, prototypeViewState],
  );
  const selectedPrototypeItem = useMemo(
    () => renderedVirtualPrototype.parts.find((part) => part.id === prototypeViewState.selectedPartId)
      || renderedVirtualPrototype.functional_regions.find((region) => region.id === prototypeViewState.selectedPartId)
      || null,
    [renderedVirtualPrototype, prototypeViewState.selectedPartId],
  );

  useEffect(() => {
    if (architectureViewMode === "system_map" && !systemMapAvailable) {
      setArchitectureViewMode("electrical_detail");
    }
  }, [architectureViewMode, systemMapAvailable]);

  const visibleNodes = useMemo(
    () => graphNodesForDisplay(nodes, showSupportItems),
    [nodes, showSupportItems]
  );
  const visibleNodeIds = useMemo(() => new Set(visibleNodes.map((node) => node.id)), [visibleNodes]);
  const visibleEdges = useMemo(
    () => edges.filter((edge) => visibleNodeIds.has(edge.from) && visibleNodeIds.has(edge.to)),
    [edges, visibleNodeIds]
  );

  const highlightedNodeIds = useMemo(() => {
    if (workflowSteps.length === 0) return new Set();

    const step = workflowSteps[workflowStep];

    if (step?.macro_view) {
      return new Set(nodes.map((node) => node.id));
    }

    return new Set(step?.component_ids || []);
  }, [workflowSteps, workflowStep, nodes]);

  const isMacroView = workflowSteps[workflowStep]?.macro_view === true;
  const semanticDetailMode = zoom >= 0.74 ? "micro" : "macro";
  const renderedHighlightIds = useMemo(
    () => (selectedId ? new Set([selectedId]) : highlightedNodeIds),
    [selectedId, highlightedNodeIds]
  );

  const activeWorkspace = useMemo(
    () => workspaces.find((workspace) => workspace.id === activeWorkspaceId) || null,
    [workspaces, activeWorkspaceId],
  );

  const saveCurrentProjectNow = useCallback(() => {
    if (!activeWorkspaceId) return;
    const now = Date.now();
    setWorkspaces((current) => {
      const next = current.map((workspace) => workspace.id === activeWorkspaceId
        ? { ...workspace, activeSection: viewMode, updatedAt: now }
        : workspace);
      latestWorkspacesRef.current = next;
      const result = saveWorkspaces(next);
      setProjectSaveStatus(result?.ok ? "Saved" : "Save failed");
      return next;
    });
    saveActiveWorkspaceId(activeWorkspaceId);
    window.clearTimeout(projectSaveStatusTimerRef.current);
    projectSaveStatusTimerRef.current = window.setTimeout(() => setProjectSaveStatus(""), 1800);
  }, [activeWorkspaceId, viewMode]);

  const workspaceSummaries = useMemo(
    () =>
      Object.fromEntries(
        workspaces
          .map((workspace) => workspaceSummary(workspace))
          .filter(Boolean)
          .map((summary) => [summary.id, summary]),
      ),
    [workspaces],
  );

  const filteredWorkspaces = useMemo(() => {
    const query = workspaceSearch.trim().toLowerCase();
    return [...workspaces]
      .filter(hasMeaningfulWorkspaceProgress)
      .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
      .filter((workspace) => {
        if (!query) return true;
        return [workspace.title, workspace.sourceConversationTitle]
          .filter(Boolean)
          .join(" ")
          .toLowerCase()
          .includes(query);
      });
  }, [workspaces, workspaceSearch]);

  const resetArchitectureState = useCallback(() => {
    restoringWorkspaceRef.current = true;
    setNodes([]);
    setEdges([]);
    setArchitectureModel(null);
    setArchitectureSystemMap(null);
    setArchitectureRevision(1);
    setAuditorState(normalizeAuditorState(EMPTY_AUDITOR_STATE));
    setAuditorBusy(false);
    setAuditorProgress([]);
    setSchematicSourceRevision(0);
    setSchematicSyncStatus("not_generated");
    setWorkflowSteps([]);
    setWorkflowStep(0);
    setBuildOrderOpen(false);
    setArchitectureTitle("");
    setMaterials([]);
    setBomSections({});
    setSafetyNotes([]);
    setAssumptions([]);
    setValidationSummary(null);
    setSelectedId(null);
    setSelectedEdge(null);
    setSelectedSystemMapNodeId(null);
    setSelectedSystemMapRelationshipId(null);
    setArchitectureViewMode("electrical_detail");
    setVirtualPrototypeState(null);
    setSoftwareWorkspaceState(normalizeSoftwareWorkspace(null));
    setSoftwareWorkspaceGenerating(false);
    setSoftwareWorkspaceError("");
    setPrototypeViewState(defaultPrototypeViewState({}));
    setZoom(1);
    setOffset({ x: 0, y: 0 });
    setShowSupportItems(false);
    setShowConnectionLabels(false);
    setLegendCollapsed(false);
    setArchitectureAssistantMessages(null);
    setArchitectureAssistantMode("agent");
    setSchematicAssistantMessages(null);
    setSchematicAssistantMode("agent");
    setPrototypeAssistantMessages(null);
    setPrototypeAssistantMode("agent");
    setQueuedPrototypePrompt(null);
    setSchematicPatchHistory([]);
    setConnectionWorkspaceState(null);
    setCanonicalSchematicState(null);
    setSchematicGenerationState({
      status: "draft_projection",
      progress: normalizeSchematicGenerationProgress({}, "draft_projection"),
      message: "",
      working: false,
      rootBlockers: [],
    });
    setSchematicTitle("");
    setSchematicMaterials([]);
    setSchematicBomSections({});
    setSchematicArchitectureValidationSummary(null);
    setSchematicConversionValidationSummary(null);
    setSchematicSafetyNotes([]);
    setSchematicAssumptions([]);
    setSchematicEvidence({ ...EMPTY_SCHEMATIC_EVIDENCE });
    setSchematicAuditorState(normalizeSchematicAuditorState(EMPTY_SCHEMATIC_AUDITOR_STATE));
    setSchematicAuditorBusy(false);
    setSchematicAuditorProgress([]);
    setSchematicSidebarTab("components");
    setArchitectureSidebarTab("bom");
    setPrototypeSidebarTab("assembly");
    setPrototypeViewCommand(null);
    setConnectionData(null);
    setChatWorkflowState(normalizeChangeWorkflowMemory());
    requestAnimationFrame(() => {
      restoringWorkspaceRef.current = false;
    });
  }, []);

  const restoreWorkspace = useCallback((workspace, preferredSection = "architecture") => {
    if (!workspace) return;
    restoringWorkspaceRef.current = true;
    const architecture = workspace.architecture || {};
    const connections = workspace.connections || {};

    setActiveWorkspaceId(workspace.id);
    setRequestedChatConversationId(workspace.sourceConversationId || null);
    setNodes(Array.isArray(architecture.nodes) ? architecture.nodes : []);
    setEdges(Array.isArray(architecture.edges) ? architecture.edges : []);
    setArchitectureModel(architecture.model || null);
    const restoredSystemMap = architecture.systemMap || architecture.model?.system_map || null;
    setArchitectureSystemMap(normalizeSystemMap(restoredSystemMap));
    setArchitectureViewMode(
      defaultArchitectureViewMode(restoredSystemMap, architecture.architectureViewMode),
    );
    setPrototypeViewState(defaultPrototypeViewState(workspace.prototypeViewState || architecture.prototypeViewState || {}));
    setVirtualPrototypeState(workspace.virtualPrototype || architecture.virtualPrototype || architecture.model?.virtual_prototype || null);
    setSoftwareWorkspaceState(normalizeSoftwareWorkspace(workspace.softwareWorkspace || null));
    setSoftwareWorkspaceGenerating(false);
    setSoftwareWorkspaceError("");
    setSelectedSystemMapNodeId(null);
    setSelectedSystemMapRelationshipId(null);
    setArchitectureRevision(Number(architecture.architectureRevision || architecture.model?.architecture_revision || 1));
    setAuditorState(normalizeAuditorState(architecture.auditor || EMPTY_AUDITOR_STATE));
    setAuditorBusy(false);
    setAuditorProgress([]);
    setSchematicSourceRevision(Number(connections.schematicSourceRevision || connections.state?.architectureSourceRevision || 0));
    setSchematicSyncStatus(connections.schematicSyncStatus || (connections.state ? "synced" : "not_generated"));
    setWorkflowSteps(Array.isArray(architecture.workflowSteps) ? architecture.workflowSteps : []);
    setWorkflowStep(Number.isFinite(architecture.workflowStep) ? architecture.workflowStep : 0);
    setBuildOrderOpen(false);
    setArchitectureTitle(architecture.title || "");
    setMaterials(Array.isArray(architecture.materials) ? architecture.materials : []);
    setBomSections(architecture.bomSections || {});
    setSafetyNotes(Array.isArray(architecture.safetyNotes) ? architecture.safetyNotes : []);
    setAssumptions(Array.isArray(architecture.assumptions) ? architecture.assumptions : []);
    setValidationSummary(architecture.validationSummary || null);
    setZoom(Number.isFinite(architecture.zoom) ? architecture.zoom : 1);
    setOffset(architecture.offset || { x: 0, y: 0 });
    setShowSupportItems(Boolean(architecture.showSupportItems));
    setShowConnectionLabels(Boolean(architecture.showConnectionLabels));
    setLegendCollapsed(Boolean(architecture.legendCollapsed));
    setArchitectureAssistantMessages(
      Array.isArray(architecture.assistantMessages) ? architecture.assistantMessages : null,
    );
    setArchitectureAssistantMode(architecture.assistantMode === "advisor" ? "advisor" : "agent");
    setSchematicAssistantMessages(
      Array.isArray(connections.assistantMessages) ? connections.assistantMessages : null,
    );
    setSchematicAssistantMode(connections.assistantMode === "advisor" ? "advisor" : "agent");
    setPrototypeAssistantMessages(
      Array.isArray(workspace.prototypeAssistantMessages) ? workspace.prototypeAssistantMessages : null,
    );
    setPrototypeAssistantMode(["agent", "advisor", "cad"].includes(workspace.prototypeAssistantMode) ? workspace.prototypeAssistantMode : "agent");
    setChatWorkflowState(normalizeChangeWorkflowMemory(workspace.changeWorkflow || {}));
    setSchematicPatchHistory(normalizeSchematicPatchHistory(
      connections.patchHistory || connections.state?.schematicPatchHistory || [],
    ));
    setConnectionWorkspaceState(connections.state || null);
    const restoredCanonicalSchematic = canonicalSchematicStateFromConnections(connections);
    setCanonicalSchematicState(restoredCanonicalSchematic);
    setSchematicGenerationState({
      status: normalizeSchematicGenerationStatus(
        connections.generation?.status
          || connections.state?.schematicGenerationStatus
          || (restoredCanonicalSchematic ? "complete_reviewable" : "draft_projection"),
      ),
      progress: normalizeSchematicGenerationProgress(
        connections.generation?.progress || connections.state?.schematicGenerationProgress || {},
        restoredCanonicalSchematic ? "complete_reviewable" : "draft_projection",
      ),
      message: String(connections.generation?.message || connections.state?.candidateMessage || ""),
      working: connections.state?.workingSchematicCandidate === true,
      rootBlockers: normalizeSchematicRootBlockers(
        connections.generation?.rootBlockers
          || connections.generation?.root_blockers
          || connections.state?.schematicRootBlockers
          || [],
      ),
    });
    setSchematicTitle(connections.title || architecture.title || workspace.title || "");
    setSchematicMaterials(Array.isArray(connections.materials) ? connections.materials : architecture.materials || []);
    setSchematicBomSections(connections.bomSections || architecture.bomSections || {});
    setSchematicArchitectureValidationSummary(
      connections.architectureValidationSummary || architecture.validationSummary || connections.validationSummary || null,
    );
    setSchematicConversionValidationSummary(
      connections.conversionValidationSummary || connections.state?.postConversionValidation || null,
    );
    setSchematicSafetyNotes(Array.isArray(connections.safetyNotes) ? connections.safetyNotes : architecture.safetyNotes || []);
    setSchematicAssumptions(Array.isArray(connections.assumptions) ? connections.assumptions : architecture.assumptions || []);
    setSchematicEvidence(connections.evidence || { ...EMPTY_SCHEMATIC_EVIDENCE });
    setSchematicAuditorState(normalizeSchematicAuditorState(
      connections.schematicAuditor || connections.state?.schematicAuditor || EMPTY_SCHEMATIC_AUDITOR_STATE,
    ));
    setSchematicAuditorBusy(false);
    setSchematicAuditorProgress([]);
    setSchematicSidebarTab("components");
    setPrototypeSidebarTab("assembly");
    setConnectionData(connections.connectionData || connections.state?.connectionData || null);
    setSelectedId(null);
    setSelectedEdge(null);
    setViewMode(preferredSection || workspace.activeSection || architecture.activeSection || "architecture");

    requestAnimationFrame(() => {
      restoringWorkspaceRef.current = false;
    });
  }, []);

  const openWorkspace = useCallback(
    (workspaceId, preferredSection = "architecture") => {
      const workspace = workspaces.find((item) => item.id === workspaceId);
      if (!workspace) return;
      restoreWorkspace(workspace, preferredSection);
    },
    [workspaces, restoreWorkspace],
  );

  const ensureWorkspace = useCallback(
    ({
      title = "Untitled hardware project",
      sourceConversationId = null,
      sourceConversationTitle = "",
      forceNew = false,
    } = {}) => {
      let existing = null;
      if (!forceNew && activeWorkspace) {
        const sourceMatches =
          !sourceConversationId ||
          !activeWorkspace.sourceConversationId ||
          activeWorkspace.sourceConversationId === sourceConversationId;
        if (sourceMatches) existing = activeWorkspace;
      }

      if (!forceNew && !existing && sourceConversationId) {
        existing =
          workspaces.find(
            (workspace) =>
              workspace.sourceConversationId === sourceConversationId &&
              !workspace.sections?.architecture &&
              !workspace.architecture?.nodes?.length &&
              !workspace.connections?.hasProgress,
          ) || null;
      }

      if (existing) {
        setActiveWorkspaceId(existing.id);
        setWorkspaces((current) =>
          current.map((workspace) =>
            workspace.id === existing.id
              ? {
                  ...workspace,
                  sourceConversationId: sourceConversationId || workspace.sourceConversationId,
                  sourceConversationTitle:
                    sourceConversationTitle || workspace.sourceConversationTitle,
                  sections: {
                    ...workspace.sections,
                    chat: Boolean(sourceConversationId) || workspace.sections?.chat,
                  },
                  updatedAt: Date.now(),
                }
              : workspace,
          ),
        );
        return existing.id;
      }

      const workspace = createWorkspace({
        id: makeWorkspaceId(),
        title: sourceConversationTitle || title,
        sourceConversationId,
        sourceConversationTitle,
      });
      setWorkspaces((current) => [workspace, ...current]);
      setActiveWorkspaceId(workspace.id);
      return workspace.id;
    },
    [workspaces, activeWorkspace],
  );

  const createNewArchitectureWorkspace = useCallback(() => {
    resetArchitectureState();
    setActiveWorkspaceId(null);
    setRequestedChatConversationId(null);
    setViewMode("architecture");
    setSidebarOpen(true);
  }, [resetArchitectureState]);

  const createNewUnifiedProject = useCallback(() => {
    resetArchitectureState();
    setActiveWorkspaceId(null);
    setRequestedChatConversationId(null);
    setSidebarOpen(false);
    setAssistantOpen(false);
    setChatWorkflowState(normalizeChangeWorkflowMemory());
    setViewMode("chat");
    setChatWorkflowAction({
      id: `new-project-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      action: "new_project",
    });
  }, [resetArchitectureState]);

  const confirmDeleteWorkspace = useCallback(() => {
    const workspaceId = pendingWorkspaceDeleteId;
    if (!workspaceId) return;
    const target = workspaces.find((workspace) => workspace.id === workspaceId) || null;
    const linkedConversationId = target?.sourceConversationId || null;
    const workspaceIds = new Set(
      linkedConversationId
        ? workspaces.filter((workspace) => workspace.sourceConversationId === linkedConversationId).map((workspace) => workspace.id)
        : [workspaceId],
    );
    setWorkspaces((current) => {
      const next = current.filter((workspace) => !workspaceIds.has(workspace.id));
      saveWorkspaces(next);
      return next;
    });
    setWorkspaceLinkEvent({
      id: makeWorkspaceId("link_event"),
      type: "delete-project",
      workspaceIds: [...workspaceIds],
      conversationId: linkedConversationId,
    });
    setPendingWorkspaceDeleteId(null);
    if (workspaceIds.has(activeWorkspaceId)) {
      setActiveWorkspaceId(null);
      saveActiveWorkspaceId(null);
      setRequestedChatConversationId(null);
      resetArchitectureState();
      setViewMode("project_library");
    }
  }, [pendingWorkspaceDeleteId, activeWorkspaceId, resetArchitectureState, workspaces]);

  const confirmDelinkWorkspace = useCallback(() => {
    const workspaceId = pendingWorkspaceDelinkId;
    if (!workspaceId) return;
    setWorkspaces((current) =>
      current.map((workspace) =>
        workspace.id === workspaceId
          ? {
              ...workspace,
              sourceConversationId: null,
              sourceConversationTitle: "",
              sections: { ...workspace.sections, chat: false },
              hasProgress: true,
              updatedAt: Date.now(),
            }
          : workspace,
      ),
    );
    setWorkspaceLinkEvent({ id: makeWorkspaceId("link_event"), type: "unlink-workspace", workspaceId });
    if (workspaceId === activeWorkspaceId) setRequestedChatConversationId(null);
    setPendingWorkspaceDelinkId(null);
  }, [pendingWorkspaceDelinkId, activeWorkspaceId]);

  const renameWorkspace = useCallback((nextTitle) => {
    const workspaceId = pendingWorkspaceRenameId;
    if (!workspaceId) return;
    const target = workspaces.find((workspace) => workspace.id === workspaceId) || null;
    const linkedConversationId = target?.sourceConversationId || null;
    const linkedWorkspaceIds = linkedConversationId
      ? new Set(
          workspaces
            .filter((workspace) => workspace.sourceConversationId === linkedConversationId)
            .map((workspace) => workspace.id),
        )
      : new Set([workspaceId]);

    setWorkspaces((current) =>
      renameLinkedWorkspaceGroup(current, { workspaceId, title: nextTitle }),
    );
    if (linkedWorkspaceIds.has(activeWorkspaceId)) {
      setArchitectureTitle(nextTitle);
      setSchematicTitle(nextTitle);
    }
    if (linkedConversationId) {
      setWorkspaceLinkEvent({
        id: makeWorkspaceId("link_event"),
        type: "rename-conversation",
        conversationId: linkedConversationId,
        title: nextTitle,
      });
    }
    setPendingWorkspaceRenameId(null);
  }, [pendingWorkspaceRenameId, activeWorkspaceId, workspaces]);

  const handleConversationSelected = useCallback(
    ({ conversationId, workspaceId }) => {
      setRequestedChatConversationId(conversationId || null);
      if (workspaceId) {
        openWorkspace(workspaceId, "chat");
        return;
      }
      setActiveWorkspaceId(null);
      resetArchitectureState();
      setViewMode("chat");
    },
    [openWorkspace, resetArchitectureState],
  );

  const detachConversationFromWorkspaces = useCallback((conversationId, workspaceIds = []) => {
    const idSet = new Set(workspaceIds || []);
    setWorkspaces((current) =>
      current
        .map((workspace) => {
          const matches =
            idSet.has(workspace.id) ||
            (conversationId && workspace.sourceConversationId === conversationId);
          if (!matches) return workspace;
          const next = {
            ...workspace,
            sourceConversationId: null,
            sourceConversationTitle: "",
            sections: { ...workspace.sections, chat: false },
            updatedAt: Date.now(),
          };
          const hasOtherSections = next.sections.architecture || next.sections.connections;
          return hasOtherSections ? { ...next, hasProgress: true } : null;
        })
        .filter(Boolean),
    );
  }, []);

  const handleConversationDeleted = useCallback(({ conversationId, workspaceIds = [], workspaceId = null }) => {
    detachConversationFromWorkspaces(
      conversationId,
      workspaceIds.length ? workspaceIds : workspaceId ? [workspaceId] : [],
    );
  }, [detachConversationFromWorkspaces]);

  const handleConversationDelinked = useCallback(({ conversationId, workspaceIds = [] }) => {
    detachConversationFromWorkspaces(conversationId, workspaceIds);
  }, [detachConversationFromWorkspaces]);

  const handleConversationRenamed = useCallback(({ conversationId, title }) => {
    setWorkspaces((current) =>
      renameLinkedWorkspaceGroup(current, { conversationId, title }),
    );
    if (activeWorkspace?.sourceConversationId === conversationId) {
      setArchitectureTitle(title);
    }
  }, [activeWorkspace]);

  const openLibraryConversation = useCallback((conversationId) => {
    if (!conversationId) return;
    setRequestedChatConversationId(conversationId);
    setViewMode("chat");
  }, []);

  const confirmDeleteLibraryConversation = useCallback(() => {
    const conversationId = pendingLibraryConversationDeleteId;
    if (!conversationId) return;
    setWorkspaceLinkEvent({
      id: makeWorkspaceId("link_event"),
      type: "delete-conversation",
      conversationId,
    });
    if (requestedChatConversationId === conversationId) setRequestedChatConversationId(null);
    setPendingLibraryConversationDeleteId(null);
  }, [pendingLibraryConversationDeleteId, requestedChatConversationId]);

  const startSidebarResize = useCallback((event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const startX = event.clientX;
    const startWidth = sidebarWidth;
    const move = (moveEvent) => {
      setSidebarWidth(clamp(startWidth + moveEvent.clientX - startX, 280, 620));
    };
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      document.body.classList.remove("is-resizing-panel");
    };
    document.body.classList.add("is-resizing-panel");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop, { once: true });
  }, [sidebarWidth]);

  const startBomPaneResize = useCallback((event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const bounds = architectureSidebarRef.current?.getBoundingClientRect();
    if (!bounds) return;
    const move = (moveEvent) => {
      const available = Math.max(420, bounds.height - 190);
      setBomPaneHeight(clamp(moveEvent.clientY - bounds.top - 14, 220, available));
    };
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      document.body.classList.remove("is-resizing-row");
    };
    document.body.classList.add("is-resizing-row");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop, { once: true });
  }, []);

  const formatElapsed = useCallback((ms) => {
    const totalSeconds = Math.max(0, Math.floor(ms / 1000));
    const minutes = String(Math.floor(totalSeconds / 60)).padStart(2, "0");
    const seconds = String(totalSeconds % 60).padStart(2, "0");
    return `${minutes}:${seconds}`;
  }, []);

  const resetArchitectureProgress = useCallback(() => {
    const now = Date.now();

    architecturePromptStartedAtRef.current = now;
    setArchitecturePromptStartedAt(now);
    setArchitectureElapsedMs(0);
    setArchitectureProgressEvents([
      {
        id: `progress-${now}-0`,
        atMs: 0,
        label: "Starting architecture request",
        status: "active",
      },
    ]);
  }, []);

  const appendArchitectureProgress = useCallback((label, status = "done") => {
    const now = Date.now();

    setArchitectureProgressEvents((events) => {
      const startedAt = architecturePromptStartedAtRef.current || now;
      return [
        ...events,
        {
          id: `progress-${now}-${events.length}`,
          atMs: now - startedAt,
          label,
          status,
        },
      ];
    });
  }, []);

  const handlePromptingArchitectureChange = useCallback(
    (prompting) => {
      // Ignore duplicate reports from the child effect.
      if (promptingStateRef.current === prompting) {
        return;
      }

      promptingStateRef.current = prompting;
      setIsPromptingArchitecture(prompting);

      if (prompting) {
        resetArchitectureProgress();
        return;
      }

      setArchitectureProgressEvents((events) => {
        const now = Date.now();
        const startedAt =
          architecturePromptStartedAtRef.current || now;

        // Avoid adding duplicate completion entries.
        if (
          events.some((event) =>
            String(event.id || "").endsWith("-complete")
          )
        ) {
          return events;
        }

        return [
          ...events,
          {
            id: `progress-${now}-complete`,
            atMs: now - startedAt,
            label: "Complete",
            status: "done",
          },
        ];
      });
    },
    [resetArchitectureProgress]
  );

  const fitViewToNodes = useCallback((nextNodes) => {
    if (!nextNodes.length || !viewportRef.current) return;

    const bounds = nextNodes.map((node) => {
      const size = getNodeDimensions(node);
      return {
        left: node.x - size.width / 2,
        right: node.x + size.width / 2,
        top: node.y - size.height / 2,
        bottom: node.y + size.height / 2,
      };
    });
    const paddingX = 96;
    const paddingY = 112;
    const minX = Math.min(...bounds.map((bound) => bound.left)) - paddingX;
    const maxX = Math.max(...bounds.map((bound) => bound.right)) + paddingX;
    const minY = Math.min(...bounds.map((bound) => bound.top)) - paddingY;
    const maxY = Math.max(...bounds.map((bound) => bound.bottom)) + paddingY;
    const worldW = maxX - minX;
    const worldH = maxY - minY;
    const rect = viewportRef.current.getBoundingClientRect();
    const rightInset = assistantOpen ? Math.min(assistantPanelWidth, rect.width * 0.5) : 0;
    const bottomInset = workflowSteps.length > 0 ? 78 : 20;
    const usableWidth = Math.max(260, rect.width - rightInset - 28);
    const usableHeight = Math.max(220, rect.height - bottomInset - 28);
    const nextZoom = clamp(Math.min(usableWidth / worldW, usableHeight / worldH) * 0.94, 0.25, 1.15);
    const centerX = (minX + maxX) / 2;
    const centerY = (minY + maxY) / 2;

    setZoom(nextZoom);
    setOffset({
      x: -rightInset / 2 - centerX * nextZoom,
      y: -bottomInset / 2 - centerY * nextZoom,
    });
  }, [assistantOpen, assistantPanelWidth, workflowSteps.length]);

  const applyArchitecture = useCallback(
    (architecture, reviewResult = null) => {
      const nextRevision = Number(architecture?.architecture_revision)
        || (architectureModel || nodes.length ? architectureRevision + 1 : 1);
      const workspaceArchitecture = markArchitectureWorking(architecture, { revision: nextRevision });
      if (!workspaceArchitecture) {
        console.error("Architecture response did not contain a usable graph.", architecture);
        return false;
      }
      const { components: rawComponents, edges: newEdges, workflowSteps: steps, title, bom, diagnostics } =
        architectureToCanvas(workspaceArchitecture);

      const components = rawComponents;

      console.log("ARCHITECTURE RAW", workspaceArchitecture);
      console.log("CANVAS COMPONENTS", components);
      console.log("CANVAS EDGES", newEdges);
      if (diagnostics?.missingEdgeEndpoints?.length) {
        console.warn("Architecture graph missing edge endpoints", diagnostics.missingEdgeEndpoints);
      }
      if (diagnostics?.skippedEdges?.length || diagnostics?.backendSkippedEdges?.length) {
        console.warn("Architecture graph skipped edges", {
          frontend: diagnostics.skippedEdges || [],
          backend: diagnostics.backendSkippedEdges || [],
        });
      }
      if (diagnostics?.isolatedVisibleNodes?.length) {
        console.warn("Architecture graph visible nodes with degree 0", diagnostics.isolatedVisibleNodes);
      }
      if (diagnostics?.edgeDegreeMap) {
        console.log("Architecture graph edge degree map", diagnostics.edgeDegreeMap);
      }

      const nextValidationSummary = summarizeArchitectureValidation(workspaceArchitecture);
      const initialAuditorState = reviewResult
        ? auditorStateFromReviewResult(EMPTY_AUDITOR_STATE, reviewResult)
        : normalizeAuditorState(EMPTY_AUDITOR_STATE);
      const nextArchitectureModel = { ...workspaceArchitecture, architecture_revision: nextRevision };
      // Virtual Prototype is generated explicitly from System Design. Architecture generation
      // must never silently replace the independent physical artifact.
      delete nextArchitectureModel.virtual_prototype;
      const nextSystemMap = normalizeSystemMap(nextArchitectureModel.system_map);
      const nextArchitectureViewMode = hasUsefulSystemMap(nextSystemMap) ? "system_map" : "electrical_detail";
      const normalSteps = Array.isArray(steps) ? steps : [];
      const macroViewStep = {
        order: normalSteps.length + 1,
        title: "Macro View",
        goal: "See the full system at once.",
        description:
          "All major components and connections are highlighted together so you can understand the full setup before building.",
        component_ids: components.map((component) => component.id),
        material_ids: (workspaceArchitecture?.materials || [])
          .map((material) => material.id)
          .filter(Boolean),
        connections_to_make: [],
        test: "Confirm that the complete system flow makes sense before wiring.",
        macro_view: true,
      };
      const nextWorkflowSteps = components.length > 0 ? [...normalSteps, macroViewStep] : normalSteps;
      const now = Date.now();
      const architectureSnapshot = {
        nodes: stripFileReferences(components),
        edges: stripFileReferences(newEdges),
        model: stripFileReferences(nextArchitectureModel),
        systemMap: stripFileReferences(nextSystemMap),

        architectureViewMode: nextArchitectureViewMode,
        activeSection: viewMode,
        architectureRevision: nextRevision,
        auditor: stripFileReferences(initialAuditorState),
        workflowSteps: stripFileReferences(nextWorkflowSteps),
        workflowStep: 0,
        title,
        materials: stripFileReferences(workspaceArchitecture?.materials || []),
        bomSections: stripFileReferences(bom || {}),
        safetyNotes: stripFileReferences(workspaceArchitecture?.safety_notes || []),
        assumptions: stripFileReferences(workspaceArchitecture?.assumptions || []),
        validationSummary: stripFileReferences(nextValidationSummary),
        zoom,
        offset,
        showSupportItems,
        showConnectionLabels,
        legendCollapsed,
        assistantMessages: stripFileReferences(architectureAssistantMessages || []),
        assistantMode: architectureAssistantMode,
        savedAt: now,
      };
      const workspaceId = ensureWorkspace({ title: title || "Untitled architecture" });
      setWorkspaces((current) => {
        const next = current.map((workspace) =>
          workspace.id === workspaceId
            ? mergeArchitectureSnapshot(workspace, architectureSnapshot, { timestamp: now })
            : workspace,
        );
        // Persist the completed generation payload in the same state transaction.  This avoids
        // a name-only workspace being written by a stale post-stream render.
        saveWorkspaces(next);
        return next;
      });

      setNodes(components);
      setEdges(newEdges);
      setArchitectureModel(nextArchitectureModel);
      setArchitectureSystemMap(nextSystemMap);
      setArchitectureViewMode(nextArchitectureViewMode);

      setSelectedSystemMapNodeId(null);
      setSelectedSystemMapRelationshipId(null);
      setArchitectureRevision(nextRevision);
      setAuditorState(initialAuditorState);
      setAuditorProgress([]);
      if (schematicStateHasGeneratedContent(connectionWorkspaceState)) {
        setSchematicSyncStatus("out_of_date");
      }

      setWorkflowSteps(nextWorkflowSteps);
      setWorkflowStep(0);
      setBuildOrderOpen(false);
      setArchitectureTitle(title);
      setMaterials(workspaceArchitecture?.materials || []);
      setBomSections(bom || {});
      setSafetyNotes(workspaceArchitecture?.safety_notes || []);
      setAssumptions(workspaceArchitecture?.assumptions || []);

      setValidationSummary(nextValidationSummary);

      setSelectedId(null);
      setViewMode("architecture");

      requestAnimationFrame(() => {
        const nextLayout = layoutSystemMap(nextSystemMap);
        fitViewToNodes(
          nextArchitectureViewMode === "system_map"
            ? systemMapNodesForFit(nextLayout)
            : graphNodesForDisplay(components, showSupportItems),
        );
      });
      return true;
    },
    [
      fitViewToNodes,
      showSupportItems,
      ensureWorkspace,
      architectureModel,
      architectureRevision,
      nodes.length,
      connectionWorkspaceState,
      zoom,
      offset,
      showConnectionLabels,
      legendCollapsed,
      architectureAssistantMessages,
      architectureAssistantMode,
    ]
  );


  const applySystemPatchResult = useCallback((payload, preview = null) => {
    const architecture = payload?.architecture;
    if (!payload?.ok || !architecture || typeof architecture !== "object") {
      throw new Error(payload?.error || "The approved system patch did not return an architecture.");
    }

    const converted = architectureToCanvas(architecture);
    const nextRevision = Number(
      payload.design_revision_after || architecture.architecture_revision || architectureRevision,
    ) || architectureRevision;
    const nextArchitectureModel = { ...architecture, architecture_revision: nextRevision };
    const nextSystemMap = normalizeSystemMap(nextArchitectureModel.system_map);
    const nextNodes = mergePatchedCanvasNodes(nodes, converted.components || []);
    const nextEdges = converted.edges || [];
    const affectedIds = new Set([
      ...affectedSystemPatchNodeIds(preview),
      ...(payload?.diff?.system_node_ids_changed || []),
      ...(payload?.diff?.component_ids_changed || []),
    ]);
    const firstSystemNode = (nextSystemMap.nodes || []).find((node) => affectedIds.has(node.id));
    const firstComponentId = (payload?.diff?.component_ids_changed || []).find((id) =>
      nextNodes.some((node) => node.id === id),
    ) || (firstSystemNode ? resolveCanonicalComponentId(firstSystemNode, nextNodes) : null);

    setArchitectureModel(nextArchitectureModel);
    setArchitectureSystemMap(nextSystemMap);
    setArchitectureRevision(nextRevision);
    setNodes(nextNodes);
    setEdges(nextEdges);
    setArchitectureTitle(converted.title || architecture.title || architectureTitle);
    setMaterials(Array.isArray(architecture.materials) ? architecture.materials : materials);
    setBomSections(converted.bom || bomSections);
    setSafetyNotes(Array.isArray(architecture.safety_notes) ? architecture.safety_notes : safetyNotes);
    setAssumptions(Array.isArray(architecture.assumptions) ? architecture.assumptions : assumptions);
    setValidationSummary(summarizeArchitectureValidation(
      payload?.validation?.electrical_after || architecture,
    ));

    const synchronized = payload?.synchronized_artifacts || null;
    const synchronizedSchematicEnvelope = synchronized?.schematic || null;
    const synchronizedPrototypeEnvelope = synchronized?.virtual_prototype || null;
    const synchronizedSoftwareEnvelope = synchronized?.software_workspace || null;
    const synchronizedSchematic = synchronizedSchematicEnvelope?.artifact;
    const synchronizedPrototype = synchronizedPrototypeEnvelope?.artifact;
    const synchronizedSoftware = synchronizedSoftwareEnvelope?.artifact;
    if (synchronizedSchematic && typeof synchronizedSchematic === "object") {
      setConnectionWorkspaceState((current) =>
        mergeSchematicStateManualPositions(current, synchronizedSchematic),
      );
      if (synchronizedSchematic.connectionData) setConnectionData(synchronizedSchematic.connectionData);
      const schematicStatus = String(synchronizedSchematicEnvelope?.status || "");
      setSchematicSyncStatus(
        schematicStatus.startsWith("synchronized") ? "synced" : "out_of_date",
      );
    }
    if (synchronizedPrototype && typeof synchronizedPrototype === "object") {
      setVirtualPrototypeState(normalizeVirtualPrototype(synchronizedPrototype, nextArchitectureModel, { deriveFallback: false }));
    }
    if (synchronizedSoftware && typeof synchronizedSoftware === "object") {
      setSoftwareWorkspaceState(normalizeSoftwareWorkspace(synchronizedSoftware));
      setSoftwareWorkspaceError("");
    }

    if (Array.isArray(architecture.workflow_steps) && architecture.workflow_steps.length) {
      setWorkflowSteps((current) => {
        const macro = current.find((step) => step?.macro_view);
        return macro
          ? [...architecture.workflow_steps, { ...macro, order: architecture.workflow_steps.length + 1 }]
          : architecture.workflow_steps;
      });
    }

    const schematicArtifact = architecture?.artifact_statuses?.schematic;
    const schematicAffected = ["stale", "requires_regeneration", "requires_review", "blocked"]
      .includes(schematicArtifact?.status);
    if (
      (!synchronizedSchematic || synchronizedSchematicEnvelope?.status === "requires_regeneration")
      && schematicAffected
      && schematicStateHasGeneratedContent(connectionWorkspaceState)
    ) {
      // The system patch never replaces the editable schematic. It only marks the existing
      // artifact out of date until a focused schematic patch is explicitly reviewed.
      setSchematicSyncStatus("out_of_date");
    }

    setSelectedSystemMapNodeId(firstSystemNode?.id || null);
    setSelectedSystemMapRelationshipId(null);
    setSelectedId(firstComponentId || null);
    setViewMode("architecture");

    requestAnimationFrame(() => fitViewToNodes(
      architectureViewMode === "system_map" && hasUsefulSystemMap(nextSystemMap)
        ? systemMapNodesForFit(layoutSystemMap(nextSystemMap))
        : graphNodesForDisplay(nextNodes, showSupportItems),
    ));
  }, [
    architectureRevision,
    architectureTitle,
    architectureViewMode,
    assumptions,
    bomSections,
    connectionWorkspaceState,
    fitViewToNodes,
    materials,
    nodes,
    safetyNotes,
    showSupportItems,
  ]);

  const currentArchitectureForAudit = useCallback(() => architectureForAudit({
    architectureModel,
    nodes,
    edges,
    materials,
    title: architectureTitle,
    assumptions,
    safetyNotes,
    revision: architectureRevision,
  }), [architectureModel, nodes, edges, materials, architectureTitle, assumptions, safetyNotes, architectureRevision]);

  const downstreamSchematicState = useMemo(
    () => downstreamCanonicalSchematic(connectionWorkspaceState, canonicalSchematicState),
    [connectionWorkspaceState, canonicalSchematicState],
  );
  const pcbReadinessReport = useMemo(
    () => buildPcbReadinessReport(downstreamSchematicState || {}, currentArchitectureForAudit()),
    [downstreamSchematicState, currentArchitectureForAudit],
  );

  const markDerivedArtifactCurrent = useCallback((artifactId, reason = "", metadata = {}) => {
    const normalizedId = String(artifactId || "").trim();
    if (!normalizedId) return;
    const canonicalArtifactId = normalizedId === "software_workspace" ? "firmware_workspace" : normalizedId;
    const suppliedManifest = metadata.manifest && typeof metadata.manifest === "object" ? metadata.manifest : {};
    const updatedAt = new Date().toISOString();
    const requestedRevision = Number(
      metadata.sourceRevision || suppliedManifest.source_revision || metadata.systemRevision || architectureRevision || 1,
    ) || 1;
    const artifactRevisionId = String(
      metadata.artifactRevisionId || suppliedManifest.artifact_revision_id || `ui:${canonicalArtifactId}:${requestedRevision}:${Date.now()}`,
    );

    const updatePropagationGraph = (value, { canonicalRevision, sourceSystemRevisionId, isCurrent, statusReason }) => {
      const graph = value && typeof value === "object" && !Array.isArray(value) ? value : null;
      if (!graph || !Array.isArray(graph.nodes)) return graph;
      let matched = false;
      const nodes = graph.nodes.map((node) => {
        if (!node || typeof node !== "object") return node;
        const nodeArtifact = String(node.artifact_type || "").toLowerCase();
        const isMatch = nodeArtifact === canonicalArtifactId
          || (canonicalArtifactId === "firmware_workspace" && ["software_workspace", "firmware_configuration"].includes(nodeArtifact));
        if (!isMatch) return { ...node };
        matched = true;
        return {
          ...node,
          status: isCurrent ? "regenerated" : "stale",
          resolution: isCurrent ? "regenerated" : "pending_regeneration",
          terminal: Boolean(isCurrent),
          reason: statusReason,
          source_revision: requestedRevision,
          target_revision: canonicalRevision,
          artifact_revision_id: artifactRevisionId,
          system_revision_id: sourceSystemRevisionId,
          allowed_resolutions: isCurrent ? [] : ["regenerated", "unresolved"],
          resolved_at: isCurrent ? updatedAt : "",
          resolved_by: isCurrent ? "artifact_generator" : "",
        };
      });
      if (!matched) return { ...graph, nodes };
      const affected = nodes.filter((node) => node?.affected && node?.node_type !== "change");
      const pending = affected.filter((node) => !node?.terminal);
      const unresolved = affected.filter((node) => node?.resolution === "unresolved");
      const complete = pending.length === 0;
      const allCurrent = complete && unresolved.length === 0 && affected.every((node) =>
        ["applied", "recalculated", "regenerated", "accepted_unchanged"].includes(String(node?.resolution || "")),
      );
      return {
        ...graph,
        nodes,
        summary: {
          ...(graph.summary || {}),
          state: complete ? (unresolved.length ? "resolved_with_unresolved" : "resolved") : "pending",
          complete,
          all_current: allCurrent,
          affected_count: affected.length,
          resolved_count: affected.length - pending.length,
          pending_count: pending.length,
          unresolved_count: unresolved.length,
          pending_node_ids: pending.map((node) => node.id),
          unresolved_node_ids: unresolved.map((node) => node.id),
        },
        updated_at: updatedAt,
      };
    };

    const markArchitectureModel = (current) => {
      if (!current || typeof current !== "object") return current;
      const systemModelKey = current.system_model ? "system_model" : current.systemModel ? "systemModel" : "system_model";
      const systemModel = current[systemModelKey] && typeof current[systemModelKey] === "object"
        ? current[systemModelKey]
        : {};
      const canonicalRevision = Number(systemModel.revision || current.system_revision || current.architecture_revision || architectureRevision || 1) || 1;
      const sourceRevision = requestedRevision;
      const exactRevision = Array.isArray(systemModel.system_revisions)
        ? systemModel.system_revisions.find((item) => Number(item?.revision || 0) === sourceRevision)
        : null;
      const sourceSystemRevisionId = String(
        metadata.systemRevisionId
          || suppliedManifest.system_revision_id
          || (sourceRevision === canonicalRevision ? systemModel.system_revision_id : exactRevision?.system_revision_id)
          || "",
      );
      const isCurrent = sourceRevision === canonicalRevision
        && (!systemModel.system_revision_id || !sourceSystemRevisionId || sourceSystemRevisionId === systemModel.system_revision_id);
      const statusToken = isCurrent ? "current" : "stale";
      const statusReason = reason || (isCurrent
        ? `Generated from canonical system revision ${sourceRevision}.`
        : `Generated from system revision ${sourceRevision}; project is now on revision ${canonicalRevision}.`);
      const currentStatuses = current.artifact_statuses && typeof current.artifact_statuses === "object"
        ? current.artifact_statuses
        : {};
      const synchronizationState = current.synchronization_state && typeof current.synchronization_state === "object"
        ? current.synchronization_state
        : {};
      const artifactStates = synchronizationState.artifacts && typeof synchronizationState.artifacts === "object" && !Array.isArray(synchronizationState.artifacts)
        ? synchronizationState.artifacts
        : {};
      const nextStatuses = {
        ...currentStatuses,
        [normalizedId]: {
          ...(currentStatuses[normalizedId] || {}),
          status: statusToken,
          reason: statusReason,
          source_revision: sourceRevision,
          system_revision_id: sourceSystemRevisionId,
          artifact_revision_id: artifactRevisionId,
          updated_at: updatedAt,
        },
      };
      const nextArtifactStates = {
        ...artifactStates,
        [normalizedId]: {
          ...(artifactStates[normalizedId] || {}),
          status: statusToken,
          source_revision: sourceRevision,
          system_revision_id: sourceSystemRevisionId,
          artifact_revision_id: artifactRevisionId,
          updated_at: updatedAt,
        },
      };

      const manifests = systemModel.artifact_manifests && typeof systemModel.artifact_manifests === "object"
        ? systemModel.artifact_manifests
        : {};
      const priorManifest = manifests[canonicalArtifactId] && typeof manifests[canonicalArtifactId] === "object"
        ? manifests[canonicalArtifactId]
        : null;
      const nextManifest = {
        ...suppliedManifest,
        project_id: String(suppliedManifest.project_id || systemModel.project_id || current.project_id || "project"),
        system_revision_id: sourceSystemRevisionId,
        artifact_revision_id: artifactRevisionId,
        artifact_type: canonicalArtifactId,
        generator_version: String(metadata.generatorVersion || suppliedManifest.generator_version || priorManifest?.generator_version || `${canonicalArtifactId}-generator/ui`),
        model_provider: String(metadata.modelProvider || suppliedManifest.model_provider || priorManifest?.model_provider || ""),
        model_deployment: String(metadata.modelDeployment || suppliedManifest.model_deployment || priorManifest?.model_deployment || ""),
        prompt_version: String(metadata.promptVersion || suppliedManifest.prompt_version || priorManifest?.prompt_version || "unversioned"),
        input_hash: String(metadata.inputHash || suppliedManifest.input_hash || priorManifest?.input_hash || `${sourceSystemRevisionId}:${canonicalArtifactId}`),
        generation_status: String(metadata.generationStatus || suppliedManifest.generation_status || "complete"),
        validation_status: String(metadata.validationStatus || suppliedManifest.validation_status || "valid"),
        evidence_dependencies: Array.isArray(metadata.evidenceDependencies)
          ? metadata.evidenceDependencies
          : Array.isArray(suppliedManifest.evidence_dependencies) ? suppliedManifest.evidence_dependencies : [],
        created_at: String(suppliedManifest.created_at || updatedAt),
        superseded_by: "",
        human_approval_status: String(metadata.humanApprovalStatus || suppliedManifest.human_approval_status || "approved"),
        artifact: canonicalArtifactId,
        source: "system_model",
        source_revision: sourceRevision,
        status: statusToken,
        reason: statusReason,
        updated_at: updatedAt,
        is_current: isCurrent,
        stale_against_system_revision_id: isCurrent ? "" : String(systemModel.system_revision_id || ""),
        target_revision: canonicalRevision,
      };
      const priorHistory = Array.isArray(systemModel.artifact_revision_history)
        ? systemModel.artifact_revision_history.map((item) => ({ ...item }))
        : [];
      const historyWithoutDuplicate = priorHistory.filter((item) => item?.artifact_revision_id !== artifactRevisionId);
      const nextHistory = historyWithoutDuplicate.map((item) => (
        priorManifest?.artifact_revision_id && item?.artifact_revision_id === priorManifest.artifact_revision_id
          ? { ...item, superseded_by: artifactRevisionId }
          : item
      ));
      nextHistory.push(nextManifest);
      const nextManifests = { ...manifests, [canonicalArtifactId]: nextManifest };
      const priorGraph = current.change_propagation_graph && typeof current.change_propagation_graph === "object"
        ? current.change_propagation_graph
        : systemModel.change_propagation_graph;
      const nextGraph = updatePropagationGraph(priorGraph, {
        canonicalRevision,
        sourceSystemRevisionId,
        isCurrent,
        statusReason,
      });
      const graphSummary = nextGraph?.summary && typeof nextGraph.summary === "object" ? nextGraph.summary : {};
      const propagationComplete = Boolean(graphSummary.complete);
      const propagationAllCurrent = Boolean(graphSummary.all_current);
      const dependencyGraph = systemModel.artifact_dependency_graph && typeof systemModel.artifact_dependency_graph === "object"
        ? systemModel.artifact_dependency_graph
        : {};
      const dependencyNodes = Array.isArray(dependencyGraph.nodes)
        ? dependencyGraph.nodes.map((node) => String(node?.artifact_type || "") === canonicalArtifactId
          ? { ...node, status: isCurrent ? "current" : "stale", resolution: isCurrent ? "regenerated" : "pending_regeneration", artifact_revision_id: artifactRevisionId }
          : node)
        : [];
      const dependencyJobs = Array.isArray(dependencyGraph.jobs)
        ? dependencyGraph.jobs.filter((job) => !(isCurrent && String(job?.artifact_type || "") === canonicalArtifactId))
        : [];
      const nextDependencyGraph = {
        ...dependencyGraph,
        nodes: dependencyNodes,
        jobs: dependencyJobs,
      };
      const nextSystemModel = {
        ...systemModel,
        artifact_manifests: nextManifests,
        artifact_revision_history: nextHistory.slice(-250),
        artifact_dependency_graph: nextDependencyGraph,
        artifact_jobs: dependencyJobs,
        change_propagation_graph: nextGraph || systemModel.change_propagation_graph || {},
      };
      return {
        ...current,
        [systemModelKey]: nextSystemModel,
        artifact_statuses: nextStatuses,
        change_propagation_graph: nextGraph || current.change_propagation_graph || {},
        synchronization_state: {
          ...synchronizationState,
          status: propagationComplete
            ? (propagationAllCurrent ? "propagation_complete" : "propagation_complete_with_unresolved")
            : "propagation_pending",
          revision: canonicalRevision,
          complete: propagationComplete,
          all_current: propagationAllCurrent,
          pending_artifacts: Array.isArray(nextGraph?.nodes)
            ? nextGraph.nodes.filter((node) => node?.node_type === "artifact" && node?.affected && !node?.terminal).map((node) => node.artifact_type)
            : synchronizationState.pending_artifacts || [],
          propagation_summary: graphSummary,
          artifacts: nextArtifactStates,
          updated_at: updatedAt,
        },
      };
    };

    const markChangeMemory = (memory) => {
      const normalizedMemory = normalizeChangeWorkflowMemory(memory || {});
      const latestChange = normalizedMemory.lastSystemPatchResult;
      if (!latestChange) return normalizedMemory;
      const currentGraph = latestChange.change_propagation_graph || latestChange.history_record?.change_propagation_graph || null;
      const updatedGraph = updatePropagationGraph(currentGraph, {
        canonicalRevision: Number(architectureRevision || 1),
        sourceSystemRevisionId: String(suppliedManifest.system_revision_id || metadata.systemRevisionId || ""),
        isCurrent: requestedRevision === Number(architectureRevision || 1),
        statusReason: reason || `Generated from canonical system revision ${requestedRevision}.`,
      });
      return normalizeChangeWorkflowMemory({
        ...normalizedMemory,
        lastSystemPatchResult: {
          ...latestChange,
          status: updatedGraph?.summary?.all_current
            ? "complete"
            : updatedGraph?.summary?.complete
              ? "resolved_with_unresolved"
              : "propagating",
          synchronization_status: updatedGraph?.summary?.complete
            ? (updatedGraph?.summary?.all_current ? "propagation_complete" : "propagation_complete_with_unresolved")
            : "propagation_pending",
          propagation_summary: updatedGraph?.summary || latestChange.propagation_summary || {},
          change_propagation_graph: updatedGraph || currentGraph,
          synchronized_artifacts: {
            ...(latestChange.synchronized_artifacts || {}),
            [normalizedId]: {
              status: requestedRevision === Number(architectureRevision || 1) ? "current" : "stale",
              source_revision: requestedRevision,
              artifact_revision_id: artifactRevisionId,
              updated_at: updatedAt,
            },
          },
        },
      });
    };

    setArchitectureModel(markArchitectureModel);
    setChatWorkflowState(markChangeMemory);
    setWorkspaces((current) => current.map((workspace) => {
      if (workspace.id !== activeWorkspaceId) return workspace;
      const architectureSnapshot = workspace.architecture && typeof workspace.architecture === "object"
        ? workspace.architecture
        : {};
      return {
        ...workspace,
        architecture: {
          ...architectureSnapshot,
          model: markArchitectureModel(architectureSnapshot.model),
          savedAt: Date.now(),
        },
        changeWorkflow: markChangeMemory(workspace.changeWorkflow),
        updatedAt: Date.now(),
      };
    }));
  }, [activeWorkspaceId, architectureRevision]);

  const applyAuditorArchitecture = useCallback((architecture, revision, validationEnvelope = null, { affectsSchematic = true } = {}) => {
    if (!architecture || typeof architecture !== "object") return;
    const nextRevision = Number(revision || architecture.architecture_revision || architectureRevision) || 1;
    const converted = architectureToCanvas(architecture);
    const nextArchitectureModel = { ...architecture, architecture_revision: nextRevision };
    const nextSystemMap = normalizeSystemMap(nextArchitectureModel.system_map);
    setArchitectureModel(nextArchitectureModel);
    setArchitectureSystemMap(nextSystemMap);
    setArchitectureViewMode((current) => hasUsefulSystemMap(nextSystemMap) ? current : "electrical_detail");
    setArchitectureRevision(nextRevision);
    setNodes(converted.components || []);
    setEdges(converted.edges || []);
    setArchitectureTitle(converted.title || architecture.title || architectureTitle);
    setMaterials(Array.isArray(architecture.materials) ? architecture.materials : materials);
    setSafetyNotes(Array.isArray(architecture.safety_notes) ? architecture.safety_notes : safetyNotes);
    setAssumptions(Array.isArray(architecture.assumptions) ? architecture.assumptions : assumptions);
    setBomSections(converted.bom || bomSections);
    setValidationSummary(summarizeArchitectureValidation(validationEnvelope || architecture));
    if (Array.isArray(architecture.workflow_steps) && architecture.workflow_steps.length) {
      setWorkflowSteps((current) => {
        const macro = current.find((step) => step?.macro_view);
        return macro ? [...architecture.workflow_steps, { ...macro, order: architecture.workflow_steps.length + 1 }] : architecture.workflow_steps;
      });
    }
    if (affectsSchematic && schematicStateHasGeneratedContent(connectionWorkspaceState)) {
      setSchematicSyncStatus("out_of_date");
    }
    requestAnimationFrame(() => fitViewToNodes(
      architectureViewMode === "system_map" && hasUsefulSystemMap(nextSystemMap)
        ? systemMapNodesForFit(layoutSystemMap(nextSystemMap))
        : graphNodesForDisplay(converted.components || [], showSupportItems),
    ));
  }, [architectureRevision, architectureTitle, materials, safetyNotes, assumptions, bomSections, connectionWorkspaceState, fitViewToNodes, showSupportItems, architectureViewMode]);

  const requestAuditor = useCallback(async (path, body) => {
    const response = await apiFetch(apiUrl(path), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || payload?.ok === false) {
      throw new Error(payload?.reason || payload?.message || payload?.error || `Auditor request failed (${response.status})`);
    }
    return payload;
  }, []);

  const updateArchitectureAuditorAttachments = useCallback((attachments) => {
    const safe = Array.isArray(attachments) ? attachments : [];
    setAuditorState((current) => {
      const normalized = normalizeAuditorState(current);
      const uploadedEvidence = safe.map((item) => item?.evidence_record).filter(Boolean);
      const evidenceById = new Map(normalized.evidenceRecords.map((item) => [item?.evidence_id, item]));
      uploadedEvidence.forEach((item) => evidenceById.set(item.evidence_id, item));
      return normalizeAuditorState({ ...normalized, attachments: safe, evidenceRecords: [...evidenceById.values()] });
    });
  }, []);

  const sendArchitectureAuditorMessage = useCallback(async (message, selectedIssue = null, { preserveActivityStart = false, activityStartedAt = null } = {}) => {
    const content = String(message || "").trim();
    if (!content || auditorBusy || !nodes.length) return;
    const startedAt = Number(activityStartedAt)
      || (preserveActivityStart && auditorChatStartedAt ? Number(auditorChatStartedAt) : Date.now());
    const userMessage = {
      id: reviewMessageId("architecture_auditor_user"),
      role: "user",
      content,
      attachments: normalizeAuditorState(auditorState).attachments,
      designRevision: architectureRevision,
    };
    setAuditorBusy(true);
    setAuditorChatStartedAt(startedAt);
    setAuditorActivityLabel(selectedIssue ? "Planning a bounded repair" : "Reviewing the architecture");
    setAuditorProgress([]);
    setAuditorState((current) => {
      const normalized = normalizeAuditorState(current);
      return normalizeAuditorState({
        ...normalized,
        status: "chatting",
        error: "",
        activeIssueId: selectedIssue?.issue_id || normalized.activeIssueId || normalized.pendingProposal?.issueId || normalized.pendingDecision?.issue_id || "",
        pendingDecision: null,
        chatMessages: [...normalized.chatMessages, userMessage],
      });
    });
    try {
      const architecture = currentArchitectureForAudit();
      const current = normalizeAuditorState(auditorState);
      const selectedIssueId = selectedIssue?.issue_id || current.activeIssueId || current.pendingProposal?.issueId || current.pendingDecision?.issue_id || "";
      const payload = await requestAuditor("api/auditor/chat", {
        architecture,
        design_revision: architectureRevision,
        message: content,
        selected_issue: selectedIssue,
        selected_issue_id: selectedIssueId,
        issues: current.issues,
        existing_evidence: current.evidenceRecords,
        attachments: current.attachments,
        messages: [...current.chatMessages, userMessage].map(({ role, content: text }) => ({ role, content: text })),
      });
      const elapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      if (payload.issue_resolved && payload.audit_refresh) {
        const refreshed = payload.audit_refresh;
        const refreshedArchitecture = refreshed.architecture || architecture;
        setArchitectureModel(refreshedArchitecture);
        setArchitectureSystemMap(normalizeSystemMap(refreshedArchitecture?.system_map));
        setValidationSummary(summarizeArchitectureValidation(refreshed.validation || refreshed.architecture || architecture));
        setAuditorState((state) => {
          const next = auditorStateFromResponse(state, refreshed, { status: "complete" });
          return normalizeAuditorState({
            ...next,
            activeIssueId: "",
            pendingProposal: null,
            pendingDecision: null,
            chatMessages: [
              ...normalizeAuditorState(state).chatMessages,
              {
                id: reviewMessageId("architecture_auditor_assistant"),
                role: "assistant",
                content: payload.message || "The refreshed audit verified and cleared an obsolete blocker card.",
                elapsedSeconds,
                designRevision: architectureRevision,
              },
            ],
          });
        });
        return;
      }
      const assistantMessage = {
        id: reviewMessageId("architecture_auditor_assistant"),
        role: "assistant",
        content: payload.message || "I reviewed the current architecture revision.",
        elapsedSeconds,
        designRevision: architectureRevision,
      };
      setAuditorState((state) => {
        const normalized = normalizeAuditorState(state);
        const mergedEvidence = new Map(normalized.evidenceRecords.map((item) => [item?.evidence_id, item]));
        (payload.evidence_records || []).forEach((item) => mergedEvidence.set(item?.evidence_id, item));
        const pendingDecision = payload.decision_request && typeof payload.decision_request === "object"
          ? payload.decision_request
          : null;
        const pendingProposal = payload.operation
          ? {
              operation: payload.operation,
              issueId: payload.issue_id || selectedIssueId,
              preview: payload.proposal_preview || null,
              source: payload.proposal_source || "auditor",
            }
          : pendingDecision
            ? null
            : normalized.pendingProposal;
        return normalizeAuditorState({
          ...normalized,
          status: pendingDecision ? "decision" : pendingProposal ? "proposal" : "complete",
          chatMessages: [...normalized.chatMessages, assistantMessage],
          evidenceRecords: [...mergedEvidence.values()],
          pendingProposal,
          pendingDecision,
          activeIssueId: payload.issue_id || selectedIssueId || normalized.activeIssueId,
          error: "",
        });
      });
    } catch (error) {
      const elapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      setAuditorState((state) => {
        const normalized = normalizeAuditorState(state);
        return normalizeAuditorState({ ...normalized, status: "failed", error: error?.message || "Auditor chat failed.", chatMessages: [...normalized.chatMessages, { id: reviewMessageId("architecture_auditor_error"), role: "assistant", content: `I could not complete that request: ${error?.message || "Unknown error"}`, elapsedSeconds }] });
      });
    } finally {
      setAuditorBusy(false);
      setAuditorChatStartedAt(null);
      setAuditorActivityLabel("");
    }
  }, [auditorBusy, nodes.length, auditorState, architectureRevision, currentArchitectureForAudit, requestAuditor, auditorChatStartedAt]);

  const runArchitectureAudit = useCallback(async ({ preserveProgress = false, keepActivityOpen = false, activityStartedAt: requestedActivityStartedAt = null } = {}) => {
    if (auditorBusy || !nodes.length) return null;
    const activityStartedAt = Number(requestedActivityStartedAt) || auditorChatStartedAt || Date.now();
    setAuditorBusy(true);
    setAuditorChatStartedAt(activityStartedAt);
    setAuditorActivityLabel("Running the architecture audit");
    setAuditorProgress(preserveProgress ? (current) => [...current, "Revalidating the updated architecture"] : [
      "Normalizing the current architecture",
      "Running the typed validator and quality checks",
      "Classifying issues and preparing restricted operations",
    ]);
    setAuditorState((current) => ({ ...normalizeAuditorState(current), status: "running", error: "", recoveryReplanRequired: false }));
    try {
      const architecture = currentArchitectureForAudit();
      const payload = await requestAuditor("api/auditor/run", {
        architecture,
        design_revision: architectureRevision,
        existing_evidence: auditorState.evidenceRecords,
        dismissals: architecture.auditor_dismissals || [],
        build_test_requirements: architecture.build_time_tests || [],
      });
      const auditedArchitecture = payload.architecture || architecture;
      setArchitectureModel(auditedArchitecture);
      setArchitectureSystemMap(normalizeSystemMap(auditedArchitecture?.system_map));
      setValidationSummary(summarizeArchitectureValidation(payload.validation || payload.architecture || architecture));
      setAuditorState((current) => auditorStateFromResponse(current, payload, { status: "complete" }));
      setAuditorProgress((current) => [...current, "Audit complete"]);
      return payload;
    } catch (error) {
      setAuditorState((current) => ({
        ...normalizeAuditorState(current),
        status: "failed",
        error: error?.message || "Architecture audit failed.",
      }));
      return null;
    } finally {
      setAuditorBusy(false);
      if (!keepActivityOpen) {
        setAuditorChatStartedAt(null);
        setAuditorActivityLabel("");
      }
    }
  }, [auditorBusy, nodes.length, currentArchitectureForAudit, requestAuditor, architectureRevision, auditorState.evidenceRecords, auditorChatStartedAt]);

  const resolveAllSafeIssues = useCallback(async () => {
    if (auditorBusy) return;
    if (!auditorState.issues.length) {
      await runArchitectureAudit();
      return;
    }
    const activityStartedAt = Date.now();
    setAuditorBusy(true);
    setAuditorChatStartedAt(activityStartedAt);
    setAuditorActivityLabel("Resolving safe architecture issues");
    setAuditorProgress([
      "Snapshotting the current design revision",
      "Applying selected deterministic operations one at a time",
      "Revalidating after every operation",
      "Rolling back any operation that worsens the design",
    ]);
    setAuditorState((current) => ({ ...normalizeAuditorState(current), status: "resolving", error: "" }));
    try {
      const architecture = currentArchitectureForAudit();
      const response = await apiFetch(apiUrl("api/auditor/resolve-safe"), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/x-ndjson",
        },
        body: JSON.stringify({
          architecture,
          design_revision: architectureRevision,
          open_issues: auditorState.issues,
          existing_evidence: auditorState.evidenceRecords,
          selected_operation_ids: auditorState.selectedOperationIds,
          auditor_run_id: auditorState.currentRunId || undefined,
          allow_model_assist: true,
          stream: true,
        }),
      });
      const payload = await readNdjsonResponse(response, (event) => {
        setAuditorProgress((current) => mergeReviewProgressEvent(current, event));
        if (event?.message) setAuditorActivityLabel(event.message);
      });
      const schematicOperations = (payload.operation_results || []).filter((result) => result?.committed).map((result) => result?.operation?.operation);
      const affectsSchematic = schematicOperations.some((kind) => [
        "add_component", "replace_component", "update_component_property", "connect_pins",
        "disconnect_net", "add_support_network", "set_component_value", "replace_architecture_snapshot",
      ].includes(kind));
      applyAuditorArchitecture(payload.architecture, payload.updated_revision, payload.after_validation, { affectsSchematic });
      setAuditorState((current) => {
        const next = auditorStateFromResponse(current, payload, { status: payload?.status === "no_provable_repairs" ? "needs_input" : "complete" });
        const resolved = Number(payload?.resolved_blocker_count || 0);
        const remaining = Number(payload?.final_blocker_count ?? payload?.after_validation?.issue_counts?.structural_blockers ?? 0);
        const resolvedGroups = Number(payload?.resolved_repair_group_count || 0);
        const remainingGroups = Number(payload?.final_repair_group_count ?? remaining);
        const content = resolved
          ? resolvedGroups
            ? `Resolved ${resolvedGroups} root-cause repair group${resolvedGroups === 1 ? "" : "s"}, clearing ${resolved} validator finding${resolved === 1 ? "" : "s"}. ${remaining ? `${remainingGroups} repair group${remainingGroups === 1 ? "" : "s"} (${remaining} findings) remain and are still visible.` : "The architecture is structurally clear."}`
            : `Resolved ${resolved} architecture finding${resolved === 1 ? "" : "s"}. ${remaining ? `${remaining} remain and are still visible.` : "The architecture is structurally clear."}`
          : payload?.no_change_reason || "No complete root-cause repair was committed; every remaining finding is still visible.";
        return normalizeAuditorState({
          ...next,
          chatMessages: [
            ...next.chatMessages,
            {
              id: reviewMessageId("architecture_auditor_bulk_result"),
              role: "assistant",
              content,
              designRevision: payload?.updated_revision || architectureRevision,
            },
          ],
        });
      });
      setAuditorProgress((current) => mergeReviewProgressEvent(current, {
        id: "audit-finish-client",
        status: payload?.changed || Number(payload?.final_blocker_count || 0) === 0 ? "done" : "warning",
        phase: "complete",
        message: payload?.changed ? "Applied and verified architecture repairs" : "No provable repair was committed",
        blocker_count: Number(payload?.final_blocker_count || 0),
        resolved_count: Number(payload?.resolved_blocker_count || 0),
      }));
    } catch (error) {
      setAuditorState((current) => ({ ...normalizeAuditorState(current), status: "failed", error: error?.message || "Safe issue resolution failed." }));
    } finally {
      setAuditorBusy(false);
      setAuditorChatStartedAt(null);
      setAuditorActivityLabel("");
    }
  }, [auditorBusy, auditorState, runArchitectureAudit, currentArchitectureForAudit, requestAuditor, architectureRevision, applyAuditorArchitecture]);

  const recoverArchitectureManually = useCallback(async (candidateOverride = null) => {
    const candidateArchitecture = candidateOverride && typeof candidateOverride === "object" ? candidateOverride : null;
    if (auditorBusy || (!candidateArchitecture && !nodes.length)) return null;
    const activityStartedAt = Date.now();
    if (candidateArchitecture) pendingArchitectureCandidateRef.current = candidateArchitecture;
    const normalizedAuditor = normalizeAuditorState(auditorState);
    const candidateIssues = Array.isArray(candidateArchitecture?.structural_blockers) ? candidateArchitecture.structural_blockers : [];
    const selectedIssue = candidateIssues[0] || normalizedAuditor.issues.find((issue) => issue?.blocking || String(issue?.severity || "").includes("structural")) || null;
    setAuditorBusy(true);
    setAuditorChatStartedAt(activityStartedAt);
    setAuditorActivityLabel("Preparing a full architecture recovery");
    setAuditorProgress([
      "Locking the current requirements, evidence, and project history",
      "Generating a complete replacement architecture",
      "Running every authoritative structural validator against the candidate",
      "Preparing an approval-gated recovery snapshot",
    ]);
    setAuditorState((current) => {
      const normalized = normalizeAuditorState(current);
      return normalizeAuditorState({
        ...normalized,
        status: "recovering",
        pendingProposal: null,
        pendingDecision: null,
        recoveryReplanRequired: false,
        error: "",
        chatMessages: [
          ...normalized.chatMessages,
          {
            id: reviewMessageId("architecture_manual_recovery_user"),
            role: "user",
            content: "Recover this architecture from the locked requirements. Replace the invalid topology only after the complete candidate is validator-proven and I explicitly approve it.",
            designRevision: Number(candidateArchitecture?.architecture_revision || architectureRevision) || architectureRevision,
          },
        ],
      });
    });
    try {
      const architecture = candidateArchitecture || currentArchitectureForAudit();
      const recoveryRevision = Number(architecture?.architecture_revision || architectureRevision) || architectureRevision;
      const payload = await requestAuditor("api/auditor/recover-architecture", {
        architecture,
        issue: selectedIssue,
        design_revision: recoveryRevision,
        existing_evidence: normalizedAuditor.evidenceRecords,
        attachments: normalizedAuditor.attachments,
        request: "Generate a complete validator-proven recovery architecture from the locked requirements and preserve all user evidence, decisions, tests, and history.",
      });
      const recoveryStatus = String(payload?.status || "").trim().toLowerCase();
      const recoveredArchitecture = payload?.architecture && typeof payload.architecture === "object"
        ? payload.architecture
        : null;
      if (recoveredArchitecture && ["recovered_zero_blockers", "already_clear", "no_structural_blockers"].includes(recoveryStatus)) {
        applyAuditorArchitecture(
          recoveredArchitecture,
          payload.design_revision || recoveredArchitecture.architecture_revision || recoveryRevision,
          payload.audit_refresh?.validation || recoveredArchitecture,
          { affectsSchematic: true },
        );
      } else if (payload.audit_refresh?.architecture && !candidateArchitecture) {
        setArchitectureModel(payload.audit_refresh.architecture);
        setArchitectureSystemMap(normalizeSystemMap(payload.audit_refresh.architecture?.system_map));
        setValidationSummary(summarizeArchitectureValidation(payload.audit_refresh.validation || payload.audit_refresh.architecture));
      }
      setAuditorState((current) => {
        const normalized = payload.audit_refresh
          ? auditorStateFromResponse(current, payload.audit_refresh, { status: "complete" })
          : normalizeAuditorState(current);
        const pendingDecision = payload.decision_request && typeof payload.decision_request === "object"
          ? payload.decision_request
          : null;
        const reasons = Array.isArray(payload.rejected_reasons) ? payload.rejected_reasons.filter(Boolean) : [];
        const nextActions = Array.isArray(payload.next_actions) ? payload.next_actions.filter(Boolean) : [];
        const readableReasons = reasons
          .map((reason) => String(reason || "").replaceAll("_", " "))
          .filter(Boolean);
        const content = pendingDecision
          ? payload.message || "A validator-proven architecture recovery snapshot is ready for review and explicit approval."
          : [
              payload.message || "No validator-proven recovery snapshot was produced. The current project is unchanged.",
              readableReasons.length ? `Recovery status: ${readableReasons.join(", ")}.` : "",
              nextActions.length ? `Next action: ${nextActions.join(" ")}` : "",
            ].filter(Boolean).join("\n\n");
        const recoveryCleared = ["recovered_zero_blockers", "already_clear", "no_structural_blockers"].includes(recoveryStatus);
        return normalizeAuditorState({
          ...normalized,
          status: pendingDecision ? "decision" : recoveryCleared ? "complete" : "needs_input",
          pendingProposal: null,
          pendingDecision,
          recoveryReplanRequired: false,
          activeIssueId: payload.issue_id || selectedIssue?.issue_id || normalized.activeIssueId,
          error: "",
          chatMessages: [
            ...normalized.chatMessages,
            {
              id: reviewMessageId("architecture_manual_recovery_assistant"),
              role: "assistant",
              content,
              elapsedSeconds: Math.max(0, Math.round((Date.now() - activityStartedAt) / 1000)),
              designRevision: Number(candidateArchitecture?.architecture_revision || architectureRevision) || architectureRevision,
            },
          ],
        });
      });
      if (!payload.decision_request) pendingArchitectureCandidateRef.current = null;
      const recoveryCleared = ["recovered_zero_blockers", "already_clear", "no_structural_blockers"].includes(recoveryStatus);
      setAuditorProgress((current) => [
        ...current,
        payload.decision_request
          ? "Recovery snapshot ready for approval"
          : recoveryCleared
            ? "0 blockers — canonical architecture synchronized"
            : "Recovery candidate was not validator-proven",
      ]);
      return payload;
    } catch (error) {
      pendingArchitectureCandidateRef.current = null;
      setAuditorState((current) => {
        const normalized = normalizeAuditorState(current);
        return normalizeAuditorState({
          ...normalized,
          status: "failed",
          error: error?.message || "Architecture recovery failed.",
          chatMessages: [
            ...normalized.chatMessages,
            {
              id: reviewMessageId("architecture_manual_recovery_error"),
              role: "assistant",
              content: `Architecture recovery could not be prepared: ${error?.message || "Unknown error"}. The current project is unchanged.`,
              elapsedSeconds: Math.max(0, Math.round((Date.now() - activityStartedAt) / 1000)),
              designRevision: Number(candidateArchitecture?.architecture_revision || architectureRevision) || architectureRevision,
            },
          ],
        });
      });
      return null;
    } finally {
      setAuditorBusy(false);
      setAuditorChatStartedAt(null);
      setAuditorActivityLabel("");
    }
  }, [auditorBusy, nodes.length, auditorState, currentArchitectureForAudit, requestAuditor, architectureRevision, applyAuditorArchitecture]);

  const proposeAuditorOperation = useCallback(async (issue) => {
    if (auditorBusy || !issue) return null;
    const activityStartedAt = Date.now();
    const selectedIssueId = issue.issue_id || issue.id || "";
    const issueCode = issue.rule_id || issue.code || selectedIssueId || "ARCHITECTURE.ISSUE";
    const bomSubject = String(issue?.message || "").match(/(?:unresolved bom choice|bom selection verification)\s*:\s*([A-Za-z0-9_.-]+)/i)?.[1];
    const rawSubject = issue.subjectLabel || issue.subject_label || issue.subjectId || issue.subject_id || "";
    const subject = bomSubject || (!/^architecture$/i.test(String(rawSubject)) && rawSubject) || "the selected architecture item";
    const issueDescription = humanizeAuditorIssue(issue);
    const userMessage = {
      id: reviewMessageId("architecture_auditor_user"),
      role: "user",
      content: `Resolve ${issueDescription} for ${subject}. Apply a bounded repair when it is provable; otherwise keep the blocker visible with the exact missing input and next action.`,
      designRevision: architectureRevision,
    };
    setAuditorBusy(true);
    setAuditorChatStartedAt(activityStartedAt);
    setAuditorActivityLabel("Planning and proving a blocker resolution");
    setAuditorProgress([
      "Refreshing the selected issue against the authoritative validator",
      "Trying a deterministic bounded repair",
      "Dry-running a focused repair or local redesign",
      "Preparing an approval-gated resolution path",
    ]);
    setAuditorState((current) => {
      const normalized = normalizeAuditorState(current);
      return normalizeAuditorState({
        ...normalized,
        status: "resolving",
        activeIssueId: selectedIssueId || normalized.activeIssueId,
        pendingProposal: null,
        pendingDecision: null,
        error: "",
        chatMessages: [...normalized.chatMessages, userMessage],
      });
    });
    try {
      const architecture = currentArchitectureForAudit();
      const currentAuditor = normalizeAuditorState(auditorState);
      const payload = await requestAuditor("api/auditor/propose-operation", {
        architecture,
        issue,
        design_revision: architectureRevision,
        existing_evidence: currentAuditor.evidenceRecords,
        attachments: currentAuditor.attachments,
      });

      if (payload.issue_resolved) {
        if (payload.audit_refresh?.architecture) {
          const refreshedArchitecture = payload.audit_refresh.architecture;
          setArchitectureModel(refreshedArchitecture);
          setArchitectureSystemMap(normalizeSystemMap(refreshedArchitecture?.system_map));
          setValidationSummary(summarizeArchitectureValidation(payload.audit_refresh.validation || refreshedArchitecture));
        }
        setAuditorState((current) => {
          const normalized = payload.audit_refresh
            ? auditorStateFromResponse(current, payload.audit_refresh, { status: "complete" })
            : normalizeAuditorState(current);
          return normalizeAuditorState({
            ...normalized,
            status: "complete",
            activeIssueId: selectedIssueId || normalized.activeIssueId,
            pendingProposal: null,
            pendingDecision: null,
            error: "",
            chatMessages: [
              ...normalized.chatMessages,
              {
                id: reviewMessageId("architecture_auditor_assistant"),
                role: "assistant",
                content: payload.reason || "The refreshed audit verified and cleared an obsolete blocker card. No design change is required.",
                elapsedSeconds: Math.max(0, Math.round((Date.now() - activityStartedAt) / 1000)),
                designRevision: architectureRevision,
              },
            ],
          });
        });
        setAuditorProgress((current) => [...current, "The refreshed audit verified the blocker state"]);
        return payload;
      }

      if (payload.operation) {
        const operation = payload.operation;
        const proposal = {
          operation,
          issueId: selectedIssueId,
          repairGroupId: payload.repair_group_id || issue?.repair_group_id || operation?.root_cause_group_id || "",
          targetIssueIds: Array.isArray(payload.target_issue_ids) ? payload.target_issue_ids : [],
          preview: payload.proposal_preview || null,
          source: payload.proposal_source || "bounded_repair",
        };
        setAuditorState((current) => {
          const normalized = normalizeAuditorState(current);
          const issues = normalized.issues.map((item) => item.issue_id === selectedIssueId
            ? {
                ...item,
                proposed_operations: [operation],
                proposed_operation_ids: [operation.operation_id],
                reasoning_summary: payload.reason || item.reasoning_summary,
              }
            : item);
          return normalizeAuditorState({
            ...normalized,
            status: "proposal",
            activeIssueId: selectedIssueId || normalized.activeIssueId,
            issues,
            operations: [...normalized.operations.filter((item) => item?.operation_id !== operation.operation_id), operation],
            pendingProposal: proposal,
            pendingDecision: null,
            recoveryReplanRequired: false,
            error: "",
            chatMessages: [
              ...normalized.chatMessages,
              {
                id: reviewMessageId("architecture_auditor_assistant"),
                role: "assistant",
                content: payload.reason || `I dry-ran a bounded repair for ${issueCode}. It removes the selected blocker without committing any change. Review the exact edit below, then apply it when approved.`,
                elapsedSeconds: Math.max(0, Math.round((Date.now() - activityStartedAt) / 1000)),
                designRevision: architectureRevision,
              },
            ],
          });
        });
        setAuditorProgress((current) => [...current, "Dry-run proven repair ready for approval"]);
        return payload;
      }

      if (payload.decision_request) {
        setAuditorState((current) => {
          const normalized = normalizeAuditorState(current);
          return normalizeAuditorState({
            ...normalized,
            status: "decision",
            activeIssueId: selectedIssueId || normalized.activeIssueId,
            pendingProposal: null,
            pendingDecision: payload.decision_request,
            recoveryReplanRequired: false,
            error: "",
            chatMessages: [
              ...normalized.chatMessages,
              {
                id: reviewMessageId("architecture_auditor_assistant"),
                role: "assistant",
                content: payload.message || payload.reason || "A one-line repair was not trustworthy, so I prepared dry-run-proven local redesign options. Choose one to review the exact patch.",
                elapsedSeconds: Math.max(0, Math.round((Date.now() - activityStartedAt) / 1000)),
                designRevision: architectureRevision,
              },
            ],
          });
        });
        setAuditorProgress((current) => [...current, "Dry-run proven redesign options ready for review"]);
        return payload;
      }

      const questions = Array.isArray(payload.unresolved_questions) ? payload.unresolved_questions.filter(Boolean) : [];
      const nextAction = payload.resolution_path?.next_action || "Provide the missing interface choice or component evidence, then run this resolution again.";
      const guidance = [payload.message || payload.reason || "No safe automatic edit was proven.", questions.length ? `Questions: ${questions.join(" ")}` : "", `Concrete next step: ${nextAction}`].filter(Boolean).join("\n\n");
      setAuditorState((current) => {
        const normalized = normalizeAuditorState(current);
        return normalizeAuditorState({
          ...normalized,
          status: "complete",
          activeIssueId: selectedIssueId || normalized.activeIssueId,
          pendingProposal: null,
          pendingDecision: null,
          error: "",
          chatMessages: [
            ...normalized.chatMessages,
            {
              id: reviewMessageId("architecture_auditor_assistant"),
              role: "assistant",
              content: guidance,
              elapsedSeconds: Math.max(0, Math.round((Date.now() - activityStartedAt) / 1000)),
              designRevision: architectureRevision,
            },
          ],
        });
      });
      setAuditorProgress((current) => [...current, "Concrete evidence or decision path prepared"]);
      return payload;
    } catch (error) {
      setAuditorState((current) => {
        const normalized = normalizeAuditorState(current);
        return normalizeAuditorState({
          ...normalized,
          status: "failed",
          activeIssueId: selectedIssueId || normalized.activeIssueId,
          error: error?.message || "A bounded repair could not be proposed.",
          chatMessages: [
            ...normalized.chatMessages,
            {
              id: reviewMessageId("architecture_auditor_assistant"),
              role: "assistant",
              content: `I could not prepare the repair: ${error?.message || "Unknown error"}. The architecture was not changed. Run the audit again, then use Review fix on this blocker.`,
              elapsedSeconds: Math.max(0, Math.round((Date.now() - activityStartedAt) / 1000)),
              designRevision: architectureRevision,
            },
          ],
        });
      });
      return null;
    } finally {
      setAuditorBusy(false);
      setAuditorChatStartedAt(null);
      setAuditorActivityLabel("");
    }
  }, [auditorBusy, currentArchitectureForAudit, requestAuditor, architectureRevision, auditorState]);

  const applyAuditorOperation = useCallback(async (issue, operation, { approved = true } = {}) => {
    if (auditorBusy || !operation) return null;
    const activityStartedAt = Date.now();
    setAuditorBusy(true);
    setAuditorChatStartedAt(activityStartedAt);
    setAuditorActivityLabel("Applying and verifying the bounded repair");
    setAuditorProgress(["Validating the operation contract", "Applying the operation to a transaction copy", "Rerunning validators and comparing results"]);
    try {
      const recoveryBase = operation?.operation === "replace_architecture_snapshot"
        ? pendingArchitectureCandidateRef.current
        : null;
      const architecture = recoveryBase || currentArchitectureForAudit();
      const operationRevision = Number(architecture?.architecture_revision || operation?.expected_design_revision || architectureRevision) || architectureRevision;
      const normalizedAuditor = normalizeAuditorState(auditorState);
      const repairGroupId = issue?.repair_group_id || operation?.root_cause_group_id || "";
      const targetIssues = repairGroupId
        ? normalizedAuditor.issues.filter((item) => item?.repair_group_id === repairGroupId)
        : issue ? [issue] : [];
      const payload = await requestAuditor("api/auditor/apply-operation", {
        architecture,
        operation: { ...operation, expected_design_revision: operationRevision },
        design_revision: operationRevision,
        issue_category: operation.issue_category || issue?.category,
        existing_evidence: auditorState.evidenceRecords,
        user_approved: approved,
        target_issue: issue || null,
        target_issues: targetIssues,
        require_issue_resolution: Boolean(targetIssues.length || issue?.issue_id || issue?.rule_id || issue?.code),
      });
      const affectsSchematic = [
        "add_component", "replace_component", "update_component_property", "connect_pins",
        "disconnect_net", "add_support_network", "set_component_value", "architecture_patch", "replace_architecture_snapshot",
      ].includes(operation.operation);
      applyAuditorArchitecture(payload.architecture, payload.design_revision_after, payload.validation_after, { affectsSchematic });
      if (operation.operation === "replace_architecture_snapshot") pendingArchitectureCandidateRef.current = null;
      setAuditorState((current) => ({
        ...normalizeAuditorState(current),
        operationResults: [
          ...normalizeAuditorState(current).operationResults.filter((item) => item?.operation?.operation_id !== operation.operation_id),
          payload,
        ],
        status: "running",
        error: "",
      }));
      const continuesIndependentReview = operation.proposal_source === "review_orchestrator"
        || Boolean(operation.review_run_id)
        || payload.architecture?.review_release_status === "awaiting_user_approval";
      if (affectsSchematic) {
        setSoftwareWorkspaceState((current) => {
          const normalized = normalizeSoftwareWorkspace(current);
          if (!Object.keys(normalized.files || {}).length) return current;
          return {
            ...normalized,
            validation: {
              ...normalized.validation,
              status: "stale",
              summary: "The approved architecture redesign changed the system source of truth. Regenerate or review this software workspace before use.",
            },
          };
        });
        setVirtualPrototypeState((current) => current ? {
          ...current,
          review_status: "stale",
          review_reason: "The approved architecture redesign changed the source architecture.",
        } : current);
      }
      if (continuesIndependentReview) {
        setAuditorProgress((current) => [...current, "Approved redesign committed; launching a new zero-memory reviewer"]);
        const reviewed = await requestAuditor("api/review/orchestrate", {
          artifact_type: "architecture",
          architecture: payload.architecture,
          design_revision: payload.design_revision_after,
          user_requirements: operation.review_requirements
            || payload.architecture?.review_requirements
            || architecture.review_requirements
            || "Review the current architecture against the user's approved requirements.",
          existing_evidence: auditorState.evidenceRecords,
          parent_review_run_id: operation.review_run_id
            || payload.architecture?.review_orchestrator?.review_run_id
            || "",
          max_cycles: 5,
        });
        const reviewedArchitecture = reviewed.architecture || payload.architecture;
        applyAuditorArchitecture(
          reviewedArchitecture,
          reviewed.design_revision || payload.design_revision_after,
          reviewed.audit?.validation || reviewed.audit,
          { affectsSchematic },
        );
        setAuditorState((current) => {
          const next = auditorStateFromReviewResult(current, reviewed);
          return {
            ...next,
            operationResults: [
              ...normalizeAuditorState(current).operationResults.filter((item) => item?.operation?.operation_id !== operation.operation_id),
              payload,
            ],
          };
        });
        return { payload, refreshed: reviewed };
      }

      setAuditorProgress((current) => [...current, "Operation committed; refreshing remaining issues"]);
      const refreshed = await requestAuditor("api/auditor/run", {
        architecture: payload.architecture,
        design_revision: payload.design_revision_after,
        existing_evidence: auditorState.evidenceRecords,
        dismissals: payload.architecture?.auditor_dismissals || [],
        build_test_requirements: payload.architecture?.build_time_tests || [],
      });
      const refreshedIssues = Array.isArray(refreshed.issues)
        ? refreshed.issues
        : Array.isArray(refreshed.remaining_issues)
          ? refreshed.remaining_issues
          : [];
      const issueIdentity = (candidate) => ({
        rule: String(candidate?.rule_id || candidate?.code || candidate?.id || "").trim().toUpperCase(),
        subject: String(candidate?.subject_id || candidate?.subjectId || "").trim(),
      });
      const unresolvedTargets = targetIssues.filter((target) => {
        const expected = issueIdentity(target);
        return refreshedIssues.some((candidate) => {
          const actual = issueIdentity(candidate);
          if (expected.rule && actual.rule !== expected.rule) return false;
          if (expected.subject && actual.subject && actual.subject !== expected.subject) return false;
          return Boolean(expected.rule || expected.subject);
        });
      });
      if (payload.target_issue_resolved === false || unresolvedTargets.length) {
        throw new Error(`The proposed root-cause repair did not remain effective after the authoritative audit. ${unresolvedTargets.length || "One or more"} coupled finding(s) are still open, so Maverick kept the whole transaction unconfirmed.`);
      }
      const refreshedArchitecture = refreshed.architecture || payload.architecture;
      setArchitectureModel(refreshedArchitecture);
      setArchitectureSystemMap(normalizeSystemMap(refreshedArchitecture?.system_map));
      setValidationSummary(summarizeArchitectureValidation(refreshed.validation || refreshed.architecture));
      setAuditorState((current) => {
        const next = auditorStateFromResponse(current, refreshed, { status: "complete" });
        return { ...next, operationResults: [...normalizeAuditorState(current).operationResults.filter((item) => item?.operation?.operation_id !== operation.operation_id), payload] };
      });
      return { payload, refreshed };
    } catch (error) {
      const failureMessage = error?.message || "The operation was not applied.";
      setAuditorState((current) => {
        const normalized = normalizeAuditorState(current);
        return normalizeAuditorState({
          ...normalized,
          status: "proposal",
          error: failureMessage,
          chatMessages: [
            ...normalized.chatMessages,
            {
              id: reviewMessageId("architecture_auditor_apply_error"),
              role: "assistant",
              content: `I could not apply the proposed change: ${failureMessage} The proposal is still available so you can revise it or try again after the architecture changes.`,
              elapsedSeconds: 0,
              designRevision: architectureRevision,
            },
          ],
        });
      });
      return null;
    } finally {
      setAuditorBusy(false);
      setAuditorChatStartedAt(null);
      setAuditorActivityLabel("");
    }
  }, [auditorBusy, currentArchitectureForAudit, requestAuditor, architectureRevision, auditorState, applyAuditorArchitecture]);

  const applyArchitectureAuditorChatProposal = useCallback(async (proposal, { approvalMessage = "Apply this approved change." } = {}) => {
    const current = normalizeAuditorState(auditorState);
    const operation = proposal?.operation;
    if (!operation) return;
    const issue = current.issues.find((item) => item?.issue_id === proposal.issueId) || { category: operation.issue_category };
    const userMessage = {
      id: reviewMessageId("architecture_auditor_user"),
      role: "user",
      content: String(approvalMessage || "Apply this approved change."),
      designRevision: architectureRevision,
    };
    setAuditorState((state) => {
      const normalized = normalizeAuditorState(state);
      return normalizeAuditorState({
        ...normalized,
        status: "resolving",
        chatMessages: [...normalized.chatMessages, userMessage],
      });
    });
    const result = await applyAuditorOperation(issue, operation, { approved: true });
    setAuditorState((state) => {
      const normalized = normalizeAuditorState(state);
      if (!result) {
        return normalizeAuditorState({
          ...normalized,
          pendingProposal: proposal,
          activeIssueId: proposal.issueId || normalized.activeIssueId,
        });
      }
      const before = Number(result.payload?.design_revision_before || architectureRevision);
      const after = Number(result.payload?.design_revision_after || before + 1);
      return normalizeAuditorState({
        ...normalized,
        status: "complete",
        pendingProposal: null,
        pendingDecision: null,
        recoveryReplanRequired: false,
        activeIssueId: proposal.issueId || normalized.activeIssueId,
        chatMessages: [
          ...normalized.chatMessages,
          {
            id: reviewMessageId("architecture_auditor_assistant"),
            role: "assistant",
            content: operation.operation === "replace_architecture_snapshot"
              ? `Applied the approved architecture recovery after the persisted candidate passed the zero-structural-blocker commit gate. Revision ${before} is now revision ${after}. Verification obligations remain visible and do not block the buildable architecture.`
              : result.payload?.committed_with_warnings
                ? `Applied the approved bounded repair and re-ran the architecture audit. Revision ${before} is now revision ${after}. The change was committed with validator warnings (${(result.payload.warning_reasons || []).join(", ") || "review required"}); all resulting findings remain visible under Blockers and audit.`
                : `Applied the approved bounded repair and re-ran the architecture audit. Revision ${before} is now revision ${after}. Any remaining findings are still listed under Blockers and audit.`,
            elapsedSeconds: 0,
            designRevision: after,
          },
        ],
      });
    });
  }, [auditorState, applyAuditorOperation, architectureRevision]);

  const selectArchitectureAuditorRedesign = useCallback((option, decision) => {
    const operation = option?.operation;
    if (!operation) return;
    const isRecovery = operation.operation === "replace_architecture_snapshot";
    const issueId = decision?.issue_id || normalizeAuditorState(auditorState).activeIssueId || "";
    setAuditorState((state) => {
      const normalized = normalizeAuditorState(state);
      return normalizeAuditorState({
        ...normalized,
        status: "proposal",
        pendingDecision: null,
        pendingProposal: {
          operation,
          issueId,
          preview: option?.preview || null,
          source: isRecovery ? "architecture_recovery" : "architecture_redesign",
          optionId: option?.id || "",
        },
        recoveryReplanRequired: false,
        activeIssueId: issueId || normalized.activeIssueId,
        chatMessages: [
          ...normalized.chatMessages,
          {
            id: reviewMessageId("architecture_auditor_user"),
            role: "user",
            content: isRecovery
              ? `Review architecture recovery: ${option?.label || "selected recovery snapshot"}.`
              : `Review redesign: ${option?.label || "selected architecture option"}.`,
            designRevision: architectureRevision,
          },
          {
            id: reviewMessageId("architecture_auditor_assistant"),
            role: "assistant",
            content: `${option?.summary || option?.rationale || (isRecovery ? "This recovery snapshot resolves the selected blocker." : "This local redesign resolves the selected blocker.")} I already dry-ran the complete ${isRecovery ? "replacement architecture" : "patch"} against revision ${architectureRevision}. Review the exact change below, then apply it only when you approve.`,
            elapsedSeconds: 0,
            designRevision: architectureRevision,
          },
        ],
      });
    });
  }, [auditorState, architectureRevision]);

  const recordAuditorDecision = useCallback(async (issue, selectedOption) => {
    if (auditorBusy) return;
    setAuditorBusy(true);
    setAuditorProgress(["Recording the selected design constraint", "Revalidating the architecture"]);
    try {
      const architecture = currentArchitectureForAudit();
      const payload = await requestAuditor("api/auditor/respond-to-decision", {
        architecture,
        design_revision: architectureRevision,
        decision: {
          issue_id: issue.issue_id,
          selected_option: selectedOption,
          consequences_acknowledged: issue?.decision_request?.consequences || [],
        },
      });
      applyAuditorArchitecture(payload.architecture, payload.design_revision_after, payload.validation_after, { affectsSchematic: false });
      const refreshed = await requestAuditor("api/auditor/run", {
        architecture: payload.architecture,
        design_revision: payload.design_revision_after,
        existing_evidence: auditorState.evidenceRecords,
      });
      setAuditorState((current) => auditorStateFromResponse(current, refreshed, { status: "complete" }));
    } catch (error) {
      setAuditorState((current) => ({ ...normalizeAuditorState(current), status: "failed", error: error?.message || "The design decision could not be saved." }));
    } finally {
      setAuditorBusy(false);
    }
  }, [auditorBusy, currentArchitectureForAudit, requestAuditor, architectureRevision, auditorState.evidenceRecords, applyAuditorArchitecture]);

  const addAuditorPhysicalTest = useCallback((issue) => {
    const operation = operationForPhysicalTest(issue, architectureRevision);
    applyAuditorOperation(issue, operation, { approved: true });
  }, [architectureRevision, applyAuditorOperation]);

  const dismissAuditorIssue = useCallback((issue) => {
    const explanation = window.prompt("Explain why this validator rule does not apply to the current revision. Include the graph condition or evidence that proves it.");
    if (!explanation?.trim()) return;
    const operation = operationForDismissal(issue, architectureRevision, explanation.trim());
    applyAuditorOperation(issue, operation, { approved: true });
  }, [architectureRevision, applyAuditorOperation]);

  const toggleAuditorOperation = useCallback((operationId, enabled) => {
    setAuditorState((current) => {
      const normalized = normalizeAuditorState(current);
      return {
        ...normalized,
        selectedOperationIds: toggleAuditorOperationSelection(normalized.selectedOperationIds, operationId, enabled),
      };
    });
  }, []);

  const applySchematicAuditorPayload = useCallback((payload, { status = "complete" } = {}) => {
    if (!payload || typeof payload !== "object") return;
    const nextAuditor = schematicAuditorStateFromResponse(schematicAuditorState, payload, { status });
    setSchematicAuditorState(nextAuditor);
    if (payload.schematic_state && typeof payload.schematic_state === "object") {
      const nextState = {
        ...payload.schematic_state,
        schematicAuditor: nextAuditor,
        schematicRevision: Number(payload.updated_revision || payload.schematic_revision_after || payload.schematic_state.schematicRevision || 1),
      };
      setConnectionWorkspaceState((current) => mergeSchematicStateManualPositions(current, nextState));
      setSchematicPatchHistory([]);
      setConnectionData(nextState.connectionData || null);
    } else {
      setConnectionWorkspaceState((current) => current ? { ...current, schematicAuditor: nextAuditor } : current);
    }
    if (payload.validation) setSchematicConversionValidationSummary(payload.validation);
  }, [schematicAuditorState]);

  const runSchematicAudit = useCallback(async () => {
    if (schematicAuditorBusy || !connectionWorkspaceState) return null;
    setAssistantOpen(true);
    setSidebarOpen(false);
    const startedAt = Date.now();
    setSchematicAuditorBusy(true);
    setSchematicAuditorStartedAt(startedAt);
    setSchematicAuditorActivityLabel("Running the schematic audit");
    setSchematicAuditorProgress([
      "Comparing logical and rendered connectivity",
      "Checking route endpoints, power symbols, and return paths",
      "Classifying issues and preparing restricted operations",
    ]);
    setSchematicAuditorState((current) => ({ ...normalizeSchematicAuditorState(current), status: "running", error: "" }));
    try {
      const schematicRevision = Number(connectionWorkspaceState.schematicRevision || 1);
      const sourceRevision = Number(connectionWorkspaceState.architectureSourceRevision || schematicSourceRevision || 0);
      const baselineState = compactSchematicStateForApi(stripFileReferences(connectionWorkspaceState));
      const baselineValidation = await requestSchematicValidation(
        apiUrl("api/schematic/validate"),
        baselineState,
        undefined,
        `schematic_audit_baseline_${activeWorkspaceId || "draft"}_${Date.now()}`,
      );
      setSchematicConversionValidationSummary(baselineValidation);
      const payload = await requestAuditor("api/schematic/auditor/run", {
        schematic_state: baselineState,
        schematic_revision: schematicRevision,
        architecture_source_revision: sourceRevision,
        source_graph: baselineState.sourceGraph || {},
        validation_summary: baselineValidation,
        existing_evidence: (schematicEvidenceRef.current.attachments || []).map((item) => item?.evidence_record || item).filter(Boolean),
        attachments: [],
        last_user_edit: connectionWorkspaceState.lastUserEditSummary || "",
      });
      applySchematicAuditorPayload(payload);
      setSchematicAuditorProgress((current) => [...current, "Schematic audit complete"]);
      return payload;
    } catch (error) {
      setSchematicAuditorState((current) => ({
        ...normalizeSchematicAuditorState(current),
        status: "failed",
        error: error?.message || "The schematic audit failed.",
      }));
      return null;
    } finally {
      setSchematicAuditorBusy(false);
      setSchematicAuditorStartedAt(null);
      setSchematicAuditorActivityLabel("");
    }
  }, [activeWorkspaceId, schematicAuditorBusy, connectionWorkspaceState, schematicSourceRevision, requestAuditor, applySchematicAuditorPayload]);

  const resolveAllSafeSchematicIssues = useCallback(async () => {
    if (schematicAuditorBusy || !connectionWorkspaceState) return;
    setAssistantOpen(true);
    setSidebarOpen(false);
    if (!schematicAuditorState.issues.length) {
      await runSchematicAudit();
      return;
    }
    const startedAt = Date.now();
    setSchematicAuditorBusy(true);
    setSchematicAuditorStartedAt(startedAt);
    setSchematicAuditorActivityLabel("Resolving safe schematic issues");
    setSchematicAuditorProgress([
      "Snapshotting the current schematic revision",
      "Applying selected deterministic operations",
      "Rerouting affected nets and revalidating after every change",
      "Rolling back any operation that worsens the design",
    ]);
    setSchematicAuditorState((current) => ({ ...normalizeSchematicAuditorState(current), status: "resolving", error: "" }));
    try {
      const schematicRevision = Number(connectionWorkspaceState.schematicRevision || 1);
      const sourceRevision = Number(connectionWorkspaceState.architectureSourceRevision || schematicSourceRevision || 0);
      const payload = await requestAuditor("api/schematic/auditor/resolve-safe", {
        schematic_state: compactSchematicStateForApi(stripFileReferences(connectionWorkspaceState)),
        schematic_revision: schematicRevision,
        architecture_source_revision: sourceRevision,
        source_graph: compactSchematicStateForApi(stripFileReferences(connectionWorkspaceState)).sourceGraph || {},
        existing_evidence: (schematicEvidenceRef.current.attachments || []).map((item) => item?.evidence_record || item).filter(Boolean),
        attachments: [],
        last_user_edit: connectionWorkspaceState.lastUserEditSummary || "",
        selected_operation_ids: schematicAuditorState.selectedOperationIds,
        schematic_auditor_run_id: schematicAuditorState.currentRunId || undefined,
      });
      applySchematicAuditorPayload(payload);
      setSchematicAuditorProgress((current) => [...current, "Safe schematic resolution complete"]);
    } catch (error) {
      setSchematicAuditorState((current) => ({
        ...normalizeSchematicAuditorState(current),
        status: "failed",
        error: error?.message || "Safe schematic issues could not be resolved.",
      }));
    } finally {
      setSchematicAuditorBusy(false);
      setSchematicAuditorStartedAt(null);
      setSchematicAuditorActivityLabel("");
    }
  }, [schematicAuditorBusy, connectionWorkspaceState, schematicSourceRevision, schematicAuditorState, runSchematicAudit, requestAuditor, applySchematicAuditorPayload]);

  const applySchematicAuditorOperation = useCallback(async (issue, operation) => {
    if (schematicAuditorBusy || !connectionWorkspaceState || !operation) return;
    const startedAt = Date.now();
    setSchematicAuditorBusy(true);
    setSchematicAuditorStartedAt(startedAt);
    setSchematicAuditorActivityLabel("Applying and verifying the schematic repair");
    setSchematicAuditorProgress([
      "Validating the restricted operation",
      "Applying it to a transaction copy",
      "Revalidating logical and geometric connectivity",
    ]);
    try {
      const schematicRevision = Number(connectionWorkspaceState.schematicRevision || 1);
      const sourceRevision = Number(connectionWorkspaceState.architectureSourceRevision || schematicSourceRevision || 0);
      const payload = await requestAuditor("api/schematic/auditor/apply-operation", {
        schematic_state: compactSchematicStateForApi(stripFileReferences(connectionWorkspaceState)),
        schematic_revision: schematicRevision,
        architecture_source_revision: sourceRevision,
        source_graph: compactSchematicStateForApi(stripFileReferences(connectionWorkspaceState)).sourceGraph || {},
        existing_evidence: (schematicEvidenceRef.current.attachments || []).map((item) => item?.evidence_record || item).filter(Boolean),
        attachments: [],
        last_user_edit: connectionWorkspaceState.lastUserEditSummary || "",
        operation: {
          ...operation,
          expected_schematic_revision: schematicRevision,
          architecture_source_revision: sourceRevision,
          issue_category: operation.issue_category || issue?.category,
        },
        user_approved: true,
      });
      const refreshed = await requestAuditor("api/schematic/auditor/run", {
        schematic_state: payload.schematic_state,
        schematic_revision: payload.schematic_revision_after,
        architecture_source_revision: sourceRevision,
        source_graph: compactSchematicStateForApi(payload.schematic_state || {}).sourceGraph || {},
        existing_evidence: (schematicEvidenceRef.current.attachments || []).map((item) => item?.evidence_record || item).filter(Boolean),
        attachments: [],
        last_user_edit: connectionWorkspaceState.lastUserEditSummary || "",
      });
      const targetRule = String(issue?.rule_id || issue?.code || "").trim();
      const targetSubject = String(issue?.subject_id || issue?.subjectId || issue?.part_id || issue?.net_id || "").trim();
      const blockerStillPresent = (refreshed?.issues || refreshed?.remaining_issues || []).some((candidate) => {
        const rule = String(candidate?.rule_id || candidate?.code || candidate?.id || "").trim();
        const subject = String(candidate?.subject_id || candidate?.subjectId || candidate?.part_id || candidate?.net_id || "").trim();
        if (targetRule && rule !== targetRule) return false;
        if (targetSubject && subject && subject !== targetSubject) return false;
        return Boolean(targetRule || targetSubject);
      });
      if (!payload?.committed || blockerStillPresent) {
        throw new Error(
          blockerStillPresent
            ? "The proposed repair was not committed because the selected blocker remained after canonical revalidation."
            : payload?.reason || "The schematic repair was rejected and rolled back.",
        );
      }
      const nextPayload = {
        ...refreshed,
        schematic_state: payload.schematic_state,
        operation_results: [payload],
      };
      applySchematicAuditorPayload(nextPayload);
      setSchematicAuditorProgress((current) => [...current, "Selected blocker removed and audit refreshed"]);
    } catch (error) {
      setSchematicAuditorState((current) => ({
        ...normalizeSchematicAuditorState(current),
        status: "failed",
        error: error?.message || "The schematic operation was not applied.",
      }));
    } finally {
      setSchematicAuditorBusy(false);
      setSchematicAuditorStartedAt(null);
      setSchematicAuditorActivityLabel("");
    }
  }, [schematicAuditorBusy, connectionWorkspaceState, schematicSourceRevision, requestAuditor, applySchematicAuditorPayload]);

  const toggleSchematicAuditorOperationSelection = useCallback((operationId, enabled) => {
    setSchematicAuditorState((current) => {
      const normalized = normalizeSchematicAuditorState(current);
      return {
        ...normalized,
        selectedOperationIds: toggleSchematicAuditorOperation(normalized.selectedOperationIds, operationId, enabled),
      };
    });
  }, []);

  const convertIdeaToArchitecture = useCallback((payload) => {
    const details = typeof payload === "string" ? { prompt: payload } : payload || {};
    const text = String(details.prompt || "").trim();
    if (!text) return null;

    const workspaceId = ensureWorkspace({
      title: details.conversationTitle || "Untitled hardware project",
      sourceConversationId: details.conversationId || null,
      sourceConversationTitle: details.conversationTitle || "",
      forceNew: true,
    });

    resetArchitectureState();
    setActiveWorkspaceId(workspaceId);
    setRequestedChatConversationId(details.conversationId || null);
    setArchitectureAssistantMode("agent");
    setQueuedArchitecturePrompt({
      id: `idea-to-architecture-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      prompt: text,
      resetConversation: true,
      workspaceId,
      mode: "agent",
      designIntentRevision: details.designIntentRevision || null,
    });
    setViewMode("architecture");
    setAssistantOpen(true);
    return workspaceId;
  }, [ensureWorkspace, resetArchitectureState]);

  const persistWorkingSchematicCandidate = useCallback((workspaces) => {
    const state = schematicCandidatePersistenceRef.current;
    const now = Date.now();
    const persist = (value) => {
      saveWorkspaces(value);
      state.lastSavedAt = Date.now();
      state.pending = null;
      if (state.timerId !== null) {
        window.clearTimeout(state.timerId);
        state.timerId = null;
      }
    };
    if (!state.lastSavedAt || now - state.lastSavedAt >= 5000) {
      persist(workspaces);
      return;
    }
    state.pending = workspaces;
    if (state.timerId !== null) return;
    const waitMs = Math.max(50, 5000 - (now - state.lastSavedAt));
    state.timerId = window.setTimeout(() => {
      const pending = state.pending;
      state.timerId = null;
      if (pending) persist(pending);
    }, waitMs);
  }, []);

  useEffect(() => () => {
    const state = schematicCandidatePersistenceRef.current;
    if (state.timerId !== null) window.clearTimeout(state.timerId);
  }, []);

  const handleSchematicHydrated = useCallback((receipt) => {
    const commitId = String(receipt?.commitId || "");
    if (!commitId) return;
    const pending = schematicHydrationWaitersRef.current.get(commitId);
    if (!pending) return;
    window.clearTimeout(pending.timeoutId);
    schematicHydrationWaitersRef.current.delete(commitId);
    const inspection = inspectSchematicHydrationReceipt(receipt, pending.expected);
    if (!inspection.ok) {
      pending.reject(new Error(inspection.errors.join(" ") || "The schematic editor did not hydrate the generated circuit."));
      return;
    }
    pending.resolve(inspection);
  }, []);

  const applyWorkingSchematicCandidate = useCallback(async (plan, architectureOverride = null, generationResult = null) => {
    const candidateStatus = normalizeSchematicGenerationStatus(
      generationResult?.status || generationResult?.progress?.status,
      "electrical_realization",
    );
    const candidateProgress = normalizeSchematicGenerationProgress(
      generationResult?.progress || {},
      candidateStatus,
    );
    const candidateRootBlockers = normalizeSchematicRootBlockers(
      generationResult?.root_blockers || generationResult?.rootBlockers || generationResult?.blockers || [],
    );
    setSchematicGenerationState({
      status: candidateStatus,
      progress: candidateProgress,
      message: String(generationResult?.message || "Maverick is building the working schematic candidate."),
      working: candidateStatus !== "complete_reviewable",
      rootBlockers: candidateRootBlockers,
    });
    if (!plan || typeof plan !== "object") {
      if (activeWorkspaceId) {
        setWorkspaces((current) => {
          const next = current.map((workspace) => workspace.id === activeWorkspaceId
            ? {
                ...workspace,
                connections: {
                  ...(workspace.connections || {}),
                  generation: {
                    status: candidateStatus,
                    progress: stripFileReferences(candidateProgress),
                    message: String(generationResult?.message || ""),
                    working: candidateStatus !== "complete_reviewable",
                    rootBlockers: stripFileReferences(candidateRootBlockers),
                    canCommit: false,
                    updatedAt: Date.now(),
                  },
                },
                updatedAt: Date.now(),
              }
            : workspace);
          persistWorkingSchematicCandidate(next);
          return next;
        });
      }
      return { ok: false, reason: "no_renderable_plan", canonical: false, candidate: true };
    }
    const generatedArchitecture = generationResult?.compiled_architecture || plan?.compiled_architecture;
    // Intermediate stream packets intentionally carry only a compact electrical
    // checkpoint. Render against the already-loaded canonical architecture,
    // while merging the checkpoint back in for resumable candidate persistence.
    const renderArchitecture = architectureOverride && typeof architectureOverride === "object"
      ? architectureOverride
      : generatedArchitecture && typeof generatedArchitecture === "object"
        ? generatedArchitecture
        : currentArchitectureForAudit();
    const architecture = generatedArchitecture && typeof generatedArchitecture === "object"
      ? { ...renderArchitecture, ...generatedArchitecture, electrical_design: generatedArchitecture.electrical_design || renderArchitecture?.electrical_design }
      : renderArchitecture;
    const title = plan?.title || architecture?.title || architectureTitle || activeWorkspace?.title || "Untitled schematic";
    const sourceRevision = Number(architecture?.architecture_revision || architectureRevision) || 1;
    const convertedState = aiSchematicPlanToState(plan || {}, renderArchitecture || architecture || {}, { title });
    const generatedPartCount = Array.isArray(convertedState?.schematicParts)
      ? convertedState.schematicParts.filter((part) => !part?.visualOnly).length
      : 0;
    const generatedTraceCount = Array.isArray(convertedState?.traces) ? convertedState.traces.length : 0;
    if (!generatedPartCount && !generatedTraceCount) {
      return { ok: false, reason: "no_renderable_content", canonical: false, candidate: true };
    }

    const generationCandidateId = String(generationResult?.candidate_id || `schematic_candidate_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`);
    const candidateBase = {
      ...convertedState,
      architectureSourceRevision: sourceRevision,
      canonicalArchitectureSource: compactArchitectureForSchematicRequest(architecture || {}),
      schematicRevision: Number(connectionWorkspaceStateRef.current?.schematicRevision || 1),
      generationCommitId: generationCandidateId,
      generationExpectedPartCount: generatedPartCount,
      generationExpectedNetCount: Array.isArray(plan?.nets) ? plan.nets.length : 0,
      manualWorkspaceOpen: false,
    };
    const mergedCandidate = mergeGeneratedSchematicWithProtectedEdits(
      connectionWorkspaceStateRef.current,
      candidateBase,
    );
    const nextState = {
      ...stampWorkingSchematicCandidate(mergedCandidate, generationResult || {}),
      schematicRootBlockers: candidateRootBlockers,
    };
    connectionWorkspaceStateRef.current = nextState;
    setConnectionWorkspaceState(nextState);
    setConnectionData(nextState.connectionData || null);
    setSchematicTitle(title);
    setSchematicSourceRevision(sourceRevision);
    setSchematicSyncStatus("candidate");
    setSchematicGenerationState({
      status: nextState.schematicGenerationStatus,
      progress: nextState.schematicGenerationProgress,
      message: String(generationResult?.message || "Working schematic candidate updated."),
      working: true,
      rootBlockers: candidateRootBlockers,
    });

    const workspaceId = activeWorkspaceId || ensureWorkspace({ title });
    setWorkspaces((current) => {
      const next = current.map((workspace) => workspace.id === workspaceId
        ? {
            ...workspace,
            title: title || workspace.title,
            sections: { ...workspace.sections, connections: true },
            hasProgress: true,
            connections: {
              ...(workspace.connections || {}),
              title,
              state: stripFileReferences(nextState),
              canonicalState: canonicalSchematicStateRef.current
                ? stripFileReferences(canonicalSchematicStateRef.current)
                : workspace.connections?.canonicalState || null,
              generation: {
                status: nextState.schematicGenerationStatus,
                progress: stripFileReferences(nextState.schematicGenerationProgress || {}),
                message: String(generationResult?.message || ""),
                working: true,
                rootBlockers: stripFileReferences(candidateRootBlockers),
                canCommit: false,
                updatedAt: Date.now(),
              },
              schematicSourceRevision: sourceRevision,
              schematicSyncStatus: "candidate",
              hasProgress: true,
            },
            updatedAt: Date.now(),
          }
        : workspace);
      persistWorkingSchematicCandidate(next);
      return next;
    });
    setActiveWorkspaceId(workspaceId);
    setViewMode("connections");
    return { ok: true, state: nextState, canonical: false, candidate: true };
  }, [activeWorkspace, activeWorkspaceId, architectureRevision, architectureTitle, currentArchitectureForAudit, ensureWorkspace, persistWorkingSchematicCandidate]);

  const applyGeneratedSchematicPlan = useCallback(async (plan, architectureOverride = null, generationResult = null) => {
    const releaseStatus = normalizeSchematicGenerationStatus(generationResult?.status, "draft_projection");
    if (generationResult && (generationResult?.can_commit !== true || releaseStatus !== "complete_reviewable")) {
      return applyWorkingSchematicCandidate(plan, architectureOverride, generationResult);
    }
    const generatedArchitecture = generationResult?.compiled_architecture || plan?.compiled_architecture;
    const architecture = generatedArchitecture && typeof generatedArchitecture === "object"
      ? generatedArchitecture
      : architectureOverride && typeof architectureOverride === "object"
        ? architectureOverride
        : currentArchitectureForAudit();
    const generationIssues = schematicGenerationIssues(generationResult || {});
    const generationAuditorState = normalizeSchematicAuditorState({
      ...EMPTY_SCHEMATIC_AUDITOR_STATE,
      status: generationIssues.length ? "review_required" : "idle",
      issues: generationIssues,
      updatedAt: Date.now(),
    });
    const title = plan?.title || architecture?.title || architectureTitle || activeWorkspace?.title || "Untitled schematic";
    const sourceRevision = Number(architecture?.architecture_revision || architectureRevision) || 1;
    const convertedState = aiSchematicPlanToState(plan || {}, architecture || {}, { title });
    const generatedPartCount = Array.isArray(convertedState?.schematicParts)
      ? convertedState.schematicParts.filter((part) => !part?.visualOnly).length
      : 0;
    const generatedTraceCount = Array.isArray(convertedState?.traces) ? convertedState.traces.length : 0;
    const semanticNetCount = Array.isArray(plan?.nets) ? plan.nets.length : 0;
    if (!generatedPartCount) {
      throw new Error("The generated semantic plan contained no renderable electrical parts, so it was not committed.");
    }
    if (semanticNetCount > 0 && !generatedTraceCount) {
      throw new Error("The generated semantic plan contained electrical nets, but none could be mapped into editable traces.");
    }
    const semanticRenderIssues = Array.isArray(convertedState?.renderedSemanticIssues)
      ? convertedState.renderedSemanticIssues.filter((issue) => issue?.severity === "structural_blockers")
      : [];
    if (semanticRenderIssues.length) {
      const summary = semanticRenderIssues
        .slice(0, 3)
        .map((issue) => issue?.message || issue?.code)
        .filter(Boolean)
        .join(" ");
      throw new Error(
        `The generated schematic did not preserve the canonical semantic netlist and was not committed.${summary ? ` ${summary}` : ""}`,
      );
    }

    const generationCommitId = `schematic_generation_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const schematicManifest = buildArtifactManifest({
      architecture,
      artifactType: "schematic",
      sourceRevision,
      metadata: {
        generatorVersion: generationResult?.generator_version || plan?.generator_version,
        modelProvider: generationResult?.model_provider || plan?.model_provider,
        modelDeployment: generationResult?.model_deployment || plan?.model_deployment,
        promptVersion: generationResult?.prompt_version || plan?.prompt_version,
        inputHash: generationResult?.input_hash || plan?.input_hash,
        generationStatus: "complete_reviewable",
        validationStatus: generationAuditorState?.status === "blocked" ? "blocked" : "valid",
        humanApprovalStatus: "approved",
      },
    });
    const reviewingGeneration = {
      ...(generationResult || {}),
      status: "reviewing",
      release_status: "working_candidate",
      progress: {
        ...(generationResult?.progress || {}),
        status: "reviewing",
        maverick_continuing_automatically: true,
      },
      message: String(generationResult?.message || "Working schematic candidate is rendered and entering final review."),
    };
    const generatedState = stampWorkingSchematicCandidate(stampGeneratedArtifact({
      ...convertedState,
      architectureSourceRevision: sourceRevision,
      canonicalArchitectureSource: compactArchitectureForSchematicRequest(architecture || {}),
      schematicRevision: Number(connectionWorkspaceStateRef.current?.schematicRevision || 1),
      supportAutoMaterializationEligible: true,
      schematicAuditor: generationAuditorState,
      generationCommitId,
      generationExpectedPartCount: generatedPartCount,
      generationExpectedNetCount: semanticNetCount,
      manualWorkspaceOpen: false,
    }, schematicManifest), reviewingGeneration);
    const nextState = stampWorkingSchematicCandidate(stampGeneratedArtifact({
      ...mergeGeneratedSchematicWithProtectedEdits(connectionWorkspaceState, generatedState),
      generationCommitId,
      generationExpectedPartCount: generatedPartCount,
      generationExpectedNetCount: semanticNetCount,
    }, schematicManifest), reviewingGeneration);
    const workspaceId = activeWorkspaceId || ensureWorkspace({ title });
    const hydrationPromise = new Promise((resolve, reject) => {
      const timeoutId = window.setTimeout(() => {
        schematicHydrationWaitersRef.current.delete(generationCommitId);
        reject(new Error("The generated schematic candidate was created, but the editor did not confirm that it rendered. The prior canonical schematic was preserved."));
      }, 30000);
      schematicHydrationWaitersRef.current.set(generationCommitId, {
        resolve,
        reject,
        timeoutId,
        expected: {
          commitId: generationCommitId,
          partCount: generatedPartCount,
          netCount: semanticNetCount,
        },
      });
    });
    const nextMaterials = Array.isArray(architecture?.materials) ? architecture.materials : materials;
    const converted = architectureToCanvas(architecture || {});
    const nextBomSections = converted.bom || bomSections;
    const nextValidationSummary = summarizeArchitectureValidation(architecture || {});
    const nextSafetyNotes = Array.isArray(architecture?.safety_notes) ? architecture.safety_notes : safetyNotes;
    const nextAssumptions = Array.isArray(architecture?.assumptions) ? architecture.assumptions : assumptions;

    connectionWorkspaceStateRef.current = nextState;
    setConnectionWorkspaceState(nextState);
    setSchematicGenerationState({
      status: "reviewing",
      progress: nextState.schematicGenerationProgress,
      message: "Working schematic candidate is visible while deterministic render review and compact electrical review run.",
      working: true,
      rootBlockers: normalizeSchematicRootBlockers(generationResult?.root_blockers || generationResult?.blockers || []),
    });
    setSchematicPatchHistory([]);
    setConnectionData(nextState.connectionData || null);
    setSchematicTitle(title);
    setSchematicMaterials(nextMaterials);
    setSchematicBomSections(nextBomSections);
    setSchematicArchitectureValidationSummary(nextValidationSummary);
    setSchematicConversionValidationSummary(null);
    setSchematicSafetyNotes(nextSafetyNotes);
    setSchematicAssumptions(nextAssumptions);
    setSchematicEvidence({ ...EMPTY_SCHEMATIC_EVIDENCE });
    setSchematicAuditorState(generationAuditorState);
    setSchematicAuditorBusy(false);
    setSchematicAuditorProgress([]);
    setSchematicSourceRevision(sourceRevision);
    setSchematicSyncStatus("candidate");
    setWorkspaces((current) => {
      const next = current.map((workspace) => workspace.id === workspaceId
      ? {
          ...workspace,
          title: title || workspace.title,
          sections: { ...workspace.sections, connections: true },
          hasProgress: true,
          connections: {
            ...(workspace.connections || {}),
            title,
            state: stripFileReferences(nextState),
            canonicalState: canonicalSchematicStateRef.current
              ? stripFileReferences(canonicalSchematicStateRef.current)
              : workspace.connections?.canonicalState || null,
            generation: {
              status: "reviewing",
              progress: stripFileReferences(nextState.schematicGenerationProgress || {}),
              message: "Working schematic candidate is rendered; final release review is running.",
              working: true,
              canCommit: false,
              updatedAt: Date.now(),
            },
            connectionData: stripFileReferences(nextState.connectionData || null),
            materials: stripFileReferences(nextMaterials),
            bomSections: stripFileReferences(nextBomSections),
            validationSummary: stripFileReferences(nextValidationSummary),
            architectureValidationSummary: stripFileReferences(nextValidationSummary),
            conversionValidationSummary: null,
            safetyNotes: stripFileReferences(nextSafetyNotes),
            assumptions: stripFileReferences(nextAssumptions),
            evidence: { ...EMPTY_SCHEMATIC_EVIDENCE },
            schematicAuditor: stripFileReferences(generationAuditorState),
            assistantMessages: stripFileReferences(schematicAssistantMessages || []),
            assistantMode: schematicAssistantMode,
            patchHistory: [],
            schematicSourceRevision: sourceRevision,
            schematicSyncStatus: "candidate",
            hasProgress: true,
          },
          updatedAt: Date.now(),
        }
      : workspace);
      saveWorkspaces(next);
      return next;
    });
    setActiveWorkspaceId(workspaceId);
    setViewMode("connections");
    setSidebarOpen(false);

    try {
      const hydrationReceipt = await hydrationPromise;
      const autoIndependentReview = String(
        import.meta.env.VITE_SCHEMATIC_AUTO_INDEPENDENT_REVIEW ?? "true",
      ).toLowerCase() !== "false";
      if (!autoIndependentReview) {
        return {
          ok: true,
          state: nextState,
          commitId: generationCommitId,
          partCount: hydrationReceipt.partCount,
          traceCount: hydrationReceipt.traceCount,
          independentReview: null,
          reviewDeferred: true,
        };
      }

      schematicReviewGenerationRef.current = generationCommitId;
      setAssistantOpen(true);
      setSchematicAuditorBusy(true);
      setSchematicAuditorStartedAt(Date.now());
      setSchematicAuditorActivityLabel("Deterministic render review + compact independent circuit review");
      setSchematicAuditorProgress([
        "Checking rendered connectivity against the canonical semantic netlist",
        "Applying safe deterministic render repairs when available",
        "Reviewing compact parts, pins, nets, support circuits, calculations, and evidence",
      ]);
      setSchematicAuditorState((current) => normalizeSchematicAuditorState({
        ...normalizeSchematicAuditorState(current),
        status: "running",
        error: "",
        updatedAt: Date.now(),
      }));

      const runAutomaticIndependentReview = async () => {
        try {
          const independentReview = await requestAuditor("api/review/orchestrate", {
            artifact_type: "schematic",
            architecture: stripFileReferences({
              architecture_revision: architecture?.architecture_revision || sourceRevision,
              electrical_design: architecture?.electrical_design || architecture?.system_model?.electrical_design || {},
            }),
            schematic_state: compactSchematicStateForApi(nextState),
            user_requirements: "Final circuit review uses only canonical Electrical Realization semantics; render review is deterministic.",
            review_focus: "deterministic_render_then_compact_electrical_review",
            max_cycles: 3,
            parent_review_run_id: architecture?.review_orchestrator?.review_run_id || "",
          });
          if (schematicReviewGenerationRef.current !== generationCommitId) return;

          const reviewedState = independentReview.schematic_state || nextState;
          const visibleReviewIssues = currentSchematicReviewIssues(
            generationIssues,
            independentReview,
          );
          const latestState = connectionWorkspaceStateRef.current || nextState;
          const sameGeneration = String(latestState?.generationCommitId || "") === generationCommitId;
          const sameRevision = Number(latestState?.schematicRevision || 1) === Number(nextState?.schematicRevision || 1);
          const reviewApproved = independentReview.status === "approved" && !visibleReviewIssues.length;
          if (sameGeneration && sameRevision) {
            const mergedReviewedState = mergeSchematicStateManualPositions(latestState, reviewedState);
            const reviewedGeneration = {
              ...(generationResult || {}),
              generation_receipt: generationResult?.generation_receipt || {},
              review_status: independentReview.status || "review_required",
              release_status: reviewApproved ? "released" : "working_candidate",
              status: reviewApproved ? "complete_reviewable" : "electrically_blocked",
              progress: {
                ...(generationResult?.progress || {}),
                status: reviewApproved ? "complete_reviewable" : "electrically_blocked",
                maverick_continuing_automatically: false,
              },
              message: reviewApproved
                ? "Final deterministic render and compact circuit review passed; canonical schematic released."
                : "Final review did not release this candidate; the previous canonical schematic is preserved.",
            };
            const finalizedState = reviewApproved
              ? stampCanonicalSchematic(mergedReviewedState, reviewedGeneration)
              : stampWorkingSchematicCandidate(mergedReviewedState, reviewedGeneration);
            connectionWorkspaceStateRef.current = finalizedState;
            setConnectionWorkspaceState(finalizedState);
            setSchematicGenerationState({
              status: reviewApproved ? "complete_reviewable" : "electrically_blocked",
              progress: finalizedState.schematicGenerationProgress,
              message: reviewedGeneration.message,
              working: !reviewApproved,
              rootBlockers: reviewApproved
                ? []
                : normalizeSchematicRootBlockers(generationResult?.root_blockers || generationResult?.blockers || []),
            });
            setSchematicSyncStatus(reviewApproved ? "synced" : "candidate");
            if (reviewApproved) {
              canonicalSchematicStateRef.current = finalizedState;
              setCanonicalSchematicState(finalizedState);
              setSchematicSourceRevision(Number(independentReview.architecture_source_revision || sourceRevision));
              markDerivedArtifactCurrent(
                "schematic",
                `Canonical schematic released after final review for system revision ${sourceRevision}.`,
                {
                  sourceRevision,
                  manifest: schematicManifest,
                  generationStatus: "complete_reviewable",
                  validationStatus: "valid",
                  humanApprovalStatus: "approved",
                },
              );
            }
          }

          const nextAuditorState = schematicAuditorStateFromResponse(
            connectionWorkspaceStateRef.current?.schematicAuditor || EMPTY_SCHEMATIC_AUDITOR_STATE,
            {
              ...(independentReview.audit || {}),
              schematic_auditor_run_id: independentReview.review_run_id,
              status: independentReview.status,
              remaining_issues: visibleReviewIssues,
              validation_counts: independentReview.validation_counts,
              pending_decision: independentReview.pending_decision || null,
              schematic_revision_after: independentReview.schematic_revision,
            },
            { status: independentReview.status === "approved" && !visibleReviewIssues.length ? "complete" : "review_required" },
          );
          setSchematicAuditorState(nextAuditorState);
          setSchematicAuditorProgress((current) => [
            ...current,
            reviewApproved
              ? "Deterministic render review and compact circuit review approved release"
              : `Final review completed with ${visibleReviewIssues.length} remaining issue${visibleReviewIssues.length === 1 ? "" : "s"}; candidate remains noncanonical`,
          ]);
          if (schematicStructuralBlockerCount({ issues: [] }, { issues: visibleReviewIssues }) > 0) {
            setSchematicSidebarTab("blockers");
            setSidebarOpen(false);
            setAssistantOpen(true);
          }
          if (independentReview.pending_decision?.artifact_scope === "architecture") {
            setAuditorState((current) => auditorStateFromReviewResult(current, {
              ...independentReview,
              architecture,
              design_revision: sourceRevision,
            }));
            setArchitectureSidebarTab("auditor");
          }
          setWorkspaces((current) => {
            const updated = current.map((workspace) => workspace.id === workspaceId
              ? {
                  ...workspace,
                  connections: {
                    ...(workspace.connections || {}),
                    state: sameGeneration && sameRevision
                      ? stripFileReferences(connectionWorkspaceStateRef.current || reviewedState)
                      : workspace.connections?.state,
                    canonicalState: sameGeneration && sameRevision && reviewApproved
                      ? stripFileReferences(canonicalSchematicStateRef.current)
                      : workspace.connections?.canonicalState || null,
                    generation: sameGeneration && sameRevision
                      ? {
                          status: reviewApproved ? "complete_reviewable" : "electrically_blocked",
                          progress: stripFileReferences(connectionWorkspaceStateRef.current?.schematicGenerationProgress || {}),
                          message: reviewApproved
                            ? "Canonical schematic released after final review."
                            : "Working candidate failed final release review; prior canonical preserved.",
                          working: !reviewApproved,
                          canCommit: reviewApproved,
                          updatedAt: Date.now(),
                        }
                      : workspace.connections?.generation,
                    schematicAuditor: stripFileReferences(nextAuditorState),
                  },
                  updatedAt: Date.now(),
                }
              : workspace);
            saveWorkspaces(updated);
            return updated;
          });
        } catch (reviewError) {
          if (schematicReviewGenerationRef.current !== generationCommitId) return;
          console.error("Automatic zero-memory schematic review failed", reviewError);
          const failureMessage = reviewError?.message || "Automatic zero-memory schematic review failed.";
          const latestCandidate = connectionWorkspaceStateRef.current || nextState;
          const failedCandidate = stampWorkingSchematicCandidate(latestCandidate, {
            ...(generationResult || {}),
            status: "electrically_blocked",
            release_status: "working_candidate",
            review_status: "review_failed",
            progress: {
              ...(latestCandidate?.schematicGenerationProgress || generationResult?.progress || {}),
              status: "electrically_blocked",
              maverick_continuing_automatically: false,
            },
            message: `Final review failed before release: ${failureMessage} The previous canonical schematic is preserved.`,
          });
          connectionWorkspaceStateRef.current = failedCandidate;
          setConnectionWorkspaceState(failedCandidate);
          setSchematicGenerationState({
            status: "electrically_blocked",
            progress: failedCandidate.schematicGenerationProgress,
            message: failedCandidate.candidateMessage,
            working: true,
            rootBlockers: normalizeSchematicRootBlockers(generationResult?.root_blockers || generationResult?.blockers || []),
          });
          setSchematicSyncStatus("candidate");
          setSchematicAuditorState((current) => normalizeSchematicAuditorState({
            ...normalizeSchematicAuditorState(current),
            status: "failed",
            error: failureMessage,
          }));
          setSchematicAuditorProgress((current) => [
            ...current,
            failureMessage,
          ]);
          setWorkspaces((current) => {
            const updated = current.map((workspace) => workspace.id === workspaceId
              ? {
                  ...workspace,
                  connections: {
                    ...(workspace.connections || {}),
                    state: stripFileReferences(failedCandidate),
                    canonicalState: workspace.connections?.canonicalState || (canonicalSchematicStateRef.current ? stripFileReferences(canonicalSchematicStateRef.current) : null),
                    generation: {
                      status: "electrically_blocked",
                      progress: stripFileReferences(failedCandidate.schematicGenerationProgress || {}),
                      message: failedCandidate.candidateMessage,
                      working: true,
                      canCommit: false,
                      updatedAt: Date.now(),
                    },
                    schematicSyncStatus: "candidate",
                  },
                  updatedAt: Date.now(),
                }
              : workspace);
            saveWorkspaces(updated);
            return updated;
          });
        } finally {
          if (schematicReviewGenerationRef.current === generationCommitId) {
            setSchematicAuditorBusy(false);
            setSchematicAuditorStartedAt(null);
            setSchematicAuditorActivityLabel("");
          }
        }
      };

      void runAutomaticIndependentReview();
      return {
        ok: true,
        state: nextState,
        commitId: generationCommitId,
        partCount: hydrationReceipt.partCount,
        traceCount: hydrationReceipt.traceCount,
        independentReview: null,
        reviewQueued: true,
      };
    } catch (error) {
      const pending = schematicHydrationWaitersRef.current.get(generationCommitId);
      if (pending) {
        window.clearTimeout(pending.timeoutId);
        schematicHydrationWaitersRef.current.delete(generationCommitId);
      }
      throw error;
    }
  }, [
    activeWorkspace,
    activeWorkspaceId,
    architectureRevision,
    architectureTitle,
    assumptions,
    bomSections,
    connectionWorkspaceState,
    currentArchitectureForAudit,
    ensureWorkspace,
    handleSchematicHydrated,
    markDerivedArtifactCurrent,
    materials,
    safetyNotes,
    schematicAssistantMessages,
    schematicAssistantMode,
    requestAuditor,
    applyWorkingSchematicCandidate,
  ]);

  const queueAiSchematicGeneration = useCallback(({
    replaceExisting = false,
    synchronizationContext = null,
    allowWorkingArchitecture = false,
    userConfirmedBlockerOverride = false,
  } = {}) => {
    const hasExisting = schematicStateHasGeneratedContent(connectionWorkspaceState);
    if (hasExisting && !replaceExisting) {
      setViewMode("connections");
      setSidebarOpen(false);
      setAssistantOpen(true);
      return;
    }
    const architecture = currentArchitectureForAudit();
    if (!architectureHasUsableGraph(architecture)) {
      setConnectionError("Create a system architecture with components and connections before converting it to a schematic.");
      setViewMode("connections");
      setSidebarOpen(false);
      setAssistantOpen(true);
      return;
    }
    const releasedArchitecture = architectureAllowsDownstreamGeneration(architecture);
    const draftOverride = Boolean(
      !releasedArchitecture
      && allowWorkingArchitecture
      && userConfirmedBlockerOverride
      && architectureAllowsDraftGeneration(architecture)
    );
    if (!releasedArchitecture && !draftOverride) {
      setConnectionError("Resolve the architecture blockers or explicitly continue with a draft.");
      setViewMode("connections");
      setSidebarOpen(false);
      setAssistantOpen(true);
      return;
    }
    setConnectionError("");
    const basePrompt = buildArchitectureSchematicPrompt({
      architecture,
      fallbackTitle: architectureTitle || "this hardware system",
      validationIssues: validationSummary?.issues,
    });
    const personalizedPrompt = synchronizationContext
      ? `${buildArtifactSynchronizationRequest({
          artifactId: "schematic",
          architecture,
          latestChange: synchronizationContext.latestChange,
          reason: synchronizationContext.reason,
        })} ${basePrompt}`
      : basePrompt;
    setViewMode("connections");
    setSidebarOpen(false);
    setAssistantOpen(true);
    setSchematicPrompting(true);
    setSchematicAssistantMode("agent");
    setQueuedSchematicPrompt({
      id: `architecture-to-schematic-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      prompt: personalizedPrompt,
      displayPrompt: draftOverride
        ? "Create a draft schematic from the current working architecture."
        : "Create a complete editable schematic from the current zero-blocker architecture.",
      mode: "agent",
      action: "generate_from_architecture",
      resetConversation: !hasExisting,
      allowWorkingArchitecture: draftOverride,
      userConfirmedBlockerOverride: draftOverride,
      architecture,
    });
  }, [architectureTitle, connectionWorkspaceState, currentArchitectureForAudit, validationSummary]);

  const createSchematicFromCurrentArchitecture = useCallback(() => {
    queueAiSchematicGeneration({ replaceExisting: false });
  }, [queueAiSchematicGeneration]);

  const createDraftSchematicFromCurrentArchitecture = useCallback(() => {
    queueAiSchematicGeneration({
      replaceExisting: false,
      allowWorkingArchitecture: true,
      userConfirmedBlockerOverride: true,
    });
  }, [queueAiSchematicGeneration]);

  const createManualSchematicWorkspace = useCallback(() => {
    const title = architectureTitle || activeWorkspace?.title || "Untitled schematic";
    const workspaceId = activeWorkspaceId || ensureWorkspace({ title });
    const blankState = {
      schemaVersion: 1,
      schematicRevision: 1,
      generatedAt: Date.now(),
      manualWorkspaceOpen: true,
      schematicParts: [],
      traces: [],
      strapTraces: [],
      connectionDisplayModes: { power: "labels", buses: "labels" },
      zoom: 1,
      offset: { x: 0, y: 0 },
    };
    setConnectionWorkspaceState(blankState);
    setConnectionData(null);
    setSchematicTitle(title);
    setSchematicSyncStatus("manual");
    setActiveWorkspaceId(workspaceId);
    setViewMode("connections");
    setSidebarOpen(false);
    setAssistantOpen(true);
    setWorkspaces((current) => {
      const next = current.map((workspace) => workspace.id === workspaceId
        ? {
            ...workspace,
            title: workspace.title || title,
            sections: { ...workspace.sections, connections: true },
            connections: {
              ...(workspace.connections || {}),
              title,
              state: stripFileReferences(blankState),
              connectionData: null,
              schematicSyncStatus: "manual",
              hasProgress: true,
            },
            hasProgress: true,
            updatedAt: Date.now(),
          }
        : workspace);
      saveWorkspaces(next);
      return next;
    });
  }, [activeWorkspace, activeWorkspaceId, architectureTitle, ensureWorkspace]);

  const applyGeneratedVirtualPrototype = useCallback((nextPrototype, result = {}) => {
    if (!nextPrototype || !Array.isArray(nextPrototype.parts)) return null;
    const title = nextPrototype?.assembly?.name || architectureTitle || activeWorkspace?.title || "Virtual Prototype";
    const workspaceId = activeWorkspaceId || ensureWorkspace({ title });
    const rawPrototype = stripFileReferences(nextPrototype);
    const committed = result?.preview_only !== true;
    const prototypeSourceRevision = Number(
      architectureRevision
        || rawPrototype?.source_architecture_revision
        || rawPrototype?.architecture_source_revision
        || 1,
    ) || 1;
    const prototypeManifest = buildArtifactManifest({
      architecture: architectureModel,
      artifactType: "virtual_prototype",
      sourceRevision: prototypeSourceRevision,
      metadata: {
        generatorVersion: result?.generator_version || rawPrototype?.generator_version,
        modelProvider: result?.model_provider || rawPrototype?.model_provider,
        modelDeployment: result?.model_deployment || rawPrototype?.model_deployment,
        promptVersion: result?.prompt_version || rawPrototype?.prompt_version,
        inputHash: result?.input_hash || rawPrototype?.input_hash,
        generationStatus: result?.generation_status || "complete",
        validationStatus: result?.validation_status || "valid",
        humanApprovalStatus: committed ? "approved" : "pending",
      },
    });
    const cleanPrototype = stampGeneratedArtifact({
      ...rawPrototype,
      architecture_source_revision: prototypeSourceRevision,
      source_architecture_revision: prototypeSourceRevision,
      review_status: committed ? "current" : "requires_review",
      preview_only: !committed,
      stale_reason: committed ? "" : (rawPrototype?.stale_reason || "Preview generated; commit is still required."),
    }, prototypeManifest);
    const sceneProfile = prototypeSceneProfile(cleanPrototype);
    const splitScene = Boolean(sceneProfile?.aircraftPartIds?.length && sceneProfile?.groundPartIds?.length);
    const hiddenPartIds = splitScene ? sceneProfile.groundPartIds : [];
    const baseView = defaultPrototypeViewState({
      ...prototypeViewState,
      showLabels: false,
      showRegions: false,
      showAssemblyLinks: false,
      activeScene: splitScene ? "aircraft" : "all",
      hiddenPartIds,
      // A newly generated artifact owns fresh geometry. Reusing placement
      // overrides from the previous artifact can move matching IDs far outside
      // the new assembly and make the result appear to generate "off grid".
      placementOverrides: {},
      selectedPartId: cleanPrototype.parts.some((part) => part.id === prototypeViewState.selectedPartId)
        ? prototypeViewState.selectedPartId
        : "",
    });
    const nextView = {
      ...baseView,
      camera: fittedPrototypeCamera(cleanPrototype, baseView.camera, {
        hiddenPartIds,
        resetOrientation: true,
      }),
    };
    setVirtualPrototypeState(cleanPrototype);
    setPrototypeViewState(nextView);
    if (committed) {
      markDerivedArtifactCurrent(
        "virtual_prototype",
        `Virtual Prototype generated from canonical system revision ${prototypeSourceRevision}.`,
        {
          sourceRevision: prototypeSourceRevision,
          manifest: prototypeManifest,
          generationStatus: result?.generation_status || "complete",
          validationStatus: result?.validation_status || "valid",
          humanApprovalStatus: "approved",
        },
      );
    }
    setWorkspaces((current) => {
      const next = current.map((workspace) => workspace.id === workspaceId
        ? {
            ...workspace,
            title: workspace.title || title,
            sections: { ...workspace.sections, virtualPrototype: true },
            activeSection: "virtual_prototype",
            virtualPrototype: cleanPrototype,
            prototypeViewState: stripFileReferences(nextView),
            prototypeGeneration: {
              status: result?.generation_status || "complete",
              previewOnly: result?.preview_only === true,
              blockers: stripFileReferences(result?.blockers || []),
              architectureChangeProposals: stripFileReferences(result?.architecture_change_proposals || []),
              generatedAt: Date.now(),
            },
            hasProgress: true,
            updatedAt: Date.now(),
          }
        : workspace);
      saveWorkspaces(next);
      return next;
    });
    setActiveWorkspaceId(workspaceId);
    return cleanPrototype;
  }, [activeWorkspace, activeWorkspaceId, architectureModel, architectureRevision, architectureTitle, ensureWorkspace, markDerivedArtifactCurrent, prototypeViewState]);

  const queueVirtualPrototypeGeneration = useCallback(({
    replaceExisting = false,
    synchronizationContext = null,
    allowWorkingArchitecture = false,
    userConfirmedBlockerOverride = false,
  } = {}) => {
    const architecture = currentArchitectureForAudit();
    const hasExisting = Boolean(virtualPrototypeState?.parts?.length);
    setViewMode("virtual_prototype");
    setSidebarOpen(false);
    setAssistantOpen(true);
    setPrototypeAssistantMode("agent");
    if (!architecture?.components?.length && !nodes.length) {
      setPrototypePrompting(false);
      return;
    }
    const releasedArchitecture = architectureAllowsDownstreamGeneration(architecture);
    const draftOverride = Boolean(
      !releasedArchitecture
      && allowWorkingArchitecture
      && userConfirmedBlockerOverride
      && architectureAllowsDraftGeneration(architecture)
    );
    if (!releasedArchitecture && !draftOverride) {
      setPrototypePrompting(false);
      setPrototypeAssistantMessages((current) => [
        ...(Array.isArray(current) ? current : []),
        {
          role: "assistant",
          content: "Virtual Prototype generation is locked until a zero-structural-blocker architecture is committed as the active revision.",
        },
      ]);
      return;
    }
    if (hasExisting && !replaceExisting) {
      setPrototypePrompting(false);
      return;
    }
    setPrototypePrompting(true);
    const mechanicalNodes = (architecture?.system_map?.nodes || [])
      .filter((node) => node?.domain === "mechanical" || node?.domain === "requirements")
      .map((node) => node?.label || node?.id)
      .filter(Boolean)
      .slice(0, 12);
    const physicalComponents = (architecture?.components || [])
      .filter((component) => !/software|firmware/i.test(`${component?.layer || ""} ${component?.type || ""}`))
      .map((component) => component?.label || component?.id)
      .filter(Boolean)
      .slice(0, 24);
    const generationPrompt = [
      `Create a constrained Virtual Prototype for ${architecture?.title || architectureTitle || "this hardware product"}.`,
      mechanicalNodes.length ? `Use these physical requirements and mechanical systems: ${mechanicalNodes.join(", ")}.` : "Infer the primary physical assembly from the canonical system model.",
      physicalComponents.length ? `Place and trace these physical components: ${physicalComponents.join(", ")}.` : "Represent every carried physical component that has a meaningful location.",
      "Reason about the primary structure, parent-child assemblies, symmetric placement, mounting surfaces, sensor orientation, actuator-to-load relationships, power-component placement, payload or working regions, service access, airflow, clearances, mass, and center-of-gravity implications.",
      "For a multirotor, create exactly one airframe, four distinct arm-tip motors, and four actual shaft-mounted propellers. Never use duplicate drone frames as propeller or motor instances.",
      "Use only constrained primitives and structured millimeter dimensions. Mark estimated dimensions and unresolved placement honestly. Do not produce CAD code, mesh data, simulation claims, or manufacturing geometry.",
      "Validate traceability and obvious overlap, repair the candidate iteratively, and return the best safe complete or useful partial prototype with actionable blockers.",
    ].join(" ");
    const prompt = synchronizationContext
      ? `${buildArtifactSynchronizationRequest({
          artifactId: "virtual_prototype",
          architecture,
          latestChange: synchronizationContext.latestChange,
          reason: synchronizationContext.reason,
        })} ${generationPrompt}`
      : generationPrompt;
    setQueuedPrototypePrompt({
      id: `architecture-to-prototype-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      prompt,
      resetConversation: !hasExisting,
      allowWorkingArchitecture: draftOverride,
      userConfirmedBlockerOverride: draftOverride,
    });
  }, [architectureTitle, currentArchitectureForAudit, nodes.length, virtualPrototypeState]);

  const applyGeneratedSoftwareWorkspace = useCallback((nextWorkspace) => {
    const normalizedWorkspace = normalizeSoftwareWorkspace(nextWorkspace);
    if (!softwareWorkspaceHasContent(normalizedWorkspace)) return null;
    const title = architectureTitle || activeWorkspace?.title || normalizedWorkspace.project_name || "Software Workspace";
    const workspaceId = activeWorkspaceId || ensureWorkspace({ title });
    const softwareSourceRevision = Number(
      normalizedWorkspace.source_system_revision
        || normalizedWorkspace.system_revision
        || normalizedWorkspace.architecture_revision
        || normalizedWorkspace.metadata?.source_system_revision
        || architectureRevision
        || 1,
    ) || 1;
    const previewOnly = normalizedWorkspace.preview_only === true || normalizedWorkspace.canonical_status === "draft";
    const firmwareManifest = buildArtifactManifest({
      architecture: architectureModel,
      artifactType: "firmware_workspace",
      sourceRevision: softwareSourceRevision,
      metadata: {
        generatorVersion: normalizedWorkspace.generator_version,
        modelProvider: normalizedWorkspace.model_provider,
        modelDeployment: normalizedWorkspace.model_deployment,
        promptVersion: normalizedWorkspace.prompt_version,
        inputHash: normalizedWorkspace.input_hash,
        generationStatus: normalizedWorkspace.generation_status || "complete",
        validationStatus: normalizedWorkspace.validation?.ok === false ? "failed" : "valid",
        humanApprovalStatus: previewOnly ? "pending" : "approved",
      },
    });
    const cleanWorkspace = stampGeneratedArtifact(normalizedWorkspace, firmwareManifest);
    setSoftwareWorkspaceState(cleanWorkspace);
    setSoftwareWorkspaceError("");
    if (!previewOnly) {
      markDerivedArtifactCurrent(
        "software_workspace",
        `Firmware workspace generated from canonical system revision ${softwareSourceRevision}.`,
        {
          sourceRevision: softwareSourceRevision,
          manifest: firmwareManifest,
          generatorVersion: cleanWorkspace.generator_version,
          modelProvider: cleanWorkspace.model_provider,
          modelDeployment: cleanWorkspace.model_deployment,
          promptVersion: cleanWorkspace.prompt_version,
          inputHash: cleanWorkspace.input_hash,
          generationStatus: cleanWorkspace.generation_status || "complete",
          validationStatus: cleanWorkspace.validation?.ok === false ? "failed" : "valid",
          humanApprovalStatus: "approved",
        },
      );
    }
    setWorkspaces((current) => {
      const next = current.map((workspace) => workspace.id === workspaceId
        ? {
            ...workspace,
            sections: { ...workspace.sections, softwareWorkspace: true },
            activeSection: "software_workspace",
            softwareWorkspace: stripFileReferences(cleanWorkspace),
            hasProgress: true,
            updatedAt: Date.now(),
          }
        : workspace);
      saveWorkspaces(next);
      return next;
    });
    setActiveWorkspaceId(workspaceId);
    return cleanWorkspace;
  }, [activeWorkspace, activeWorkspaceId, architectureModel, architectureRevision, architectureTitle, ensureWorkspace, markDerivedArtifactCurrent]);

  const persistSoftwareWorkspaceState = useCallback((nextWorkspace) => {
    setSoftwareWorkspaceState(normalizeSoftwareWorkspace(nextWorkspace));
    setSoftwareWorkspaceError("");
  }, []);

  const queueSoftwareWorkspaceGeneration = useCallback(async ({
    replaceExisting = false,
    prompt = "",
    onProgress,
    skipConfirmation = false,
    allowWorkingArchitecture = false,
    userConfirmedBlockerOverride = false,
  } = {}) => {
    const architecture = currentArchitectureForAudit();
    const hasExisting = softwareWorkspaceHasContent(softwareWorkspaceState);
    const requestedIntent = String(prompt || "").trim();
    setViewMode("software_workspace");
    setSidebarOpen(false);
    setAssistantOpen(false);
    setSoftwareWorkspaceError("");

    // Navigation only opens the workspace. Actual generation starts from the
    // centered artifact gate, which supplies a canonical project-wide intent.
    if (!requestedIntent) return null;
    if (hasExisting && !replaceExisting) return null;
    if (!architecture?.components?.length && !nodes.length) {
      const error = new Error("Generate or load a canonical system design before creating firmware.");
      setSoftwareWorkspaceError(error.message);
      throw error;
    }
    const releasedArchitecture = architectureAllowsDownstreamGeneration(architecture);
    const draftOverride = Boolean(
      !releasedArchitecture
      && allowWorkingArchitecture
      && userConfirmedBlockerOverride
      && architectureAllowsDraftGeneration(architecture)
    );
    if (!releasedArchitecture && !draftOverride) {
      const error = new Error(
        "Firmware generation is locked until a zero-structural-blocker architecture is committed as the active revision.",
      );
      setSoftwareWorkspaceError(error.message);
      throw error;
    }
    if (hasExisting && replaceExisting && !skipConfirmation) {
      const approved = window.confirm("Regenerate the canonical firmware artifact from the current system model and this prompt? This replaces direct code edits and approved firmware patches.");
      if (!approved) return null;
    }

    setSoftwareWorkspaceGenerating(true);
    try {
      const payload = await runArtifactGenerationExclusive({ kind: "firmware" }, async () => {
        const response = await apiFetch(apiUrl("api/software/generate/stream"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            architecture,
            user_request: requestedIntent,
            existing_workspace: hasExisting ? stripFileReferences(normalizeSoftwareWorkspace(softwareWorkspaceState)) : null,
            allow_working_architecture: draftOverride,
            user_confirmed_blocker_override: draftOverride,
          }),
        });
        if (!response.ok && !response.body) {
          const result = await response.json().catch(() => ({}));
          throw new Error(result?.error || "The software workspace could not be generated.");
        }
        return readNdjsonResponse(response, onProgress);
      });
      const applied = applyGeneratedSoftwareWorkspace(payload?.workspace);
      if (!applied) throw new Error("The Software Agent returned no usable firmware files.");
      return applied;
    } catch (error) {
      setSoftwareWorkspaceError(error?.message || "The software workspace could not be generated.");
      throw error;
    } finally {
      setSoftwareWorkspaceGenerating(false);
    }
  }, [applyGeneratedSoftwareWorkspace, currentArchitectureForAudit, nodes.length, softwareWorkspaceState]);


  useEffect(() => {
    if (viewMode !== "software_workspace") return;
    if (softwareWorkspaceGenerating || softwareWorkspaceHasContent(softwareWorkspaceState) || !architectureArtifactReady) return;
    const architecture = currentArchitectureForAudit();
    const revision = architecture?.revision || architecture?.source_system_revision || architecture?.architecture_revision || architecture?.generated_revision || 1;
    const key = `${activeWorkspaceId || "workspace"}:r${revision}`;
    if (softwareAutoGenerationAttemptRef.current === key) return;
    softwareAutoGenerationAttemptRef.current = key;
    const prompt = buildCanonicalSoftwareGenerationRequest(architecture);
    queueSoftwareWorkspaceGeneration({ replaceExisting: false, prompt }).catch(() => {});
  }, [activeWorkspaceId, architectureArtifactReady, currentArchitectureForAudit, queueSoftwareWorkspaceGeneration, softwareWorkspaceGenerating, softwareWorkspaceState, viewMode]);

  const handleWorkspaceSectionChange = useCallback((nextSection) => {
    if (nextSection === "software_workspace") {
      setViewMode("software_workspace");
      setSidebarOpen(false);
      return;
    }
    setViewMode(nextSection);
  }, []);

  const openUnifiedDestination = useCallback((destination) => {
    const target = String(destination || "overview");
    setSidebarOpen(false);

    const finalizedArchitectureAvailable = Boolean(
      architectureModel
        && typeof architectureModel === "object"
        && architectureModel.is_authoritative !== false
        && architectureModel.authority_status !== "draft_reconstructed"
        && Array.isArray(architectureModel.components)
        && architectureModel.components.length,
    );
    if (["bom", "build_plan", "connections", "virtual_prototype", "software_workspace"].includes(target) && !finalizedArchitectureAvailable) {
      setViewMode("chat");
      return;
    }

    if (["overview", "requirements", "system_design", "implementation", "verification", "changes", "project_library", "project_settings", "chat"].includes(target)) {
      setViewMode(target);
      return;
    }
    if (target === "project_history") {
      setViewMode("project_library");
      return;
    }
    if (target === "architecture") {
      setSelectedSystemMapNodeId(null);
      setSelectedSystemMapRelationshipId(null);
      setArchitectureViewMode(systemMapAvailable ? "system_map" : "electrical_detail");
      setViewMode("architecture");
      return;
    }
    if (target === "electrical_architecture") {
      setSelectedSystemMapNodeId(null);
      setSelectedSystemMapRelationshipId(null);
      setArchitectureViewMode("electrical_detail");
      setViewMode("architecture");
      return;
    }
    if (target === "system_map") {
      setSelectedSystemMapNodeId(null);
      setSelectedSystemMapRelationshipId(null);
      setArchitectureViewMode(systemMapAvailable ? "system_map" : "electrical_detail");
      setViewMode("architecture");
      return;
    }
    if (target === "interfaces") {
      const interfaceRelationship = systemMap?.relationships?.find((relationship) => relationship?.type === "interfaces_with") || null;
      const interfaceNode = systemMap?.nodes?.find((node) => /interface|connector|bus|protocol/i.test(`${node?.kind || ""} ${node?.label || ""}`)) || null;
      setArchitectureViewMode(systemMapAvailable ? "system_map" : "electrical_detail");
      setSelectedSystemMapRelationshipId(interfaceRelationship?.id || null);
      setSelectedSystemMapNodeId(interfaceRelationship ? null : interfaceNode?.id || null);
      setViewMode("architecture");
      return;
    }
    if (target === "software_architecture") {
      const softwareNode = systemMap?.nodes?.find((node) => node?.domain === "software") || null;
      setArchitectureViewMode(systemMapAvailable ? "system_map" : "electrical_detail");
      setSelectedSystemMapRelationshipId(null);
      setSelectedSystemMapNodeId(softwareNode?.id || null);
      setViewMode("architecture");
      return;
    }
    if (target === "virtual_prototype") {
      setViewMode("virtual_prototype");
      return;
    }
    if (target === "connections") {
      setViewMode("connections");
      return;
    }
    if (target === "software_workspace") {
      queueSoftwareWorkspaceGeneration({ replaceExisting: false });
      return;
    }
    if (target === "bom") {
      setViewMode("bom");
      return;
    }
    if (target === "build_plan") {
      setViewMode("build_plan");
      return;
    }
    if (target === "architecture_auditor" || target === "live_analysis") {
      setArchitectureSidebarTab(target === "architecture_auditor" ? "auditor" : "blockers");
      setSidebarOpen(true);
      setViewMode("architecture");
      return;
    }
    if (target === "schematic_evidence") {
      setSchematicSidebarTab("evidence");
      setSidebarOpen(true);
      setViewMode("connections");
      return;
    }
    if (target === "cad") {
      setPrototypeSidebarTab("parameters");
      setSidebarOpen(true);
      setViewMode("virtual_prototype");
      return;
    }
    setViewMode("overview");
  }, [architectureModel, queueSoftwareWorkspaceGeneration, systemMap, systemMapAvailable]);

  const synchronizeDerivedArtifact = useCallback((artifact) => {
    const artifactId = String(artifact?.id || "").toLowerCase();
    const architecture = currentArchitectureForAudit();
    const synchronizationContext = {
      latestChange: chatWorkflowState.lastSystemPatchResult,
      reason: artifact?.reason || "",
    };

    if (artifactId === "virtual_prototype") {
      queueVirtualPrototypeGeneration({ replaceExisting: true, synchronizationContext });
      return;
    }
    if (artifactId === "schematic") {
      queueAiSchematicGeneration({ replaceExisting: true, synchronizationContext });
      return;
    }
    if (artifactId === "software_workspace") {
      const prompt = buildArtifactSynchronizationRequest({
        artifactId,
        architecture,
        latestChange: synchronizationContext.latestChange,
        reason: synchronizationContext.reason,
      });
      void queueSoftwareWorkspaceGeneration({
        replaceExisting: true,
        prompt,
        skipConfirmation: true,
      }).catch(() => {});
      return;
    }
    openUnifiedDestination(artifact?.section || "implementation");
  }, [
    chatWorkflowState.lastSystemPatchResult,
    currentArchitectureForAudit,
    openUnifiedDestination,
    queueAiSchematicGeneration,
    queueSoftwareWorkspaceGeneration,
    queueVirtualPrototypeGeneration,
  ]);

  const resolvePropagationNode = useCallback(async (artifact, resolution) => {
    const nodeId = String(artifact?.propagationNodeId || artifact?.node_id || "").trim();
    const normalizedResolution = String(resolution || "").trim();
    if (!nodeId || !["accepted_unchanged", "unresolved"].includes(normalizedResolution) || resolvingPropagationNode) return;
    setResolvingPropagationNode(nodeId);
    try {
      const response = await apiFetch(apiUrl("api/system/propagation/resolve"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          architecture: currentArchitectureForAudit(),
          node_id: nodeId,
          resolution: normalizedResolution,
          reason: artifact?.reason || "",
          actor: "human",
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload?.ok || !payload?.architecture) {
        throw new Error(payload?.message || payload?.error || `The propagation resolution could not be recorded (${response.status}).`);
      }
      const nextArchitecture = payload.architecture;
      const nextRevision = Number(nextArchitecture.architecture_revision || nextArchitecture.system_revision || architectureRevision || 1) || 1;
      const nextSystemMap = normalizeSystemMap(nextArchitecture.system_map);
      const nextStatus = payload?.propagation_summary?.all_current
        ? "complete"
        : payload?.propagation_summary?.complete
          ? "resolved_with_unresolved"
          : "propagating";
      const updateMemory = (memory) => {
        const normalized = normalizeChangeWorkflowMemory(memory || {});
        const latest = normalized.lastSystemPatchResult;
        if (!latest) return normalized;
        return normalizeChangeWorkflowMemory({
          ...normalized,
          systemPatchError: "",
          lastSystemPatchResult: {
            ...latest,
            status: nextStatus,
            synchronization_status: payload.synchronization_status || "propagation_pending",
            propagation_summary: payload.propagation_summary || {},
            change_propagation_graph: payload.change_propagation_graph || nextArchitecture.change_propagation_graph || null,
            completed_at: payload?.propagation_summary?.complete ? (latest.completed_at || new Date().toISOString()) : "",
          },
        });
      };

      setArchitectureModel(nextArchitecture);
      setArchitectureSystemMap(nextSystemMap);
      setArchitectureRevision(nextRevision);
      setChatWorkflowState(updateMemory);
      setWorkspaces((current) => current.map((workspace) => {
        if (workspace.id !== activeWorkspaceId) return workspace;
        return {
          ...workspace,
          architecture: {
            ...(workspace.architecture || {}),
            model: nextArchitecture,
            systemMap: nextSystemMap,
            architectureRevision: nextRevision,
            savedAt: Date.now(),
          },
          changeWorkflow: updateMemory(workspace.changeWorkflow),
          updatedAt: Date.now(),
        };
      }));
    } catch (error) {
      const message = error?.message || "The propagation resolution could not be recorded.";
      setChatWorkflowState((current) => normalizeChangeWorkflowMemory({ ...current, systemPatchError: message }));
    } finally {
      setResolvingPropagationNode("");
    }
  }, [activeWorkspaceId, architectureRevision, currentArchitectureForAudit, resolvingPropagationNode]);

  const launchProjectChange = useCallback((requirementOrPrompt = null, mode = "change") => {
    const prompt = typeof requirementOrPrompt === "string"
      ? requirementOrPrompt
      : requirementOrPrompt?.text
        ? `Change this requirement: ${requirementOrPrompt.text}`
        : mode === "ask"
          ? "Ask Maverick about the current project."
          : "Describe the requirement or system change you want Maverick to analyze.";
    setViewMode("chat");
    setChatWorkflowAction({ id: `workflow-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`, action: "start_change", prompt, mode });
  }, []);

  const runChatWorkflowAction = useCallback((action) => {
    if (action === "edit") setViewMode("chat");
    setChatWorkflowAction({ id: `workflow-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`, action });
  }, []);

  const handleChatWorkflowStateChange = useCallback((nextState) => {
    const normalized = normalizeChangeWorkflowMemory(nextState || {});
    const preserveCompletedChange = (currentLast, nextLast) => {
      if (!currentLast || !nextLast) return nextLast;
      const currentRevision = Number(currentLast.design_revision_after || currentLast.revision || 0);
      const nextRevision = Number(nextLast.design_revision_after || nextLast.revision || 0);
      const terminalStatuses = new Set(["complete", "resolved_with_unresolved"]);
      if (currentRevision && currentRevision === nextRevision && terminalStatuses.has(currentLast.status) && !terminalStatuses.has(nextLast.status)) {
        return { ...nextLast, status: currentLast.status, completed_at: currentLast.completed_at || new Date().toISOString(), change_propagation_graph: currentLast.change_propagation_graph || nextLast.change_propagation_graph, propagation_summary: currentLast.propagation_summary || nextLast.propagation_summary };
      }
      return nextLast;
    };

    setChatWorkflowState((current) => ({
      ...normalized,
      lastSystemPatchResult: preserveCompletedChange(current?.lastSystemPatchResult, normalized.lastSystemPatchResult),
    }));
    if (activeWorkspaceId) {
      setWorkspaces((current) => current.map((workspace) => {
        if (workspace.id !== activeWorkspaceId) return workspace;
        const currentMemory = normalizeChangeWorkflowMemory(workspace.changeWorkflow || {});
        return {
          ...workspace,
          changeWorkflow: {
            ...normalized,
            lastSystemPatchResult: preserveCompletedChange(currentMemory.lastSystemPatchResult, normalized.lastSystemPatchResult),
          },
          updatedAt: Date.now(),
        };
      }));
    }
    const nextPreview = normalized.systemPatchPreview || null;
    if (nextPreview && nextPreview !== lastChatWorkflowPreviewRef.current) setViewMode("changes");
    lastChatWorkflowPreviewRef.current = nextPreview;
  }, [activeWorkspaceId]);

  const handleChatRequirementsExtracted = useCallback(({ workspaceId, requirements }) => {
    if (!Array.isArray(requirements) || !requirements.length) return;
    const targetWorkspaceId = workspaceId || activeWorkspaceId;
    if (!targetWorkspaceId) return;
    const sourceArchitecture = currentArchitectureForAudit();
    const merged = mergeExtractedRequirements(sourceArchitecture, requirements, { revision: architectureRevision });
    if (!merged.added.length) return;
    const nextArchitecture = merged.architecture;
    const nextSystemMap = normalizeSystemMap(nextArchitecture.system_map);
    setArchitectureModel(nextArchitecture);
    setArchitectureSystemMap(nextSystemMap);
    setWorkspaces((current) => current.map((workspace) => workspace.id === targetWorkspaceId
      ? {
          ...workspace,
          architecture: {
            ...(workspace.architecture || {}),
            model: stripFileReferences(nextArchitecture),
            systemMap: stripFileReferences(nextSystemMap),
            architectureRevision,
            savedAt: Date.now(),
          },
          hasProgress: true,
          updatedAt: Date.now(),
        }
      : workspace));
  }, [activeWorkspaceId, architectureRevision, currentArchitectureForAudit]);

  const syncSchematicFromArchitecture = useCallback(() => {
    const hasExisting = schematicStateHasGeneratedContent(connectionWorkspaceState);
    if (hasExisting) {
      const approved = window.confirm(
        "Regenerate the schematic with the Schematic Agent from the current architecture? This replaces the generated schematic. Cancel to preserve all current manual schematic edits.",
      );
      if (!approved) return;
    }
    queueAiSchematicGeneration({ replaceExisting: true });
  }, [connectionWorkspaceState, queueAiSchematicGeneration]);

  const showSystemDiagram = nodes.some((node) => node.overview);

  async function generateMpuConnection() {
    try {
      setConnectionLoading(true);
      setConnectionError("");

      const res = await apiFetch(apiUrl("api/connect/arduino_nano/mpu6050"));

      if (!res.ok) {
        throw new Error("Backend request failed");
      }

      const data = await res.json();

      if (data.error) {
        throw new Error(data.error);
      }

      setConnectionData(data);
      const workspaceId = activeWorkspaceId || ensureWorkspace({
        title: architectureTitle || "Untitled hardware project",
      });
      setWorkspaces((current) =>
        current.map((workspace) =>
          workspace.id === workspaceId
            ? {
                ...workspace,
                sections: { ...workspace.sections, connections: true },
                hasProgress: true,
                connections: {
                  ...(workspace.connections || {}),
                  connectionData: stripFileReferences(data),
                  hasProgress: true,
                },
                updatedAt: Date.now(),
              }
            : workspace,
        ),
      );
      setViewMode("connections");
    } catch (err) {
      setConnectionError(err.message || "Could not connect to backend");
    } finally {
      setConnectionLoading(false);
    }
  }

  const handleArchitectureAssistantMessagesChange = useCallback(
    (nextMessages) => {
      setArchitectureAssistantMessages(nextMessages);
      if (Array.isArray(nextMessages) && nextMessages.length > 1 && !activeWorkspaceId) {
        ensureWorkspace({ title: architectureTitle || "Untitled architecture" });
      }
    },
    [activeWorkspaceId, architectureTitle, ensureWorkspace],
  );

  const handleSchematicAssistantMessagesChange = useCallback(
    (nextMessages) => {
      setSchematicAssistantMessages(nextMessages);
      if (Array.isArray(nextMessages) && nextMessages.length > 1 && !activeWorkspaceId) {
        ensureWorkspace({ title: schematicTitle || architectureTitle || "Untitled schematic" });
      }
    },
    [activeWorkspaceId, architectureTitle, ensureWorkspace, schematicTitle],
  );

  const commitSchematicPatchResult = useCallback((payload) => {
    if (!payload?.ok || !payload?.schematic_state) return payload;
    const historyRecord = payload.history_record && typeof payload.history_record === "object"
      ? payload.history_record
      : null;
    const nextHistory = compactSchematicPatchHistory([
      ...schematicPatchHistory,
      ...(historyRecord ? [historyRecord] : []),
    ]);
    const nextAuditor = {
      ...normalizeSchematicAuditorState(schematicAuditorState),
      status: "stale",
    };
    const committedState = {
      ...(payload.schematic_state || {}),
      schematicPatchHistory: nextHistory,
      schematicAuditor: nextAuditor,
    };

    setSchematicPatchHistory(nextHistory);
    setConnectionWorkspaceState((current) => mergeSchematicStateManualPositions(current, committedState));
    setConnectionData(committedState.connectionData || connectionData || null);
    setSchematicConversionValidationSummary(payload.validation_after || committedState.postConversionValidation || null);
    setSchematicAuditorState(nextAuditor);
    setSchematicSourceRevision(Number(committedState.architectureSourceRevision || schematicSourceRevision || 0));
    setSchematicSyncStatus(committedState.schematicSyncStatus || schematicSyncStatus || "synced");

    const highlight = schematicPatchHighlightRequest({
      affected_part_ids: payload.history_record?.affected_part_ids || payload.diff?.parts_added || [],
      affected_net_ids: payload.history_record?.affected_net_ids || payload.diff?.nets_rerouted || [],
    });
    if (highlight) setSchematicFocusRequest(highlight);
    return payload;
  }, [
    connectionData,
    schematicAuditorState,
    schematicPatchHistory,
    schematicSourceRevision,
    schematicSyncStatus,
  ]);

  const applySchematicPatch = useCallback(async ({ patchProgram, previewFingerprint, userRequest, allowUnsafe = false }) => {
    if (!connectionWorkspaceState || !patchProgram) {
      return { ok: false, error: "There is no active schematic patch to apply." };
    }
    try {
      const response = await apiFetch(apiUrl("api/schematic/agent/apply"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workspace_id: activeWorkspaceId || "unlinked-schematic",
          schematic_state: serializeSchematicState(stripFileReferences(connectionWorkspaceState)),
          schematic_revision: Number(connectionWorkspaceState.schematicRevision || 1),
          architecture_source_revision: Number(
            connectionWorkspaceState.architectureSourceRevision || schematicSourceRevision || 0,
          ),
          source_graph: connectionWorkspaceState.sourceGraph || {},
          patch_program: patchProgram,
          preview_fingerprint: previewFingerprint,
          user_approved: true,
          allow_unsafe: Boolean(allowUnsafe),
          user_request: userRequest || "",
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload?.ok) {
        return {
          ...payload,
          ok: false,
          error: payload?.error || payload?.errors?.join("; ") || `Patch apply failed: ${response.status}`,
        };
      }
      return commitSchematicPatchResult(payload);
    } catch (error) {
      return { ok: false, error: error?.message || "The schematic patch could not be applied." };
    }
  }, [
    activeWorkspaceId,
    commitSchematicPatchResult,
    connectionWorkspaceState,
    schematicSourceRevision,
  ]);

  const undoSchematicPatch = useCallback(async ({ previewOnly = true, preview = null, historyRecord = null } = {}) => {
    if (!connectionWorkspaceState) {
      return { ok: false, error: "There is no active schematic to undo." };
    }
    const selectedHistory = historyRecord || schematicPatchHistory[schematicPatchHistory.length - 1] || null;
    try {
      const response = await apiFetch(apiUrl("api/schematic/agent/undo"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workspace_id: activeWorkspaceId || "unlinked-schematic",
          schematic_state: serializeSchematicState(stripFileReferences(connectionWorkspaceState)),
          schematic_revision: Number(connectionWorkspaceState.schematicRevision || 1),
          architecture_source_revision: Number(
            connectionWorkspaceState.architectureSourceRevision || schematicSourceRevision || 0,
          ),
          source_graph: connectionWorkspaceState.sourceGraph || {},
          patch_history: compactSchematicPatchHistory(schematicPatchHistory),
          history_record: selectedHistory,
          user_approved: !previewOnly,
          preview_fingerprint: preview?.preview_fingerprint || "",
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload?.ok) {
        return {
          ...payload,
          ok: false,
          error: payload?.error || payload?.errors?.join("; ") || `Undo failed: ${response.status}`,
        };
      }
      if (previewOnly) {
        return {
          ...payload,
          ok: true,
          isUndo: true,
          historyRecord: selectedHistory,
          message: `Review the inverse of ${selectedHistory?.intent_summary || selectedHistory?.patch_id || "the latest patch"}.`,
        };
      }
      return commitSchematicPatchResult(payload);
    } catch (error) {
      return { ok: false, error: error?.message || "The schematic patch could not be undone." };
    }
  }, [
    activeWorkspaceId,
    commitSchematicPatchResult,
    connectionWorkspaceState,
    schematicPatchHistory,
    schematicSourceRevision,
  ]);

  const highlightSchematicPatch = useCallback((preview) => {
    const request = schematicPatchHighlightRequest(preview);
    if (request) setSchematicFocusRequest(request);
  }, []);

  const handleConnectionWorkspaceChange = useCallback(
    (nextState) => {
      const cleanState = stripFileReferences(nextState || {});
      setConnectionWorkspaceState((current) => {
        if (!schematicEditorEmissionMatchesGeneration(current, cleanState)) return current;
        const changed = Boolean(current) && schematicDesignFingerprint(current) !== schematicDesignFingerprint({ ...(current || {}), ...cleanState });
        const nextRevision = changed
          ? Number(current?.schematicRevision || 1) + 1
          : Number(cleanState.schematicRevision || current?.schematicRevision || 1);
        if (changed) {
          setSchematicAuditorState((auditor) => ({ ...normalizeSchematicAuditorState(auditor), status: "stale" }));
        }
        return {
          ...(current || {}),
          ...cleanState,
          schematicAuditor: cleanState.schematicAuditor || current?.schematicAuditor,
          schematicPatchHistory: cleanState.schematicPatchHistory || current?.schematicPatchHistory || schematicPatchHistory,
          schematicRevision: nextRevision,
          lastUserEditAt: changed ? Date.now() : current?.lastUserEditAt,
          lastUserEditSummary: changed ? "The user manually edited schematic parts, traces, nets, or trace appearance." : current?.lastUserEditSummary,
        };
      });
      if (!hasMeaningfulConnectionProgress(cleanState)) return;
      if (!activeWorkspaceId) {
        ensureWorkspace({ title: schematicTitle || architectureTitle || "Untitled schematic" });
      }
    },
    [activeWorkspaceId, architectureTitle, ensureWorkspace, schematicPatchHistory, schematicTitle],
  );

  const resolvePcbReadinessIssue = useCallback((issue) => {
    setSidebarOpen(false);
    setAssistantOpen(true);
    setSchematicAssistantMode("agent");
    setQueuedSchematicPrompt({
      id: `pcb-readiness-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      mode: "agent",
      action: "resolve_pcb_readiness",
      prompt: pcbReadinessIssuePrompt(issue, pcbReadinessReport),
    });
  }, [pcbReadinessReport]);

  const approvePcbBoardOutline = useCallback(() => {
    const current = canonicalSchematicStateRef.current;
    if (!current || !isCanonicalSchematicState(current)) return;
    const existingReadiness = current.pcbReadiness && typeof current.pcbReadiness === "object"
      ? current.pcbReadiness
      : {};
    const existingOutline = existingReadiness.boardOutline && typeof existingReadiness.boardOutline === "object"
      ? existingReadiness.boardOutline
      : {};
    const updatedCanonical = {
      ...current,
      pcbReadiness: {
        ...existingReadiness,
        boardOutline: {
          ...existingOutline,
          ...(pcbReadinessReport?.design?.outline?.outline || {}),
          approved: true,
          status: "approved",
          approvedAt: new Date().toISOString(),
          approvedBy: "user",
        },
      },
    };
    canonicalSchematicStateRef.current = updatedCanonical;
    setCanonicalSchematicState(updatedCanonical);
    if (isCanonicalSchematicState(connectionWorkspaceStateRef.current)) {
      connectionWorkspaceStateRef.current = updatedCanonical;
      setConnectionWorkspaceState(updatedCanonical);
    }
    if (activeWorkspaceId) {
      setWorkspaces((workspaces) => {
        const next = workspaces.map((workspace) => workspace.id === activeWorkspaceId
          ? {
              ...workspace,
              connections: {
                ...(workspace.connections || {}),
                canonicalState: stripFileReferences(updatedCanonical),
                state: isCanonicalSchematicState(workspace.connections?.state)
                  ? stripFileReferences(updatedCanonical)
                  : workspace.connections?.state,
              },
              updatedAt: Date.now(),
            }
          : workspace);
        saveWorkspaces(next);
        return next;
      });
    }
  }, [activeWorkspaceId, pcbReadinessReport]);

  const updateSchematicReviewAttachments = useCallback((attachments) => {
    const safe = Array.isArray(attachments) ? attachments : [];
    const next = { ...schematicEvidenceRef.current, attachments: safe };
    schematicEvidenceRef.current = next;
    setSchematicEvidence(next);
  }, []);

  const mergeResolvedEvidenceMaterials = useCallback((resolvedMaterials) => {
    if (!Array.isArray(resolvedMaterials) || !resolvedMaterials.length) return;
    setSchematicMaterials((current) => mergeEvidenceMaterials(current, resolvedMaterials));
    setSchematicBomSections((current) => mergeEvidenceBomSections(current, resolvedMaterials));
    setMaterials((current) => mergeEvidenceMaterials(current, resolvedMaterials));
    setBomSections((current) => mergeEvidenceBomSections(current, resolvedMaterials));
  }, []);

  const acceptEvidenceResolution = useCallback((result, jobId, fingerprint) => {
    const resolvedMaterials = Array.isArray(result?.materials) ? result.materials : [];
    mergeResolvedEvidenceMaterials(resolvedMaterials);
    const next = {
      ...EMPTY_SCHEMATIC_EVIDENCE,
      ...schematicEvidenceRef.current,
      status: "complete",
      jobId: jobId || "",
      fingerprint,
      counts: result?.counts || null,
      error: "",
      resolvedAt: result?.resolved_at || new Date().toISOString(),
      busyStartedAt: null,
      progressEvents: mergeReviewProgressEvent(schematicEvidenceRef.current.progressEvents, {
        id: "schematic_evidence_background",
        message: "Evidence resolution complete",
        elapsed: Math.max(0, Math.floor((Date.now() - Number(schematicEvidenceRef.current.busyStartedAt || Date.now())) / 1000)),
        status: "done",
        type: "stage",
      }),
    };
    schematicEvidenceRef.current = next;
    setSchematicEvidence(next);
  }, [mergeResolvedEvidenceMaterials]);

  const runVerifiedSchematicReview = useCallback(async () => {
    if (!connectionWorkspaceState || !schematicMaterials.length) return;
    setAssistantOpen(true);
    setSidebarOpen(false);
    schematicEvidenceAbortRef.current?.abort();
    const controller = new AbortController();
    schematicEvidenceAbortRef.current = controller;
    const startedAt = Date.now();
    setSchematicReviewStartedAt(startedAt);
    const userMessage = {
      id: reviewMessageId("review_user"),
      role: "user",
      content: "Verify this schematic against the available datasheets and validator findings. Attempt safe fixes and show me the proposed changes before applying anything.",
      attachments: schematicEvidenceRef.current.attachments || [],
    };
    const existingMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
      ? schematicEvidenceRef.current.chatMessages
      : [];
    const reviewingState = {
      ...schematicEvidenceRef.current,
      status: "reviewing",
      error: "",
      reviewMessage: "",
      pendingProposal: null,
      fingerprint: schematicEvidenceFingerprint,
      busyStartedAt: startedAt,
      progressEvents: [{
        id: "schematic_review_client_validate",
        message: "Validating the current schematic before evidence review",
        elapsed: 0,
        status: "active",
        type: "stage",
      }],
      chatMessages: [...existingMessages, userMessage],
    };
    schematicEvidenceRef.current = reviewingState;
    setSchematicEvidence(reviewingState);

    try {
      const baselineState = serializeSchematicState(stripFileReferences(connectionWorkspaceState));
      const baselineValidation = await requestSchematicValidation(
        apiUrl("api/schematic/validate"),
        baselineState,
        controller.signal,
        `evidence_baseline_${activeWorkspaceId || "draft"}_${Date.now()}`,
      );

      const baselineReadyEvent = {
        id: "schematic_review_client_validate",
        message: "Current schematic validation complete",
        elapsed: Math.max(0, Math.floor((Date.now() - startedAt) / 1000)),
        status: "done",
        type: "stage",
      };
      const baselineReadyState = {
        ...schematicEvidenceRef.current,
        progressEvents: mergeReviewProgressEvent(schematicEvidenceRef.current.progressEvents, baselineReadyEvent),
      };
      schematicEvidenceRef.current = baselineReadyState;
      setSchematicEvidence(baselineReadyState);

      const response = await apiFetch(apiUrl("api/schematic/evidence/review/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          mode: "blocking",
          resolve: true,
          force: true,
          job_id: schematicEvidenceRef.current.jobId || "",
          materials: stripFileReferences(schematicMaterials),
          schematic_state: baselineState,
          source_graph: baselineState.sourceGraph || null,
          validation_summary: baselineValidation,
          instruction: userMessage.content,
          attachments: schematicEvidenceRef.current.attachments || [],
        }),
      });
      const review = await readNdjsonResponse(response, (event) => {
        const nextProgressState = {
          ...schematicEvidenceRef.current,
          progressEvents: mergeReviewProgressEvent(schematicEvidenceRef.current.progressEvents, event),
        };
        schematicEvidenceRef.current = nextProgressState;
        setSchematicEvidence(nextProgressState);
      });
      if (Array.isArray(review?.materials)) mergeResolvedEvidenceMaterials(review.materials);

      const patch = review?.patch || {};
      const reviewIssues = Array.isArray(patch.verification_issues) ? patch.verification_issues : [];
      const elapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      let assistantContent = String(review?.message || "I completed the evidence-backed schematic review.");
      let pendingProposal = null;
      let nextStatus = "reviewed";

      if (patch.rejected) {
        assistantContent += " I rejected the model patch because it attempted an unsafe or geometry-changing edit. The current schematic is unchanged.";
        nextStatus = "rejected";
      } else {
        const changeCount = semanticPatchChangeCount(patch);
        const repairClassification = classifyRepairScope(patch, baselineState);
        if (repairClassification.scope === "schematic_patch") {
          const preview = applySemanticEvidencePatch(baselineState, patch, review?.reviewed_at || Date.now());
          if (!preview.rejected) {
            const candidateValidation = await requestSchematicValidation(
              apiUrl("api/schematic/validate"),
              serializeSchematicState(preview.state),
              controller.signal,
              `evidence_preview_${activeWorkspaceId || "draft"}_${Date.now()}`,
            );
            const blockerDelta = structuralBlockerCount(candidateValidation) - structuralBlockerCount(baselineValidation);
            pendingProposal = {
              id: reviewMessageId("proposal"),
              patch,
              repairScope: "schematic_patch",
              changeCount,
              changes: semanticPatchChangeList(patch),
              safeToApply: blockerDelta <= 0,
              blockerDelta,
              validationBefore: baselineValidation,
              validationAfter: candidateValidation,
              summary: blockerDelta <= 0
                ? `Maverick prepared ${changeCount} typed edit${changeCount === 1 ? "" : "s"}. The preview did not increase structural blockers.`
                : `Maverick prepared ${changeCount} typed edit${changeCount === 1 ? "" : "s"}, but the preview adds ${blockerDelta} structural blocker${blockerDelta === 1 ? "" : "s"}. You can request a revision or explicitly apply it anyway.`,
              reviewedAt: review?.reviewed_at || new Date().toISOString(),
            };
            assistantContent += blockerDelta <= 0
              ? " I found changes I can make safely. Review the proposal below and approve it when you are ready."
              : ` The proposal introduces ${blockerDelta} additional structural blocker${blockerDelta === 1 ? "" : "s"}. I kept it available so you can revise it or explicitly apply it anyway.`;
            nextStatus = "proposal";
          }
        } else {
          const redesignChanges = semanticPatchChangeList(patch);
          if (repairClassification.scope === "architecture_patch" && redesignChanges.length) {
            pendingProposal = {
              id: reviewMessageId("architecture_redesign"),
              patch,
              repairScope: "architecture_patch",
              changeCount: 0,
              changes: redesignChanges,
              requiresArchitectureChange: true,
              safeToApply: false,
              summary: "The current schematic does not contain enough grounded pins or nets for a safe local edit. Maverick prepared the smallest architecture redesign to review before regenerating the affected circuit.",
              reviewedAt: review?.reviewed_at || new Date().toISOString(),
            };
            assistantContent += " I could not safely patch this only inside the schematic, so I prepared a concrete architecture redesign path instead of stopping at an impossible response.";
            nextStatus = "proposal";
          } else {
            assistantContent += " I did not find a safe typed edit to apply automatically. I recorded the exact missing evidence and the next architecture decision required to continue.";
          }
        }
      }

      const acceptedValidation = appendEvidenceIssues(baselineValidation, reviewIssues);
      setSchematicConversionValidationSummary(acceptedValidation);
      const assistantMessage = {
        id: reviewMessageId("review_assistant"),
        role: "assistant",
        content: assistantContent,
        elapsedSeconds,
      };
      const currentMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
        ? schematicEvidenceRef.current.chatMessages
        : [];
      const nextState = {
        ...schematicEvidenceRef.current,
        status: nextStatus,
        error: "",
        counts: review?.resolution?.counts || schematicEvidenceRef.current.counts || null,
        resolvedAt: review?.resolution?.resolved_at || schematicEvidenceRef.current.resolvedAt || new Date().toISOString(),
        reviewIssues,
        reviewMessage: pendingProposal
          ? "A validated change proposal is waiting for approval."
          : `Recorded ${reviewIssues.length} review finding${reviewIssues.length === 1 ? "" : "s"}.`,
        pendingProposal,
        busyStartedAt: null,
        chatMessages: [...currentMessages, assistantMessage],
      };
      schematicEvidenceRef.current = nextState;
      setSchematicEvidence(nextState);
    } catch (error) {
      if (error?.name === "AbortError" || controller.signal.aborted) return;
      const elapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      const currentMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
        ? schematicEvidenceRef.current.chatMessages
        : [];
      const failedState = {
        ...schematicEvidenceRef.current,
        status: "failed",
        error: error?.message || "The evidence-backed review could not be completed.",
        reviewMessage: "The current deterministic schematic was preserved.",
        pendingProposal: null,
        busyStartedAt: null,
        chatMessages: [
          ...currentMessages,
          {
            id: reviewMessageId("review_assistant"),
            role: "assistant",
            content: `I could not complete the review: ${error?.message || "Unknown error"}. The schematic was not changed.`,
            elapsedSeconds,
          },
        ],
      };
      schematicEvidenceRef.current = failedState;
      setSchematicEvidence(failedState);
    } finally {
      setSchematicReviewStartedAt(null);
    }
  }, [
    activeWorkspaceId,
    connectionWorkspaceState,
    mergeResolvedEvidenceMaterials,
    schematicEvidenceFingerprint,
    schematicMaterials,
  ]);

  const sendSchematicReviewMessage = useCallback(async (message, selectedIssue = null) => {
    const trimmed = String(message || "").trim();
    if (!trimmed || !connectionWorkspaceState) return;
    schematicEvidenceAbortRef.current?.abort();
    const controller = new AbortController();
    schematicEvidenceAbortRef.current = controller;
    const startedAt = Date.now();
    setSchematicReviewStartedAt(startedAt);
    const userMessage = { id: reviewMessageId("review_user"), role: "user", content: trimmed, attachments: schematicEvidenceRef.current.attachments || [] };
    const existingMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
      ? schematicEvidenceRef.current.chatMessages
      : [];
    const chattingState = {
      ...schematicEvidenceRef.current,
      status: "chatting",
      error: "",
      pendingProposal: null,
      busyStartedAt: startedAt,
      progressEvents: [{
        id: "schematic_review_chat",
        message: "Reviewing the current schematic, evidence, and conversation",
        elapsed: 0,
        status: "active",
        type: "stage",
      }],
      chatMessages: [...existingMessages, userMessage],
    };
    schematicEvidenceRef.current = chattingState;
    setSchematicEvidence(chattingState);

    try {
      const baselineState = serializeSchematicState(stripFileReferences(connectionWorkspaceState));
      const baselineValidation = await requestSchematicValidation(
        apiUrl("api/schematic/validate"),
        baselineState,
        controller.signal,
        `evidence_chat_baseline_${activeWorkspaceId || "draft"}_${Date.now()}`,
      );
      const response = await apiFetch(apiUrl("api/schematic/evidence/chat"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          message: trimmed,
          selected_issue: selectedIssue,
          messages: [...existingMessages, userMessage].map(({ role, content }) => ({ role, content })),
          materials: stripFileReferences(schematicMaterials),
          schematic_state: baselineState,
          validation_summary: baselineValidation,
          attachments: schematicEvidenceRef.current.attachments || [],
          schematic_revision: Number(connectionWorkspaceState?.schematicRevision || 1),
          last_user_edit: connectionWorkspaceState?.lastUserEditSummary || "",
        }),
      });
      const review = await response.json().catch(() => null);
      if (!response.ok) throw new Error(review?.error || review?.message || `Review chat failed (HTTP ${response.status}).`);
      const patch = review?.patch || {};
      const reviewIssues = Array.isArray(patch.verification_issues) ? patch.verification_issues : [];
      const elapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      let content = String(review?.message || "I reviewed that against the current schematic.");
      let pendingProposal = null;
      let nextStatus = "reviewed";
      const changeCount = patch.rejected ? 0 : semanticPatchChangeCount(patch);
      const repairClassification = classifyRepairScope(patch, baselineState);
      if (repairClassification.scope === "schematic_patch") {
        const preview = applySemanticEvidencePatch(baselineState, patch, review?.reviewed_at || Date.now());
        if (!preview.rejected) {
          const candidateValidation = await requestSchematicValidation(
            apiUrl("api/schematic/validate"),
            serializeSchematicState(preview.state),
            controller.signal,
            `evidence_chat_preview_${activeWorkspaceId || "draft"}_${Date.now()}`,
          );
          const blockerDelta = structuralBlockerCount(candidateValidation) - structuralBlockerCount(baselineValidation);
          pendingProposal = {
            id: reviewMessageId("proposal"),
            patch,
            repairScope: "schematic_patch",
            changeCount,
            changes: semanticPatchChangeList(patch),
            safeToApply: blockerDelta <= 0,
            blockerDelta,
            validationBefore: baselineValidation,
            validationAfter: candidateValidation,
            summary: blockerDelta <= 0
              ? `This proposal contains ${changeCount} typed edit${changeCount === 1 ? "" : "s"} and did not increase structural blockers in preview.`
              : `This proposal contains ${changeCount} typed edit${changeCount === 1 ? "" : "s"} and adds ${blockerDelta} structural blocker${blockerDelta === 1 ? "" : "s"}. You may request a revision or explicitly apply it anyway.`,
            reviewedAt: review?.reviewed_at || new Date().toISOString(),
          };
          content += blockerDelta <= 0
            ? " I prepared a change proposal for your approval."
            : ` I prepared the proposal and kept it available, but it adds ${blockerDelta} blocker${blockerDelta === 1 ? "" : "s"}; applying it requires explicit override.`;
          nextStatus = "proposal";
        }
      } else {
        const redesignChanges = semanticPatchChangeList(patch);
        if (repairClassification.scope === "architecture_patch" && redesignChanges.length) {
          pendingProposal = {
            id: reviewMessageId("architecture_redesign"),
            patch,
            repairScope: "architecture_patch",
            changeCount: 0,
            changes: redesignChanges,
            requiresArchitectureChange: true,
            safeToApply: false,
            summary: "This blocker cannot be fixed by inventing a local wire. Maverick prepared a bounded architecture redesign for review and regeneration of only the affected circuit.",
            reviewedAt: review?.reviewed_at || new Date().toISOString(),
          };
          content += " I prepared the smallest architecture redesign path instead of ending with an un-actionable refusal.";
          nextStatus = "proposal";
        } else {
          content += " I could not produce a safe typed edit. The response identifies the exact missing evidence or interface decision required before a bounded repair can be proposed.";
        }
      }
      const acceptedValidation = appendEvidenceIssues(baselineValidation, reviewIssues);
      setSchematicConversionValidationSummary(acceptedValidation);
      const currentMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
        ? schematicEvidenceRef.current.chatMessages
        : [];
      const nextState = {
        ...schematicEvidenceRef.current,
        status: nextStatus,
        error: "",
        reviewIssues: reviewIssues.length ? reviewIssues : schematicEvidenceRef.current.reviewIssues || [],
        reviewMessage: pendingProposal ? "A change proposal is waiting for approval." : "The review conversation is up to date.",
        pendingProposal,
        busyStartedAt: null,
        chatMessages: [
          ...currentMessages,
          { id: reviewMessageId("review_assistant"), role: "assistant", content, elapsedSeconds },
        ],
      };
      schematicEvidenceRef.current = nextState;
      setSchematicEvidence(nextState);
    } catch (error) {
      if (error?.name === "AbortError" || controller.signal.aborted) return;
      const elapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      const currentMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
        ? schematicEvidenceRef.current.chatMessages
        : [];
      const failedState = {
        ...schematicEvidenceRef.current,
        status: "failed",
        error: error?.message || "The schematic review chat failed.",
        busyStartedAt: null,
        chatMessages: [
          ...currentMessages,
          {
            id: reviewMessageId("review_assistant"),
            role: "assistant",
            content: `I could not complete that request: ${error?.message || "Unknown error"}.`,
            elapsedSeconds,
          },
        ],
      };
      schematicEvidenceRef.current = failedState;
      setSchematicEvidence(failedState);
    } finally {
      setSchematicReviewStartedAt(null);
    }
  }, [activeWorkspaceId, connectionWorkspaceState, schematicMaterials]);

  const applyPendingSchematicProposal = useCallback(async ({ allowUnsafe = false } = {}) => {
    const proposal = schematicEvidenceRef.current.pendingProposal;
    if (!proposal?.patch || !connectionWorkspaceState) return;
    schematicEvidenceAbortRef.current?.abort();
    const controller = new AbortController();
    schematicEvidenceAbortRef.current = controller;
    const startedAt = Date.now();
    setSchematicReviewStartedAt(startedAt);
    const workingState = {
      ...schematicEvidenceRef.current,
      status: "chatting",
      error: "",
      busyStartedAt: startedAt,
      progressEvents: [{
        id: "schematic_review_apply",
        message: "Revalidating the approved proposal against the current schematic",
        elapsed: 0,
        status: "active",
        type: "stage",
      }],
    };
    schematicEvidenceRef.current = workingState;
    setSchematicEvidence(workingState);
    try {
      const baselineState = serializeSchematicState(stripFileReferences(connectionWorkspaceState));
      const baselineValidation = await requestSchematicValidation(
        apiUrl("api/schematic/validate"),
        baselineState,
        controller.signal,
        `evidence_apply_baseline_${activeWorkspaceId || "draft"}_${Date.now()}`,
      );
      const applied = applySemanticEvidencePatch(baselineState, proposal.patch, proposal.reviewedAt || Date.now());
      if (applied.rejected) throw new Error("The proposal no longer satisfies the typed patch contract.");
      const candidateValidation = await requestSchematicValidation(
        apiUrl("api/schematic/validate"),
        serializeSchematicState(applied.state),
        controller.signal,
        `evidence_apply_candidate_${activeWorkspaceId || "draft"}_${Date.now()}`,
      );
      const blockerDelta = structuralBlockerCount(candidateValidation) - structuralBlockerCount(baselineValidation);
      if (blockerDelta > 0 && !allowUnsafe) {
        throw new Error(`The proposal introduces ${blockerDelta} new structural blocker${blockerDelta === 1 ? "" : "s"}. Check the override acknowledgement to apply it anyway.`);
      }
      const acceptedValidation = appendEvidenceIssues(candidateValidation, proposal.patch.verification_issues);
      const currentRevision = Number(connectionWorkspaceState?.schematicRevision || 1);
      const committedState = {
        ...applied.state,
        schematicRevision: currentRevision + 1,
        userValidationOverrides: blockerDelta > 0 && allowUnsafe
          ? [
              ...(Array.isArray(connectionWorkspaceState?.userValidationOverrides) ? connectionWorkspaceState.userValidationOverrides : []),
              {
                id: reviewMessageId("evidence_override"),
                approvedAt: new Date().toISOString(),
                source: "schematic_evidence_review",
                structuralBlockerDelta: blockerDelta,
              },
            ].slice(-20)
          : connectionWorkspaceState?.userValidationOverrides,
      };
      setConnectionWorkspaceState((current) => mergeSchematicStateManualPositions(current, committedState));
      setConnectionData(committedState?.connectionData || null);
      setSchematicConversionValidationSummary(acceptedValidation);
      const elapsedSeconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      const currentMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
        ? schematicEvidenceRef.current.chatMessages
        : [];
      const editCount = (applied.appliedPinCount || 0) + (applied.addedSupportCount || 0) + (applied.appliedActionCount || 0);
      const nextState = {
        ...schematicEvidenceRef.current,
        status: "applied",
        error: "",
        pendingProposal: null,
        lastAppliedSnapshot: baselineState,
        lastAppliedRevision: currentRevision,
        busyStartedAt: null,
        reviewMessage: blockerDelta > 0 && allowUnsafe
          ? `Applied ${editCount} approved edit${editCount === 1 ? "" : "s"} with a user validation override. The new blockers remain visible.`
          : `Applied ${editCount} approved edit${editCount === 1 ? "" : "s"} and revalidated the schematic.`,
        chatMessages: [
          ...currentMessages,
          {
            id: reviewMessageId("review_assistant"),
            role: "assistant",
            content: blockerDelta > 0 && allowUnsafe
              ? `I applied the changes with your explicit override and reran deterministic validation. The schematic now has ${blockerDelta} additional structural blocker${blockerDelta === 1 ? "" : "s"}, which remain visible for follow-up.`
              : `I applied the approved changes and reran deterministic validation. ${editCount} edit${editCount === 1 ? "" : "s"} were accepted.`,
            elapsedSeconds,
          },
        ],
      };
      schematicEvidenceRef.current = nextState;
      setSchematicEvidence(nextState);
    } catch (error) {
      if (error?.name === "AbortError" || controller.signal.aborted) return;
      const currentMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
        ? schematicEvidenceRef.current.chatMessages
        : [];
      const nextState = {
        ...schematicEvidenceRef.current,
        status: "proposal",
        error: "",
        pendingProposal: proposal,
        busyStartedAt: null,
        reviewMessage: `The proposal was not applied: ${error?.message || "validation failed"}`,
        chatMessages: [
          ...currentMessages,
          {
            id: reviewMessageId("review_assistant"),
            role: "assistant",
            content: `I did not apply the proposal because ${error?.message || "it failed validation"}. The current schematic is unchanged.`,
            elapsedSeconds: Math.max(0, Math.round((Date.now() - startedAt) / 1000)),
          },
        ],
      };
      schematicEvidenceRef.current = nextState;
      setSchematicEvidence(nextState);
    } finally {
      setSchematicReviewStartedAt(null);
    }
  }, [activeWorkspaceId, connectionWorkspaceState]);

  const undoPendingSchematicProposal = useCallback(() => {
    const snapshot = schematicEvidenceRef.current.lastAppliedSnapshot;
    if (!snapshot || typeof snapshot !== "object") return;
    const restored = { ...snapshot, schematicRevision: Number(schematicEvidenceRef.current.lastAppliedRevision || snapshot.schematicRevision || 1) };
    setConnectionWorkspaceState(restored);
    setConnectionData(restored.connectionData || null);
    const next = { ...schematicEvidenceRef.current, status: "reviewed", lastAppliedSnapshot: null, reviewMessage: "The approved schematic repair was undone." };
    schematicEvidenceRef.current = next;
    setSchematicEvidence(next);
  }, []);

  const dismissPendingSchematicProposal = useCallback(() => {
    const currentMessages = Array.isArray(schematicEvidenceRef.current.chatMessages)
      ? schematicEvidenceRef.current.chatMessages
      : [];
    const nextState = {
      ...schematicEvidenceRef.current,
      status: "reviewed",
      pendingProposal: null,
      reviewMessage: "The proposed changes were not applied.",
      chatMessages: [
        ...currentMessages,
        {
          id: reviewMessageId("review_assistant"),
          role: "assistant",
          content: "I left the schematic unchanged. You can ask me to revise the proposal or resolve a specific issue another way.",
          elapsedSeconds: 0,
        },
      ],
    };
    schematicEvidenceRef.current = nextState;
    setSchematicEvidence(nextState);
  }, []);


  useEffect(() => {
    schematicEvidenceRef.current = schematicEvidence;
  }, [schematicEvidence]);

  useEffect(() => {
    if (!auditorChatStartedAt) {
      setAuditorChatElapsed(0);
      return undefined;
    }
    const update = () => setAuditorChatElapsed(Math.max(0, Math.floor((Date.now() - auditorChatStartedAt) / 1000)));
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [auditorChatStartedAt]);

  const schematicReviewClockStartedAt = schematicReviewStartedAt
    || (["queued", "running", "reviewing", "chatting"].includes(schematicEvidence?.status)
      ? Number(schematicEvidence?.busyStartedAt || 0) || null
      : null);

  useEffect(() => {
    if (!schematicReviewClockStartedAt) {
      setSchematicReviewElapsed(0);
      return undefined;
    }
    const update = () => setSchematicReviewElapsed(
      Math.max(0, Math.floor((Date.now() - Number(schematicReviewClockStartedAt)) / 1000)),
    );
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [schematicReviewClockStartedAt]);

  useEffect(() => {
    if (!schematicAuditorStartedAt) {
      setSchematicAuditorElapsed(0);
      return undefined;
    }
    const update = () => setSchematicAuditorElapsed(
      Math.max(0, Math.floor((Date.now() - Number(schematicAuditorStartedAt)) / 1000)),
    );
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [schematicAuditorStartedAt]);

  useEffect(() => {
    if (!hasGeneratedSchematic || !schematicMaterials.length || !schematicEvidenceFingerprint) {
      return undefined;
    }
    const current = schematicEvidenceRef.current || EMPTY_SCHEMATIC_EVIDENCE;
    if (
      current.fingerprint === schematicEvidenceFingerprint &&
      ["queued", "running", "complete", "reviewing", "reviewed", "applied"].includes(current.status)
    ) {
      return undefined;
    }

    schematicEvidenceAbortRef.current?.abort();
    if (schematicEvidencePollRef.current) window.clearTimeout(schematicEvidencePollRef.current);
    const controller = new AbortController();
    schematicEvidenceAbortRef.current = controller;
    let cancelled = false;

    const updateEvidence = (next) => {
      if (cancelled || controller.signal.aborted) return;
      schematicEvidenceRef.current = next;
      setSchematicEvidence(next);
    };

    const failOpen = (error) => {
      if (cancelled || controller.signal.aborted) return;
      updateEvidence({
        ...schematicEvidenceRef.current,
        status: "failed",
        fingerprint: schematicEvidenceFingerprint,
        error: error?.message || "Component evidence could not be resolved.",
        reviewMessage: "The current deterministic schematic remains available.",
        busyStartedAt: null,
      });
    };

    const pollJob = async (jobId) => {
      if (cancelled || controller.signal.aborted) return;
      try {
        const response = await apiFetch(apiUrl(`api/schematic/evidence/jobs/${encodeURIComponent(jobId)}`), {
          signal: controller.signal,
        });
        const payload = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(payload?.error || payload?.message || `Evidence job failed (HTTP ${response.status}).`);
        }
        if (payload?.status === "complete" && payload?.result) {
          acceptEvidenceResolution(payload.result, jobId, schematicEvidenceFingerprint);
          return;
        }
        if (payload?.status === "failed") {
          throw new Error(payload.error || "Evidence resolution failed.");
        }
        updateEvidence({
          ...schematicEvidenceRef.current,
          status: payload?.status === "queued" ? "queued" : "running",
          jobId,
          fingerprint: schematicEvidenceFingerprint,
          error: "",
          busyStartedAt: schematicEvidenceRef.current.busyStartedAt || Date.now(),
          progressEvents: mergeReviewProgressEvent(schematicEvidenceRef.current.progressEvents, {
            id: "schematic_evidence_background",
            message: payload?.status === "queued" ? "Waiting for the evidence resolver" : "Checking manufacturer and distributor documentation",
            elapsed: Math.max(0, Math.floor((Date.now() - Number(schematicEvidenceRef.current.busyStartedAt || Date.now())) / 1000)),
            status: "active",
            type: "stage",
          }),
        });
        schematicEvidencePollRef.current = window.setTimeout(() => pollJob(jobId), 1200);
      } catch (error) {
        if (error?.name === "AbortError" || controller.signal.aborted) return;
        failOpen(error);
      }
    };

    const start = async () => {
      const backgroundStartedAt = Date.now();
      updateEvidence({
        ...EMPTY_SCHEMATIC_EVIDENCE,
        status: "queued",
        fingerprint: schematicEvidenceFingerprint,
        busyStartedAt: backgroundStartedAt,
        progressEvents: [{
          id: "schematic_evidence_background",
          message: "Starting component and datasheet resolution",
          elapsed: 0,
          status: "active",
          type: "stage",
        }],
      });
      try {
        const response = await apiFetch(apiUrl("api/schematic/evidence/jobs"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            mode: "async",
            materials: stripFileReferences(schematicMaterials),
            schematic_state: compactSchematicStateForApi(stripFileReferences(connectionWorkspaceState || {})),
          }),
        });
        const payload = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(payload?.error || payload?.message || `Evidence resolution failed (HTTP ${response.status}).`);
        }
        if (payload?.status === "disabled") {
          updateEvidence({
            ...EMPTY_SCHEMATIC_EVIDENCE,
            status: "disabled",
            fingerprint: schematicEvidenceFingerprint,
          });
          return;
        }
        if (payload?.status === "complete") {
          acceptEvidenceResolution(payload.result || payload, payload.job_id || "", schematicEvidenceFingerprint);
          return;
        }
        const jobId = payload?.job_id;
        if (!jobId) throw new Error("Evidence resolver did not return a job ID.");
        updateEvidence({
          ...EMPTY_SCHEMATIC_EVIDENCE,
          status: payload.status === "queued" ? "queued" : "running",
          jobId,
          fingerprint: schematicEvidenceFingerprint,
          busyStartedAt: backgroundStartedAt,
          progressEvents: [{
            id: "schematic_evidence_background",
            message: payload.status === "queued" ? "Evidence resolver queued" : "Resolving component documentation",
            elapsed: 0,
            status: "active",
            type: "stage",
          }],
        });
        await pollJob(jobId);
      } catch (error) {
        if (error?.name === "AbortError" || controller.signal.aborted) return;
        failOpen(error);
      }
    };

    start();
    return () => {
      cancelled = true;
      controller.abort();
      if (schematicEvidencePollRef.current) {
        window.clearTimeout(schematicEvidencePollRef.current);
        schematicEvidencePollRef.current = null;
      }
    };
  }, [
    acceptEvidenceResolution,
    hasGeneratedSchematic,
    schematicEvidenceFingerprint,
  ]);

  useEffect(() => {
    if (!activeWorkspaceId || restoringWorkspaceRef.current) return;
    setWorkspaces((current) => current.map((workspace) => {
      if (workspace.id !== activeWorkspaceId) return workspace;
      return {
        ...workspace,
        activeSection: viewMode,
        prototypeViewState: stripFileReferences(prototypeViewState),
        virtualPrototype: virtualPrototypeState ? stripFileReferences(virtualPrototypeState) : null,
        prototypeAssistantMessages: stripFileReferences(prototypeAssistantMessages || []),
        prototypeAssistantMode,
        updatedAt: Date.now(),
        architecture: {
          ...(workspace.architecture || {}),
          activeSection: viewMode,
        },
      };
    }));
  }, [activeWorkspaceId, viewMode, prototypeViewState, virtualPrototypeState, prototypeAssistantMessages, prototypeAssistantMode]);

  useEffect(() => {
    latestWorkspacesRef.current = workspaces;
    saveWorkspaces(workspaces);
  }, [workspaces]);

  useEffect(() => {
    if (typeof window === "undefined") return undefined;
    const flushLatestProjectSnapshot = () => {
      saveWorkspaces(latestWorkspacesRef.current);
    };
    window.addEventListener("pagehide", flushLatestProjectSnapshot);
    window.addEventListener("beforeunload", flushLatestProjectSnapshot);
    return () => {
      window.removeEventListener("pagehide", flushLatestProjectSnapshot);
      window.removeEventListener("beforeunload", flushLatestProjectSnapshot);
      window.clearTimeout(projectSaveStatusTimerRef.current);
    };
  }, []);

  useEffect(() => {
    saveActiveWorkspaceId(
      activeWorkspace && hasMeaningfulWorkspaceProgress(activeWorkspace)
        ? activeWorkspaceId
        : null,
    );
  }, [activeWorkspaceId, activeWorkspace]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try { window.localStorage.setItem(SIDEBAR_WIDTH_KEY, String(Math.round(sidebarWidth))); } catch { /* non-critical UI preference */ }
  }, [sidebarWidth]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try { window.localStorage.setItem(BOM_PANE_HEIGHT_KEY, String(Math.round(bomPaneHeight))); } catch { /* non-critical UI preference */ }
  }, [bomPaneHeight]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try { window.localStorage.setItem(ASSISTANT_WIDTH_KEY, String(Math.round(assistantPanelWidth))); } catch { /* non-critical UI preference */ }
  }, [assistantPanelWidth]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      window.localStorage.setItem(
        ARCH_CONTROLS_COLLAPSED_KEY,
        architectureControlsCollapsed ? "1" : "0",
      );
    } catch { /* non-critical UI preference */ }
  }, [architectureControlsCollapsed]);

  useEffect(() => {
    if (restoringWorkspaceRef.current) return undefined;
    if (!connectionWorkspaceState || !hasMeaningfulConnectionProgress(connectionWorkspaceState)) {
      return undefined;
    }

    const timer = window.setTimeout(async () => {
      schematicValidationAbortRef.current?.abort();
      const controller = new AbortController();
      schematicValidationAbortRef.current = controller;
      try {
        const serializableState = serializeSchematicState(
          stripFileReferences(connectionWorkspaceState),
        );
        const requestId = `schematic_${activeWorkspaceId || "draft"}_${Date.now()}`;
        const result = await requestSchematicValidation(
          apiUrl("api/schematic/validate"),
          serializableState,
          controller.signal,
          requestId,
        );
        if (controller.signal.aborted) return;

        const initialSupport = initialGenerationSupportRequirements(serializableState, result);
        if (initialSupport.length) {
          const requestRevision = Number(serializableState.schematicRevision || 1);
          setConnectionWorkspaceState((current) => {
            if (Number(current?.schematicRevision || 1) !== requestRevision) return current;
            const eligible = initialGenerationSupportRequirements(current, result);
            if (!eligible.length) return current;
            const applied = applySchematicSupportRequirements(current, eligible);
            return {
              ...applied.state,
              schematicRevision: requestRevision + (applied.addedCount ? 1 : 0),
              supportAutoMaterializationEligible: false,
              supportAutoMaterializedAt: Date.now(),
              supportAutoMaterializedRequirementIds: applied.addedRequirementIds,
            };
          });
        }

        // Validation is observational for every existing revision. The only
        // mutation above is a one-shot, revision-1 generation policy for fully
        // typed deterministic support; later revisions still require preview.
        setSchematicConversionValidationSummary(result);
      } catch (error) {
        if (error?.name === "AbortError" || controller.signal.aborted) return;
        setSchematicConversionValidationSummary(schematicValidationUnavailable(error));
      }
    }, 650);

    return () => {
      window.clearTimeout(timer);
      schematicValidationAbortRef.current?.abort();
    };
  }, [schematicValidationKey, activeWorkspaceId]);

  useEffect(() => {
    if (restoringWorkspaceRef.current || !activeWorkspaceId) return undefined;
    const hasProgress = Boolean(
      nodes.length ||
        edges.length ||
        systemMap?.nodes?.length ||
        materials.length ||
        architectureTitle ||
        (Array.isArray(architectureAssistantMessages) && architectureAssistantMessages.length > 1),
    );
    if (!hasProgress) return undefined;

    const timer = window.setTimeout(() => {
      const now = Date.now();
      const snapshot = {
        nodes: stripFileReferences(nodes),
        edges: stripFileReferences(edges),
        model: stripFileReferences(architectureModel),
        systemMap: stripFileReferences(systemMap),
        architectureViewMode,
        architectureRevision,
        auditor: stripFileReferences(auditorState),
        workflowSteps: stripFileReferences(workflowSteps),
        workflowStep,
        title: architectureTitle,
        materials: stripFileReferences(materials),
        bomSections: stripFileReferences(bomSections),
        safetyNotes: stripFileReferences(safetyNotes),
        assumptions: stripFileReferences(assumptions),
        validationSummary: stripFileReferences(validationSummary),
        zoom,
        offset,
        showSupportItems,
        showConnectionLabels,
        legendCollapsed,
        assistantMessages: stripFileReferences(architectureAssistantMessages || []),
        assistantMode: architectureAssistantMode,
        savedAt: now,
      };
      setWorkspaces((current) =>
        current.map((workspace) =>
          workspace.id === activeWorkspaceId
            ? {
                ...workspace,
                title: architectureTitle || workspace.title,
                sections: { ...workspace.sections, architecture: true },
                hasProgress: true,
                architecture: snapshot,
                updatedAt: now,
              }
            : workspace,
        ),
      );
    }, 350);

    return () => window.clearTimeout(timer);
  }, [
    activeWorkspaceId,
    nodes,
    edges,
    architectureModel,
    systemMap,
    architectureViewMode,
    architectureRevision,
    auditorState,
    workflowSteps,
    workflowStep,
    architectureTitle,
    materials,
    bomSections,
    safetyNotes,
    assumptions,
    validationSummary,
    zoom,
    offset,
    showSupportItems,
    showConnectionLabels,
    legendCollapsed,
    architectureAssistantMessages,
    architectureAssistantMode,
  ]);

  useEffect(() => {
    if (restoringWorkspaceRef.current || !activeWorkspaceId) return undefined;
    const hasProgress = Boolean(
      hasMeaningfulConnectionProgress(connectionWorkspaceState) ||
        (Array.isArray(schematicAssistantMessages) && schematicAssistantMessages.length > 1),
    );
    if (!hasProgress) return undefined;

    const timer = window.setTimeout(() => {
      const now = Date.now();
      const snapshot = {
        title: schematicTitle,
        state: stripFileReferences(connectionWorkspaceState || {}),
        connectionData: stripFileReferences(connectionData),
        materials: stripFileReferences(schematicMaterials),
        bomSections: stripFileReferences(schematicBomSections),
        validationSummary: stripFileReferences(schematicValidationSummary),
        architectureValidationSummary: stripFileReferences(schematicArchitectureValidationSummary),
        conversionValidationSummary: stripFileReferences(schematicConversionValidationSummary),
        safetyNotes: stripFileReferences(schematicSafetyNotes),
        assumptions: stripFileReferences(schematicAssumptions),
        evidence: stripFileReferences(schematicEvidence),
        schematicAuditor: stripFileReferences(schematicAuditorState),
        assistantMessages: stripFileReferences(schematicAssistantMessages || []),
        assistantMode: schematicAssistantMode,
        patchHistory: stripFileReferences(compactSchematicPatchHistory(schematicPatchHistory)),
        schematicSourceRevision,
        schematicSyncStatus,
        hasProgress: true,
        savedAt: now,
      };
      setWorkspaces((current) =>
        current.map((workspace) =>
          workspace.id === activeWorkspaceId
            ? {
                ...workspace,
                title: schematicTitle || workspace.title,
                sections: { ...workspace.sections, connections: true },
                hasProgress: true,
                connections: snapshot,
                updatedAt: now,
              }
            : workspace,
        ),
      );
    }, 350);

    return () => window.clearTimeout(timer);
  }, [
    activeWorkspaceId,
    connectionWorkspaceState,
    connectionData,
    schematicTitle,
    schematicMaterials,
    schematicBomSections,
    schematicValidationSummary,
    schematicArchitectureValidationSummary,
    schematicConversionValidationSummary,
    schematicSafetyNotes,
    schematicAssumptions,
    schematicEvidence,
    schematicAuditorState,
    schematicAssistantMessages,
    schematicAssistantMode,
    schematicPatchHistory,
    schematicSourceRevision,
    schematicSyncStatus,
  ]);

  useEffect(() => {
    if (restoringWorkspaceRef.current || !activeWorkspaceId || !softwareWorkspaceHasContent(softwareWorkspaceState)) return undefined;
    const timer = window.setTimeout(() => {
      const now = Date.now();
      const snapshot = stripFileReferences(normalizeSoftwareWorkspace(softwareWorkspaceState));
      setWorkspaces((current) => current.map((workspace) => workspace.id === activeWorkspaceId
        ? {
            ...workspace,
            sections: { ...workspace.sections, softwareWorkspace: true },
            softwareWorkspace: snapshot,
            hasProgress: true,
            updatedAt: now,
          }
        : workspace));
    }, 300);
    return () => window.clearTimeout(timer);
  }, [activeWorkspaceId, softwareWorkspaceState]);

  useEffect(() => {
    setViewportReady(true);
  }, []);

  useEffect(() => {
    if (viewMode === "chat") setSidebarOpen(false);
  }, [viewMode]);

  useEffect(() => {
    const onResize = () => forceRender((v) => v + 1);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  useEffect(() => {
    if (!contextMenu) return;

    const closeMenu = (event) => {
      if (event.target.closest(".context-menu")) return;
      setContextMenu(null);
    };

    const onKeyDown = (event) => {
      if (event.key === "Escape") setContextMenu(null);
    };

    window.addEventListener("pointerdown", closeMenu);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("pointerdown", closeMenu);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [contextMenu]);

  useEffect(() => {
    if (!isPromptingArchitecture || !architecturePromptStartedAt) return;

    const intervalId = window.setInterval(() => {
      setArchitectureElapsedMs(Date.now() - architecturePromptStartedAt);
    }, 250);

    return () => window.clearInterval(intervalId);
  }, [isPromptingArchitecture, architecturePromptStartedAt]);

  useEffect(() => {
    if (!isPromptingArchitecture) return;

    const stages = [
      [1200, "Extracting functional requirements"],
      [4200, "Selecting concrete parts and roles"],
      [8200, "Building typed architecture graph"],
      [13000, "Generating BoM and workflow"],
      [19000, "Normalizing wires and labels"],
      [26000, "Validating power/data/mechanical paths"],
      [34000, "Preparing canvas layout"],
    ];

    const timers = stages.map(([delay, label]) =>
      window.setTimeout(() => {
        appendArchitectureProgress(label, "done");
      }, delay)
    );

    return () => timers.forEach((timer) => window.clearTimeout(timer));
  }, [isPromptingArchitecture, appendArchitectureProgress]);

  useEffect(() => {
    if (!createDialogOpen) return;

    const onKeyDown = (event) => {
      if (event.key === "Escape") setCreateDialogOpen(false);
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [createDialogOpen]);

  const getLocalPoint = useCallback((event) => {
    const rect = viewportRef.current.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }, []);

  const zoomAt = useCallback((clientPoint, zoomFactor) => {
    const viewport = viewportRef.current;
    if (!viewport) return;

    const rect = viewport.getBoundingClientRect();

    const mouse = {
      x: clientPoint.x - rect.left,
      y: clientPoint.y - rect.top,
    };

    const center = {
      x: rect.width / 2,
      y: rect.height / 2,
    };

    setZoom((currentZoom) => {
      const nextZoom = clamp(currentZoom * zoomFactor, 0.25, 2.75);

      setOffset((currentOffset) => {
        const worldBeforeZoom = {
          x: (mouse.x - center.x - currentOffset.x) / currentZoom,
          y: (mouse.y - center.y - currentOffset.y) / currentZoom,
        };

        return {
          x: mouse.x - center.x - worldBeforeZoom.x * nextZoom,
          y: mouse.y - center.y - worldBeforeZoom.y * nextZoom,
        };
      });

      return nextZoom;
    });
  }, []);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;

    const onWheel = (event) => {
      if (viewMode !== "architecture") return;

      event.preventDefault();
      event.stopPropagation();

      const zoomFactor = Math.exp(-event.deltaY * 0.008);
      zoomAt({ x: event.clientX, y: event.clientY }, zoomFactor);
    };

    viewport.addEventListener("wheel", onWheel, { passive: false });

    return () => {
      viewport.removeEventListener("wheel", onWheel);
    };
  }, [zoomAt, viewportReady, viewMode]);

  const handleViewportPointerDown = useCallback(
    (event) => {
      if (viewMode !== "architecture") return;
      if (event.button !== 0) return;

      setSelectedId(null);
      setSelectedEdge(null);
      setSelectedSystemMapNodeId(null);
      setSelectedSystemMapRelationshipId(null);

      dragRef.current = {
        mode: "pan",
        start: getLocalPoint(event),
        offsetStart: offset,
      };

      viewportRef.current.setPointerCapture(event.pointerId);
    },
    [offset, getLocalPoint, viewMode]
  );

  const handleNodePointerDown = useCallback((event, node) => {
    event.stopPropagation();

    setSelectedId(node.id);

    dragRef.current = {
      mode: "node",
      nodeId: node.id,
      mouseStart: { x: event.clientX, y: event.clientY },
      nodeStart: { x: node.x, y: node.y },
    };

    viewportRef.current.setPointerCapture(event.pointerId);
  }, []);

  const handlePointerMove = useCallback(
    (event) => {
      // Capture the drag object now. Do not read dragRef.current from inside
      // a React state updater because pointer-up may clear the ref first.
      const drag = dragRef.current;

      if (!drag) return;

      const local = getLocalPoint(event);

      if (drag.mode === "pan") {
        const dx = local.x - drag.start.x;
        const dy = local.y - drag.start.y;

        setOffset({
          x: drag.offsetStart.x + dx,
          y: drag.offsetStart.y + dy,
        });

        return;
      }

      if (drag.mode === "node") {
        const dx = (event.clientX - drag.mouseStart.x) / zoom;
        const dy = (event.clientY - drag.mouseStart.y) / zoom;

        const nodeId = drag.nodeId;
        const nodeStart = drag.nodeStart;

        setNodes((currentNodes) =>
          currentNodes.map((node) =>
            node.id === nodeId
              ? {
                  ...node,
                  x: nodeStart.x + dx,
                  y: nodeStart.y + dy,
                }
              : node
          )
        );
      }
    },
    [zoom, getLocalPoint]
  );

  const endDrag = useCallback((event) => {
    const viewport = viewportRef.current;

    dragRef.current = null;

    try {
      if (viewport?.hasPointerCapture?.(event.pointerId)) {
        viewport.releasePointerCapture(event.pointerId);
      }
    } catch {
      // Pointer capture may already have been released.
    }
  }, []);

  const zoomFromCenter = useCallback(
    (factor) => {
      const viewport = viewportRef.current;
      if (!viewport) return;
      const rect = viewport.getBoundingClientRect();
      zoomAt({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }, factor);
    },
    [zoomAt]
  );

  const resetArchitectureLayout = useCallback(() => {
    setSelectedSystemMapNodeId(null);
    setSelectedSystemMapRelationshipId(null);
    if (architectureViewMode === "system_map" && systemMapAvailable) {
      requestAnimationFrame(() => fitViewToNodes(systemMapFitNodes));
      return;
    }
    const layout = layoutArchitectureGraph(nodes, edges);
    setNodes(layout.nodes);
    setEdges(layout.edges);
    setSelectedId(null);
    setSelectedEdge(null);
    requestAnimationFrame(() => fitViewToNodes(graphNodesForDisplay(layout.nodes, showSupportItems)));
  }, [nodes, edges, fitViewToNodes, showSupportItems, architectureViewMode, systemMapAvailable, systemMapFitNodes]);

  const fitCurrentArchitectureView = useCallback(() => {
    fitViewToNodes(
      architectureViewMode === "system_map" && systemMapAvailable
        ? systemMapFitNodes
        : visibleNodes,
    );
  }, [architectureViewMode, systemMapAvailable, systemMapFitNodes, visibleNodes, fitViewToNodes]);

  const switchArchitectureViewMode = useCallback((nextMode) => {
    if (nextMode === "system_map") {
      if (!systemMapAvailable) return;
      setArchitectureViewMode("system_map");
      setSelectedId(null);
      setSelectedEdge(null);
      requestAnimationFrame(() => fitViewToNodes(systemMapFitNodes));
      return;
    }

    setArchitectureViewMode("electrical_detail");
    setSelectedSystemMapNodeId(null);
    setSelectedSystemMapRelationshipId(null);
    requestAnimationFrame(() => fitViewToNodes(visibleNodes));
  }, [systemMapAvailable, systemMapFitNodes, visibleNodes, fitViewToNodes]);

  const viewSystemMapNodeInElectricalDetail = useCallback((mapNode) => {
    const componentId = mapNode?.entityType === "component" && nodes.some((node) => node.id === mapNode.id)
      ? mapNode.id
      : resolveCanonicalComponentId(mapNode, nodes);
    setArchitectureViewMode("electrical_detail");
    setSelectedSystemMapNodeId(null);
    setSelectedSystemMapRelationshipId(null);
    if (componentId) {
      setSelectedId(componentId);
      setSelectedEdge(null);
    }
    requestAnimationFrame(() => fitViewToNodes(visibleNodes));
  }, [nodes, visibleNodes, fitViewToNodes]);

  const focusGraphTarget = useCallback(
    ({ subjectId, subjectType, partId } = {}) => {
      const requestedId = String(subjectId || partId || "").trim();
      if (!requestedId) return;
      setArchitectureViewMode("electrical_detail");
      setSelectedSystemMapNodeId(null);
      setSelectedSystemMapRelationshipId(null);
      const edge = edges.find((candidate) => candidate.id === requestedId);
      const node = nodes.find(
        (candidate) =>
          candidate.id === requestedId ||
          candidate.raw_id === requestedId ||
          candidate.part_id === requestedId ||
          (partId && candidate.part_id === partId)
      );
      const focusedNode = node || (edge ? nodes.find((candidate) => candidate.id === edge.to) : null);
      if (edge) {
        setSelectedEdge({
          id: edge.id,
          edge,
          fromNode: nodes.find((candidate) => candidate.id === edge.from),
          toNode: nodes.find((candidate) => candidate.id === edge.to),
        });
        setSelectedId(null);
      } else if (focusedNode) {
        setSelectedId(focusedNode.id);
        setSelectedEdge(null);
      } else if (/edge|connection|wire/i.test(String(subjectType || ""))) {
        return;
      }
      if (!focusedNode) return;
      if (isSupportGraphNode(focusedNode)) setShowSupportItems(true);
      const viewport = viewportRef.current;
      const rect = viewport?.getBoundingClientRect();
      if (!rect) return;
      const nextZoom = clamp(Math.max(zoom, 0.9), 0.25, 1.35);
      const rightInset = assistantOpen ? Math.min(assistantPanelWidth, rect.width * 0.5) : 0;
      setZoom(nextZoom);
      setOffset({
        x: -rightInset / 2 - focusedNode.x * nextZoom,
        y: -focusedNode.y * nextZoom,
      });
    },
    [nodes, edges, zoom, assistantOpen]
  );

  useEffect(() => {
    if (["connections", "software_workspace"].includes(viewMode)) setSidebarOpen(false);
  }, [viewMode]);

  const toggleWorkspaceDrawer = useCallback((tab) => {
    if (viewMode === "connections") {
      if (tab === "evidence") {
        setSidebarOpen(false);
        setAssistantOpen(true);
        return;
      }
      if (sidebarOpen && schematicSidebarTab === tab) {
        setSidebarOpen(false);
        return;
      }
      setSchematicSidebarTab(tab);
      setSidebarOpen(true);
      return;
    }

    if (viewMode === "architecture") {
      if (sidebarOpen && architectureSidebarTab === tab) {
        setSidebarOpen(false);
        return;
      }
      setArchitectureSidebarTab(tab);
      setSidebarOpen(true);
      return;
    }

    if (viewMode === "virtual_prototype") {
      if (sidebarOpen && prototypeSidebarTab === tab) {
        setSidebarOpen(false);
        return;
      }
      setPrototypeSidebarTab(tab);
      setSidebarOpen(true);
    }
  }, [architectureSidebarTab, schematicSidebarTab, prototypeSidebarTab, sidebarOpen, viewMode]);

  const focusSchematicIssue = useCallback((issue) => {
    if (!issue) return;
    setSidebarOpen(false);
    setSchematicFocusRequest({
      id: `schematic-focus-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      issue,
    });
  }, []);

  const resolveSchematicIssue = useCallback((issue) => {
    if (!issue) return;
    const subject = issue.subjectLabel || issue.subjectId || issue.subject_id || "this schematic item";
    const message = [
      `Resolve this existing schematic issue: ${issue.code || issue.id || "SCHEMATIC.ISSUE"}.`,
      `Subject: ${subject}.`,
      issue.message || "",
      "Prioritize the current blocker, inspect the connected nets, propose the smallest safe typed repair, validate it, and ask for approval before applying it.",
    ].filter(Boolean).join(" ");
    setSidebarOpen(false);
    setAssistantOpen(true);
    setSchematicAssistantMode("agent");
    setQueuedSchematicPrompt({
      id: `schematic-issue-review-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      prompt: message,
      mode: "agent",
      action: "resolve_existing_schematic_issue",
      architecture: currentArchitectureForAudit(),
    });
  }, [currentArchitectureForAudit]);

  const focusArchitectureIssue = useCallback((issue) => {
    if (!issue) return;
    setArchitectureSidebarTab("blockers");
    setSidebarOpen(true);
    focusGraphTarget({
      subjectId: issue.subjectId || issue.subject_id || issue.id,
      subjectType: issue.subjectType || issue.subject_type,
      partId: issue.partId || issue.part_id || issue.evidence?.part_id,
    });
  }, [focusGraphTarget]);

  const resolveArchitectureIssue = useCallback(async (issue) => {
    if (!issue || auditorBusy) return;
    setArchitectureSidebarTab("auditor");
    setSidebarOpen(true);
    focusGraphTarget({
      subjectId: issue.subjectId || issue.subject_id || issue.id,
      subjectType: issue.subjectType || issue.subject_type,
      partId: issue.partId || issue.part_id || issue.evidence?.part_id,
    });

    // Resolution is intentionally driven by the dedicated proposal endpoint,
    // not by free-form chat.  The endpoint refreshes the issue, attempts a
    // deterministic repair, dry-runs a focused repair or local redesign, and
    // returns either an approval card or an exact evidence/decision path.
    await proposeAuditorOperation(issue);
  }, [auditorBusy, focusGraphTarget, proposeAuditorOperation]);

  const handleViewportContextMenu = useCallback(
    (event) => {
      if (viewMode !== "architecture") return;

      event.preventDefault();

      const viewport = viewportRef.current;
      if (!viewport) return;

      const local = getLocalPoint(event);
      const world = screenToWorld(local, viewport, zoom, offset);

      setContextMenu({
        x: event.clientX,
        y: event.clientY,
        world,
      });
    },
    [viewMode, getLocalPoint, zoom, offset]
  );

  const openCreateDialog = useCallback(() => {
    if (!contextMenu) return;

    setPendingNodePosition(contextMenu.world);
    setCreateForm({ label: "", type: "MCU", pinsText: "" });
    setCreateDialogOpen(true);
    setContextMenu(null);
  }, [contextMenu]);

  const submitCreateNode = useCallback(
    (event) => {
      event.preventDefault();

      const label = createForm.label.trim();
      if (!label) return;

      const id = createNodeId();
      const pins = parsePinList(createForm.pinsText);

      setNodes((current) => [
        ...current,
        {
          id,
          label,
          type: createForm.type,
          x: pendingNodePosition.x,
          y: pendingNodePosition.y,
          pins,
        },
      ]);

      setSelectedId(id);
      setCreateDialogOpen(false);
    },
    [createForm, pendingNodePosition]
  );

  const gridStyle =
    viewMode === "architecture"
      ? {
          backgroundPosition: `calc(50% + ${offset.x}px) calc(50% + ${offset.y}px)`,
          backgroundSize: `${GRID_SIZE * zoom}px ${GRID_SIZE * zoom}px`,
        }
      : undefined;

  const lifecycleViews = ["overview", "requirements", "system_design", "implementation", "verification", "changes", "project_library", "project_settings", "bom", "build_plan"];
  const isEngineeringEditorMode = isEngineeringEditorView(viewMode);
  const shellTransitionDirection = workspaceShellTransition?.direction || "";
  const editorRailViewMode = isEngineeringEditorMode
    ? viewMode
    : workspaceShellTransition?.editorView || null;
  const showLifecycleNavigation = !isEngineeringEditorMode || shellTransitionDirection === "to-editor";
  const softwareGenerationRailVisible = editorRailViewMode === "software_workspace"
    && !softwareWorkspaceHasContent(softwareWorkspaceState);
  const showWorkspaceToolRail = (["architecture", "connections", "virtual_prototype"].includes(editorRailViewMode)
    || softwareGenerationRailVisible)
    && (isEngineeringEditorMode || shellTransitionDirection === "to-lifecycle");
  const editorRailItems = editorRailViewMode === "software_workspace"
    ? [
        { id: "architecture", label: "System Architecture", icon: Network },
        { id: "connections", label: "Schematic", icon: CircuitBoard },
        { id: "virtual_prototype", label: "Virtual Prototype", icon: Box },
        { id: "implementation", label: "Implementation", icon: Wrench },
        { id: "project_library", label: "Projects", icon: FolderKanban },
      ]
    : editorRailViewMode === "connections"
    ? [
        { id: "bom", label: "Bill of Materials", icon: Package },
        { id: "pcb_readiness", label: "PCB Readiness", icon: ShieldCheck, count: pcbReadinessReport.blockingIssueCount },
        { id: "blockers", label: "Issues", icon: ShieldAlert, count: schematicOpenBlockerCount },
        { id: "nets", label: "Nets", icon: Network },
        { id: "components", label: "Components", icon: Blocks },
        { id: "history", label: "Projects", icon: History },
      ]
    : editorRailViewMode === "virtual_prototype"
      ? [
          { id: "assembly", label: "Assembly", icon: Blocks },
          { id: "inspector", label: "Selected item", icon: Search },
          { id: "parameters", label: "CAD parameters", icon: Ruler },
          { id: "features", label: "Feature history", icon: GitBranch },
          { id: "cad_export", label: "CAD export", icon: FileCode2 },
          { id: "regions", label: "Functional regions", icon: ScanLine },
          { id: "view", label: "View controls", icon: SlidersHorizontal },
          { id: "history", label: "Projects", icon: History },
        ]
      : [
          { id: "convert", label: "Convert", icon: Wrench },
          { id: "bom", label: "Bill of Materials", icon: Package },
          { id: "build", label: "Build order", icon: ListChecks },
          { id: "blockers", label: "Blockers and audit", icon: ShieldAlert, count: validationSummary?.counts?.structural_blockers || 0 },
          { id: "history", label: "Projects", icon: History },
        ];
  const editorRailActiveTab = editorRailViewMode === "software_workspace"
    ? ""
    : editorRailViewMode === "connections"
      ? schematicSidebarTab
      : editorRailViewMode === "virtual_prototype"
        ? prototypeSidebarTab
        : architectureSidebarTab;
  const activeConversationRequirements = useMemo(() => {
    const conversation = conversationLibrary.find((item) => item?.id === requestedChatConversationId) || null;
    return Array.isArray(conversation?.derivedRequirements) ? conversation.derivedRequirements : [];
  }, [conversationLibrary, requestedChatConversationId]);
  const activeProjectConversation = useMemo(() => {
    if (!activeWorkspaceId) return null;
    const sourceConversationId = activeWorkspace?.sourceConversationId || requestedChatConversationId || null;
    return conversationLibrary.find((conversation) => {
      if (!conversation) return false;
      if (sourceConversationId && conversation.id === sourceConversationId) return true;
      const linkedWorkspaceIds = Array.isArray(conversation.linkedWorkspaceIds)
        ? conversation.linkedWorkspaceIds
        : [conversation.linkedWorkspaceId].filter(Boolean);
      return linkedWorkspaceIds.includes(activeWorkspaceId);
    }) || null;
  }, [activeWorkspace, activeWorkspaceId, conversationLibrary, requestedChatConversationId]);
  const architectureFinalized = Boolean(
    architectureModel
      && typeof architectureModel === "object"
      && architectureModel.is_authoritative !== false
      && architectureModel.authority_status !== "draft_reconstructed"
      && Array.isArray(architectureModel.components)
      && architectureModel.components.length,
  );
  const needsChatFinalization = Boolean(activeWorkspaceId && !architectureFinalized);
  const canonicalProjectArchitecture = activeWorkspaceId
    ? currentArchitectureForAudit()
    : activeConversationRequirements.length
      ? { title: "Draft project requirements", requirements: [], architecture_revision: 0 }
      : currentArchitectureForAudit();
  // Conversation extraction is persisted with the chat snapshot. Re-project it
  // into linked and unlinked project views during hydration so Requirements never
  // disappears merely because the user reloaded before a workspace save completed.
  const projectArchitectureContext = activeConversationRequirements.length
    ? mergeExtractedRequirements(canonicalProjectArchitecture, activeConversationRequirements, { revision: architectureRevision }).architecture
    : canonicalProjectArchitecture;
  const unifiedProjectContext = {
    workspaceId: activeWorkspaceId || "",
    title: activeWorkspace?.title || architectureTitle || "Untitled hardware project",
    description: activeWorkspace?.description
      || currentArchitectureForAudit()?.product_description
      || currentArchitectureForAudit()?.project_summary
      || currentArchitectureForAudit()?.summary
      || currentArchitectureForAudit()?.description
      || "",
    updatedAt: activeWorkspace?.updatedAt || 0,
    phase: activeWorkspace?.phase || activeWorkspace?.projectPhase || currentArchitectureForAudit()?.project_phase || currentArchitectureForAudit()?.lifecycle_stage || "",
    architectureFinalized,
    needsChatFinalization,
    chatDraft: {
      conversationId: activeProjectConversation?.id || requestedChatConversationId || "",
      title: activeProjectConversation?.title || activeWorkspace?.sourceConversationTitle || "",
      messageCount: Number(activeProjectConversation?.messageCount || 0),
      requirementCount: Number(activeProjectConversation?.derivedRequirements?.length || activeConversationRequirements.length || 0),
    },
    architecture: projectArchitectureContext,
    revision: architectureRevision,
    schematic: downstreamSchematicState,
    workingSchematicCandidate: connectionWorkspaceState?.workingSchematicCandidate === true
      ? connectionWorkspaceState
      : null,
    virtualPrototype: virtualPrototypeState,
    softwareWorkspace: softwareWorkspaceState,
    schematicSyncStatus,
    validationSummary,
    artifacts: {
      schematic: downstreamSchematicState && schematicStateHasGeneratedContent(downstreamSchematicState)
        ? serializeSchematicState(stripFileReferences(downstreamSchematicState))
        : null,
      working_schematic_candidate: connectionWorkspaceState?.workingSchematicCandidate === true
        ? serializeSchematicState(stripFileReferences(connectionWorkspaceState))
        : null,
      virtual_prototype: virtualPrototypeState ? stripFileReferences(virtualPrototypeState) : null,
      software_workspace: softwareWorkspaceHasContent(softwareWorkspaceState)
        ? stripFileReferences(normalizeSoftwareWorkspace(softwareWorkspaceState))
        : null,
    },
  };
  const workflowProjectSummary = summarizeProjectWorkspace(unifiedProjectContext);
  const workflowSynchronization = summarizeChangeSynchronization(
    workflowProjectSummary,
    chatWorkflowState.lastSystemPatchResult,
    chatWorkflowState.systemPatchPreview,
  );
  const workflowCompletedRevision = Number(
    chatWorkflowState.lastSystemPatchResult?.design_revision_after
      || chatWorkflowState.lastSystemPatchResult?.revision
      || 0,
  ) || 0;

  useEffect(() => {
    const latestChange = chatWorkflowState.lastSystemPatchResult;
    const terminalStatus = workflowSynchronization.allCurrent
      ? "complete"
      : workflowSynchronization.complete
        ? "resolved_with_unresolved"
        : "";
    if (!activeWorkspaceId || !latestChange || !terminalStatus || latestChange.status === terminalStatus) return;
    const completedAt = new Date().toISOString();
    const completedResult = {
      ...latestChange,
      status: terminalStatus,
      propagation_summary: workflowSynchronization.graph?.summary || latestChange.propagation_summary || {},
      change_propagation_graph: workflowSynchronization.graph || latestChange.change_propagation_graph || null,
      completed_at: latestChange.completed_at || completedAt,
    };
    setChatWorkflowState((current) => normalizeChangeWorkflowMemory({
      ...current,
      lastSystemPatchResult: completedResult,
    }));
    setWorkspaces((current) => current.map((workspace) => workspace.id === activeWorkspaceId
      ? {
          ...workspace,
          changeWorkflow: normalizeChangeWorkflowMemory({
            ...(workspace.changeWorkflow || {}),
            lastSystemPatchResult: completedResult,
          }),
          updatedAt: Date.now(),
        }
      : workspace));
  }, [activeWorkspaceId, chatWorkflowState.lastSystemPatchResult, workflowCompletedRevision, workflowSynchronization.allCurrent, workflowSynchronization.complete, workflowSynchronization.graph]);

  return (
    <div
      className={`app unified-app ${isEngineeringEditorMode ? "engineering-editor-mode" : ""} ${shellTransitionDirection ? `workspace-shell-transition workspace-shell-${shellTransitionDirection}` : ""} ${sidebarOpen && viewMode === "architecture" ? "arch-sidebar-is-open" : ""}`}
      data-shell-transition={shellTransitionDirection || "idle"}
    >
      {showLifecycleNavigation ? (
        <UnifiedProjectNavigation
          viewMode={viewMode}
          projectContext={unifiedProjectContext}
          pendingChange={Boolean(chatWorkflowState.systemPatchPreview)}
          onNavigate={openUnifiedDestination}
          onOpenAssistant={() => setViewMode("chat")}
        />
      ) : null}
      {showWorkspaceToolRail ? (
        <WorkspaceToolRail
          items={editorRailItems}
          activeTab={editorRailActiveTab}
          drawerOpen={sidebarOpen}
          onSelect={(itemId) => {
            if (editorRailViewMode === "software_workspace") {
              openUnifiedDestination(itemId);
              return;
            }
            toggleWorkspaceDrawer(itemId);
          }}
          onProfile={() => {
            if (editorRailViewMode === "software_workspace") {
              openUnifiedDestination("project_settings");
              return;
            }
            toggleWorkspaceDrawer("account");
          }}
          onBrandClick={() => openUnifiedDestination("overview")}
          profileActive={
            sidebarOpen &&
            (editorRailViewMode === "connections"
              ? schematicSidebarTab === "account"
              : editorRailViewMode === "virtual_prototype"
                ? prototypeSidebarTab === "account"
                : architectureSidebarTab === "account")
          }
          architectureViewMode={
            editorRailViewMode === "architecture" && systemMapAvailable ? architectureViewMode : null
          }
          onArchitectureViewModeChange={
            editorRailViewMode === "architecture" && systemMapAvailable ? switchArchitectureViewMode : null
          }
        />
      ) : null}
      {shellTransitionDirection ? (
        <div className="workspace-shell-morph-mark" aria-hidden="true">
          <MaverickMark />
        </div>
      ) : null}

      {sidebarOpen && viewMode === "connections" ? (
        <aside
          className="sidebar workspace-panel-drawer schematic-workspace-sidebar is-resizable"
          style={{ "--workspace-drawer-width": `${sidebarWidth}px` }}
        >
          <div className="workspace-drawer-layout">
            <WorkspaceDrawerHeader
              eyebrow="Schematic workspace"
              title={
                schematicSidebarTab === "bom"
                  ? "Bill of Materials"
                  : schematicSidebarTab === "pcb_readiness"
                  ? "PCB Readiness"
                  : schematicSidebarTab === "evidence"
                  ? "Evidence agent"
                  : schematicSidebarTab === "blockers"
                  ? "Schematic issues"
                  : schematicSidebarTab === "nets"
                  ? "Nets"
                  : schematicSidebarTab === "components"
                  ? "Component selection"
                  : schematicSidebarTab === "history"
                  ? "Project history"
                  : "Account"
              }
              onClose={() => setSidebarOpen(false)}
            />
            <div className="workspace-drawer-scroll">
              {schematicSidebarTab === "bom" ? (
                schematicMaterials.length ? (
                  <BuildKitPanel
                    materials={schematicMaterials}
                    bomSections={schematicBomSections}
                    assumptions={schematicAssumptions}
                    safetyNotes={schematicSafetyNotes}
                  />
                ) : (
                  <div className="schematic-sidebar-empty">
                    <Package size={20} />
                    <strong>No BoM yet</strong>
                    <p>Create a schematic with the agent or convert an architecture first.</p>
                  </div>
                )
              ) : schematicSidebarTab === "pcb_readiness" ? (
                <PCBReadinessPanel
                  report={pcbReadinessReport}
                  locked={!downstreamSchematicState}
                  onResolveIssue={resolvePcbReadinessIssue}
                  onApproveBoardOutline={approvePcbBoardOutline}
                />
              ) : schematicSidebarTab === "evidence" ? (
                <SchematicEvidencePanel
                  evidenceState={schematicEvidence}
                  validationSummary={schematicValidationSummary}
                  materials={schematicMaterials}
                  hasSchematic={hasGeneratedSchematic}
                  onGenerateVerified={runVerifiedSchematicReview}
                  onSendMessage={sendSchematicReviewMessage}
                  onApplyProposal={applyPendingSchematicProposal}
                  onDismissProposal={dismissPendingSchematicProposal}
                  onUndoProposal={undoPendingSchematicProposal}
                  onFocusIssue={focusSchematicIssue}
                  onResolveIssue={resolveSchematicIssue}
                  onReviewArchitecture={() => {
                    setViewMode("architecture");
                    setArchitectureSidebarTab("auditor");
                    setSidebarOpen(true);
                  }}
                  schematicRevision={Number(connectionWorkspaceState?.schematicRevision || 1)}
                  onAttachmentsChange={updateSchematicReviewAttachments}
                  elapsedSeconds={schematicReviewElapsed}
                />
              ) : schematicSidebarTab === "blockers" ? (
                <SchematicBlockersPanel
                  validationSummary={schematicValidationSummary}
                  auditorState={schematicAuditorState}
                  evidenceIssues={schematicEvidence?.reviewIssues || []}
                  auditorBusy={schematicAuditorBusy}
                  auditorProgress={schematicAuditorProgress}
                  auditElapsed={schematicAuditorElapsed}
                  auditStartedAt={schematicAuditorStartedAt || 0}
                  auditActivityLabel={schematicAuditorActivityLabel}
                  onRunAudit={runSchematicAudit}
                  onResolveSafe={resolveAllSafeSchematicIssues}
                  onFocusIssue={focusSchematicIssue}
                  onResolveIssue={resolveSchematicIssue}
                  onVerify={runVerifiedSchematicReview}
                  verifyBusy={["queued", "running", "reviewing", "chatting"].includes(schematicEvidence?.status)}
                  verifyElapsed={schematicReviewElapsed}
                  verifyStartedAt={schematicEvidence?.busyStartedAt || 0}
                  managedByAssistant
                  onOpenAssistant={() => {
                    setSidebarOpen(false);
                    setAssistantOpen(true);
                  }}
                />
              ) : schematicSidebarTab === "nets" ? (
                <SchematicNetsPanel inspector={schematicNetInspector} controllerRef={schematicNetControllerRef} />
              ) : schematicSidebarTab === "components" ? (
                <div className="component-library-scroll schematic-component-library">
                  {CONNECTION_PART_LIBRARY.map((section) => (
                    <section key={section.title} className="component-library-section">
                      <h3>{section.title}</h3>
                      <div className="component-library-grid">
                        {section.items.map((item) => (
                          <button
                            key={`${section.title}-${item.type}-${item.name}-${item.label}`}
                            className={
                              item.type === "blank_ic" || item.type === "datasheet_placeholder"
                                ? "component-tile component-tile-primary"
                                : "component-tile"
                            }
                            onClick={() => {
                              window.dispatchEvent(
                                new CustomEvent("vibecode-part-selected", { detail: item }),
                              );
                            }}
                          >
                            <span className="component-tile-preview">
                              <ComponentTilePreview type={item.type} pinCount={item.pinCount} icon={item.icon} />
                            </span>
                            <span className="component-tile-name">{item.name}</span>
                          </button>
                        ))}
                      </div>
                    </section>
                  ))}
                </div>
              ) : schematicSidebarTab === "history" ? (
                <WorkspaceHistoryPanel
                  filteredWorkspaces={filteredWorkspaces}
                  workspaceSummaries={workspaceSummaries}
                  activeWorkspaceId={activeWorkspaceId}
                  workspaceSearch={workspaceSearch}
                  setWorkspaceSearch={setWorkspaceSearch}
                  onOpen={(workspaceId) => openWorkspace(workspaceId, "connections")}
                  onCreate={createNewArchitectureWorkspace}
                  onRename={setPendingWorkspaceRenameId}
                  onDelete={setPendingWorkspaceDeleteId}
                  onDelink={setPendingWorkspaceDelinkId}
                />
              ) : (
                <WorkspaceAccountPanel projectCount={workspaces.length} />
              )}
            </div>
          </div>
          <div
            className="sidebar-horizontal-resizer"
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize schematic menu"
            onPointerDown={startSidebarResize}
          />
        </aside>
      ) : null}

      {sidebarOpen && viewMode === "architecture" ? (
        <aside
          ref={architectureSidebarRef}
          className="sidebar workspace-panel-drawer architecture-project-sidebar is-resizable"
          style={{ "--workspace-drawer-width": `${sidebarWidth}px` }}
        >
          <div className="workspace-drawer-layout">
            <WorkspaceDrawerHeader
              eyebrow="Architecture workspace"
              title={
                architectureSidebarTab === "convert"
                  ? "Convert design"
                  : architectureSidebarTab === "bom"
                  ? "Bill of Materials"
                  : architectureSidebarTab === "build"
                  ? "Build order"
                  : architectureSidebarTab === "auditor"
                  ? "Auditor agent"
                  : architectureSidebarTab === "blockers"
                  ? "Blockers and audit"
                  : architectureSidebarTab === "history"
                  ? "Project history"
                  : "Account"
              }
              onClose={() => setSidebarOpen(false)}
            />
            <div className="workspace-drawer-scroll">
              {architectureSidebarTab === "convert" ? (
                <div className="architecture-convert-panel">
                  <span className="workspace-panel-eyebrow">SYSTEM DESIGN</span>
                  <h3>Convert the active architecture</h3>
                  <p>Create a separate editable artifact projected from the canonical system model.</p>
                  <button type="button" onClick={() => queueAiSchematicGeneration({ replaceExisting: false })}>
                    <Cpu size={18} /><span><strong>Convert to Schematic</strong><small>Open the Schematic Agent and generate grounded electrical nets.</small></span><ChevronRight size={16} />
                  </button>
                  <button type="button" onClick={() => queueVirtualPrototypeGeneration({ replaceExisting: false })}>
                    <Box size={18} /><span><strong>Convert to Virtual Prototype</strong><small>Open the mechanical agent and build a constrained physical assembly.</small></span><ChevronRight size={16} />
                  </button>
                  <button type="button" onClick={() => { setViewMode("software_workspace"); setSidebarOpen(false); }}>
                    <Code2 size={18} /><span><strong>Convert to Software Workspace</strong><small>Open the project software gate, then generate architecture-linked code with one click and preflight validation.</small></span><ChevronRight size={16} />
                  </button>
                </div>
              ) : architectureSidebarTab === "bom" ? (
                materials.length > 0 ? (
                  <BuildKitPanel
                    materials={materials}
                    bomSections={bomSections}
                    assumptions={assumptions}
                    safetyNotes={safetyNotes}
                    onFocusGraphTarget={focusGraphTarget}
                  />
                ) : (
                  <div className="bom-empty">
                    <strong>No BoM yet</strong>
                    <p>Ask the assistant to generate an architecture, then the exact parts list will appear here.</p>
                  </div>
                )
              ) : architectureSidebarTab === "build" ? (
                <WorkspaceBuildOrderPanel steps={workflowSteps} activeStep={workflowStep} onStepChange={setWorkflowStep} />
              ) : architectureSidebarTab === "auditor" ? (
                <div className="auditor-moved-panel">
                  <ShieldCheck size={22} />
                  <strong>Auditor merged into Maverick Agent</strong>
                  <p>Review, repair, approve, and revalidate architecture changes from the agent on the right.</p>
                  <button type="button" onClick={() => { setAssistantOpen(true); setArchitectureAssistantMode("agent"); setArchitectureSidebarTab("blockers"); }}>Open Maverick Agent</button>
                </div>
              ) : architectureSidebarTab === "blockers" ? (
                <ArchitectureBlockersPanel
                  validationSummary={validationSummary}
                  auditorState={auditorState}
                  auditorBusy={auditorBusy}
                  auditorProgress={auditorProgress}
                  auditElapsed={auditorChatElapsed}
                  auditStartedAt={auditorChatStartedAt || 0}
                  auditActivityLabel={auditorActivityLabel}
                  onRunAudit={runArchitectureAudit}
                  onResolveSafe={resolveAllSafeIssues}
                  onFocusIssue={focusArchitectureIssue}
                  onResolveIssue={resolveArchitectureIssue}
                />
              ) : architectureSidebarTab === "history" ? (
                <WorkspaceHistoryPanel
                  filteredWorkspaces={filteredWorkspaces}
                  workspaceSummaries={workspaceSummaries}
                  activeWorkspaceId={activeWorkspaceId}
                  workspaceSearch={workspaceSearch}
                  setWorkspaceSearch={setWorkspaceSearch}
                  onOpen={(workspaceId) => openWorkspace(workspaceId, "architecture")}
                  onCreate={createNewArchitectureWorkspace}
                  onRename={setPendingWorkspaceRenameId}
                  onDelete={setPendingWorkspaceDeleteId}
                  onDelink={setPendingWorkspaceDelinkId}
                />
              ) : (
                <WorkspaceAccountPanel projectCount={workspaces.length} />
              )}
            </div>
          </div>
          <div
            className="sidebar-horizontal-resizer"
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize architecture menu"
            onPointerDown={startSidebarResize}
          />
        </aside>
      ) : null}

      {sidebarOpen && viewMode === "virtual_prototype" ? (
        <aside className="sidebar workspace-panel-drawer prototype-workspace-sidebar is-resizable" style={{ "--workspace-drawer-width": `${sidebarWidth}px` }}>
          <div className="workspace-drawer-layout">
            <WorkspaceDrawerHeader
              eyebrow="Virtual Prototype workspace"
              title={prototypeSidebarTab === "assembly" ? "Assembly" : prototypeSidebarTab === "inspector" ? "Selected item" : prototypeSidebarTab === "parameters" ? "CAD parameters" : prototypeSidebarTab === "features" ? "Feature history" : prototypeSidebarTab === "cad_export" ? "CAD export" : prototypeSidebarTab === "regions" ? "Functional regions" : prototypeSidebarTab === "view" ? "View controls" : prototypeSidebarTab === "history" ? "Project history" : "Account"}
              onClose={() => setSidebarOpen(false)}
            />
            <div className="workspace-drawer-scroll">
              {prototypeSidebarTab === "assembly" ? (
                <div className="prototype-workspace-list">
                  <PrototypeOverviewPanel prototype={virtualPrototype} />
                  <span className="workspace-panel-eyebrow">PHYSICAL PARTS</span>
                  {(virtualPrototype.parts || []).map((part) => (
                    <button key={part.id} type="button" className={prototypeViewState.selectedPartId === part.id ? "active" : ""} onClick={() => setPrototypeViewState((current) => ({ ...current, selectedPartId: part.id }))}>
                      <Box size={15} /><span><strong>{part.name}</strong><small>{part.category} · {part.placement_mode || "estimated"}</small></span>
                    </button>
                  ))}
                  {!virtualPrototype.parts?.length ? <div className="prototype-sidebar-empty"><Box size={20} /><strong>No prototype yet</strong><p>Use Convert in Architecture or open the Virtual Prototype Agent.</p></div> : null}
                </div>
              ) : prototypeSidebarTab === "inspector" ? (
                <PrototypeInspector
                  item={selectedPrototypeItem}
                  onLocateArchitecture={(item) => {
                    setSidebarOpen(false);
                    setViewMode("architecture");
                    const nodeId = item?.source_node_ids?.[0];
                    const componentId = item?.source_component_ids?.[0];
                    if (nodeId && systemMapAvailable) {
                      setArchitectureViewMode("system_map");
                      setSelectedSystemMapNodeId(nodeId);
                      setSelectedSystemMapRelationshipId(null);
                    } else if (componentId) {
                      setArchitectureViewMode("electrical_detail");
                      focusGraphTarget({ subjectId: componentId, subjectType: "component" });
                    }
                  }}
                  onLocateSchematic={(componentId) => {
                    setSidebarOpen(false);
                    setViewMode("connections");
                    setSchematicFocusRequest({ id: `prototype_schematic_${Date.now()}`, partId: componentId, subjectId: componentId });
                  }}
                  onResetPlacement={(partId) => setPrototypeViewState((current) => {
                    const placementOverrides = { ...(current.placementOverrides || {}) };
                    delete placementOverrides[partId];
                    return { ...current, placementOverrides };
                  })}
                />
              ) : ["parameters", "features", "cad_export"].includes(prototypeSidebarTab) ? (
                <CadWorkspacePanel
                  mode={prototypeSidebarTab === "cad_export" ? "export" : prototypeSidebarTab}
                  architecture={currentArchitectureForAudit()}
                  prototype={virtualPrototype}
                  selectedPartId={prototypeViewState.selectedPartId}
                  onSelectPart={(partId) => setPrototypeViewState((current) => ({ ...current, selectedPartId: partId }))}
                  onPrototypeChange={applyGeneratedVirtualPrototype}
                />
              ) : prototypeSidebarTab === "regions" ? (
                <div className="prototype-workspace-list">
                  <span className="workspace-panel-eyebrow">FUNCTIONAL REGIONS</span>
                  {(virtualPrototype.functional_regions || []).map((region) => (
                    <button key={region.id} type="button" className={prototypeViewState.selectedPartId === region.id ? "active" : ""} onClick={() => setPrototypeViewState((current) => ({ ...current, selectedPartId: region.id, showRegions: true }))}>
                      <ScanLine size={15} /><span><strong>{region.label}</strong><small>{region.description || "Architecture-linked working region"}</small></span>
                    </button>
                  ))}
                  {!virtualPrototype.functional_regions?.length ? <div className="prototype-sidebar-empty"><ScanLine size={20} /><strong>No functional regions</strong><p>The agent can add payload, sensing, airflow, movement, or service-access regions.</p></div> : null}
                </div>
              ) : prototypeSidebarTab === "view" ? (
                <div className="prototype-view-drawer">
                  <button type="button" onClick={() => setPrototypeViewCommand({ id: Date.now(), type: "fit" })}><Maximize2 size={16} /> Fit assembly</button>
                  <button type="button" onClick={() => setPrototypeViewCommand({ id: Date.now(), type: "reset" })}><RotateCcw size={16} /> Reset camera</button>
                  <button type="button" className={prototypeViewState.camera?.projection === "orthographic" ? "active" : ""} onClick={() => setPrototypeViewState((current) => ({ ...current, camera: { ...(current.camera || {}), projection: current.camera?.projection === "orthographic" ? "perspective" : "orthographic" } }))}><Focus size={16} /> Projection</button>
                  <button type="button" className={prototypeViewState.showGrid ? "active" : ""} onClick={() => setPrototypeViewState((current) => ({ ...current, showGrid: !current.showGrid }))}><Grid3X3 size={16} /> Grid</button>
                  <button type="button" className={prototypeViewState.showLabels ? "active" : ""} onClick={() => setPrototypeViewState((current) => ({ ...current, showLabels: !current.showLabels }))}><Tag size={16} /> Labels</button>
                  <button type="button" className={prototypeViewState.showRegions ? "active" : ""} onClick={() => setPrototypeViewState((current) => ({ ...current, showRegions: !current.showRegions }))}><ScanLine size={16} /> Functional regions</button>
                  <button type="button" className={prototypeViewState.showAssemblyLinks ? "active" : ""} onClick={() => setPrototypeViewState((current) => ({ ...current, showAssemblyLinks: !current.showAssemblyLinks }))}><Network size={16} /> Assembly links</button>
                  <div className="prototype-control-guide"><strong>Viewport controls</strong><p>Left drag rotates. Right drag, middle drag, or Shift + drag pans. Wheel zooms. Double-click focuses a part; double-click empty space fits the assembly.</p></div>
                </div>
              ) : prototypeSidebarTab === "history" ? (
                <WorkspaceHistoryPanel
                  filteredWorkspaces={filteredWorkspaces}
                  workspaceSummaries={workspaceSummaries}
                  activeWorkspaceId={activeWorkspaceId}
                  workspaceSearch={workspaceSearch}
                  setWorkspaceSearch={setWorkspaceSearch}
                  onOpen={(workspaceId) => openWorkspace(workspaceId, "virtual_prototype")}
                  onCreate={createNewArchitectureWorkspace}
                  onRename={setPendingWorkspaceRenameId}
                  onDelete={setPendingWorkspaceDeleteId}
                  onDelink={setPendingWorkspaceDelinkId}
                />
              ) : <WorkspaceAccountPanel projectCount={workspaces.length} />}
            </div>
          </div>
          <div className="sidebar-horizontal-resizer" role="separator" aria-orientation="vertical" aria-label="Resize Virtual Prototype menu" onPointerDown={startSidebarResize} />
        </aside>
      ) : null}

      <main
        ref={viewportRef}
        className={`viewport ${viewMode === "architecture" && architectureViewMode === "electrical_detail" && showGrid ? "grid" : ""} ${viewMode === "architecture" && architectureViewMode === "system_map" ? "system-map-viewport" : ""} ${viewMode === "chat" ? "chat-viewport" : ""} ${lifecycleViews.includes(viewMode) ? "unified-lifecycle-viewport" : ""}`}
        style={viewMode === "architecture" && architectureViewMode === "electrical_detail" && showGrid ? gridStyle : undefined}
        onPointerDown={viewMode === "architecture" && architectureViewMode === "electrical_detail" ? handleViewportPointerDown : undefined}
        onPointerMove={viewMode === "architecture" && architectureViewMode === "electrical_detail" ? handlePointerMove : undefined}
        onPointerUp={viewMode === "architecture" && architectureViewMode === "electrical_detail" ? endDrag : undefined}
        onPointerCancel={viewMode === "architecture" && architectureViewMode === "electrical_detail" ? endDrag : undefined}
        onContextMenu={viewMode === "architecture" && architectureViewMode === "electrical_detail" ? handleViewportContextMenu : undefined}
      >
        <MaverickChat
          active={viewMode === "chat"}
          currentSection={viewMode}
          onSectionChange={handleWorkspaceSectionChange}
          onConversationStateChange={setChatConversationStarted}
          onConvertToArchitecture={convertIdeaToArchitecture}
          workspaceSummaries={workspaceSummaries}
          requestedConversationId={requestedChatConversationId}
          onOpenWorkspace={openWorkspace}
          onConversationSelected={handleConversationSelected}
          onConversationDeleted={handleConversationDeleted}
          onConversationDelinked={handleConversationDelinked}
          onConversationRenamed={handleConversationRenamed}
          onConversationLibraryChange={setConversationLibrary}
          workspaceLinkEvent={workspaceLinkEvent}
          projectContext={unifiedProjectContext}
          onApplySystemPatch={applySystemPatchResult}
          onOpenProjectSection={openUnifiedDestination}
          onProjectWorkflowStateChange={handleChatWorkflowStateChange}
          initialProjectWorkflowState={activeWorkspace?.changeWorkflow || chatWorkflowState}
          onRequirementsExtracted={handleChatRequirementsExtracted}
          workflowActionRequest={chatWorkflowAction}
        />

        {lifecycleViews.includes(viewMode) ? (
          viewMode === "project_library" ? (
            <ProjectLibraryWorkspace
              workspaces={workspaces}
              activeWorkspaceId={activeWorkspaceId}
              conversations={conversationLibrary}
              onOpenProject={(workspaceId) => openWorkspace(workspaceId, "overview")}
              onOpenConversation={openLibraryConversation}
              onCreateProject={createNewUnifiedProject}
              onRenameProject={setPendingWorkspaceRenameId}
              onDeleteProject={setPendingWorkspaceDeleteId}
              onDelinkProject={setPendingWorkspaceDelinkId}
              onDeleteConversation={setPendingLibraryConversationDeleteId}
              onSaveProject={saveCurrentProjectNow}
              saveStatus={projectSaveStatus}
            />
          ) : viewMode === "bom" ? (
            <StandaloneBomWorkspace
              materials={materials}
              bomSections={bomSections}
              assumptions={assumptions}
              safetyNotes={safetyNotes}
              onFocusGraphTarget={(target) => {
                openUnifiedDestination("system_map");
                requestAnimationFrame(() => focusGraphTarget(target));
              }}
              onOpenSystemMap={() => openUnifiedDestination("system_map")}
              onOpenChanges={() => openUnifiedDestination("changes")}
            />
          ) : viewMode === "build_plan" ? (
            <StandaloneBuildPlanWorkspace
              steps={workflowSteps}
              activeStep={workflowStep}
              onStepChange={setWorkflowStep}
              onOpenSystemMap={() => openUnifiedDestination("system_map")}
              onOpenChanges={() => openUnifiedDestination("changes")}
              architecture={currentArchitectureForAudit()}
              materials={materials}
              safetyNotes={safetyNotes}
            />
          ) : (
            <UnifiedProjectWorkspace
              view={viewMode}
              projectContext={unifiedProjectContext}
              latestChange={chatWorkflowState.lastSystemPatchResult}
              workflowState={chatWorkflowState}
              onOpenDestination={openUnifiedDestination}
              onOpenAssistant={() => setViewMode("chat")}
              onCreateProject={createNewUnifiedProject}
              onStartChange={launchProjectChange}
              onChangeRequirement={(requirement) => launchProjectChange(requirement, "change")}
              onWorkflowAction={runChatWorkflowAction}
              onSynchronizeArtifact={synchronizeDerivedArtifact}
              onResolvePropagation={resolvePropagationNode}
              resolvingPropagationNode={resolvingPropagationNode}
              synchronizingArtifact={
                prototypePrompting
                  ? "virtual_prototype"
                  : schematicPrompting
                    ? "schematic"
                    : softwareWorkspaceGenerating
                      ? "software_workspace"
                      : ""
              }
              onProjectAction={(action) => {
                if (!activeWorkspaceId) return;
                if (action === "rename") setPendingWorkspaceRenameId(activeWorkspaceId);
                if (action === "delink") setPendingWorkspaceDelinkId(activeWorkspaceId);
                if (action === "delete") setPendingWorkspaceDeleteId(activeWorkspaceId);
              }}
            />
          )
        ) : viewMode === "architecture" ? (
          architectureViewMode === "system_map" && systemMapAvailable ? (
            <ArchitectureLanes
              systemMap={architectureSystemMap || systemMap}
              systemModel={canonicalSystemModel}
              architecture={architectureModel}
              projectTitle={architectureTitle || activeWorkspace?.title}
              revision={architectureRevision}
              selectedNodeId={selectedSystemMapNodeId}
              selectedRelationshipId={selectedSystemMapRelationshipId}
              onSelectNode={(node) => {
                setSelectedSystemMapNodeId(node?.id || null);
                setSelectedSystemMapRelationshipId(null);
                setSelectedId(null);
                setSelectedEdge(null);
              }}
              onSelectRelationship={(relationship) => {
                setSelectedSystemMapRelationshipId(relationship?.id || null);
                setSelectedSystemMapNodeId(null);
                setSelectedId(null);
                setSelectedEdge(null);
              }}
              onViewElectrical={viewSystemMapNodeInElectricalDetail}
              onOpenDestination={openUnifiedDestination}
              onToggleAssistant={() => setAssistantOpen((open) => !open)}
              assistantOpen={assistantOpen}
              assistantInset={assistantOpen ? assistantPanelWidth : 0}
            />
          ) : (
          <>
            <div
              className="architecture-world"
              style={{
                transform: `translate(${offset.x}px, ${offset.y}px) scale(${zoom})`,
              }}
            >
              {showGrid && <div className="architecture-grid-plane" />}

              {architectureTitle && showSystemDiagram ? <div className="arch-diagram-title">{architectureTitle}</div> : null}

              <WireLayer
                nodes={visibleNodes}
                edges={visibleEdges}
                highlightedNodeIds={renderedHighlightIds}
                showAllWiresActive={isMacroView}
                detailMode={semanticDetailMode}
                showLabels={showConnectionLabels}
                selectedEdgeId={selectedEdge?.id}
                onSelectEdge={(edgeInfo) => {
                  setSelectedEdge(edgeInfo);
                  setSelectedId(null);
                }}
              />

              {visibleNodes.map((node) => (
                <HardwareNode
                  key={node.id}
                  node={node}
                  selected={node.id === selectedId}
                  highlighted={renderedHighlightIds.has(node.id)}
                  detailMode={semanticDetailMode}
                  onPointerDown={handleNodePointerDown}
                  onSelect={(id) => {
                    setSelectedId(id);
                    setSelectedEdge(null);
                  }}
                />
              ))}
            </div>

            {architectureViewMode === "electrical_detail" ? (
              <EdgeLegend
                edges={visibleEdges}
                collapsed={legendCollapsed}
                onToggle={() => setLegendCollapsed((collapsed) => !collapsed)}
              />
            ) : null}

            <div
              className={`hud architecture-controls ${architectureControlsCollapsed ? "is-collapsed" : ""}`}
              onPointerDown={(event) => event.stopPropagation()}
            >
              <button
                type="button"
                className="architecture-controls-collapse"
                onClick={() => setArchitectureControlsCollapsed((collapsed) => !collapsed)}
                aria-label={architectureControlsCollapsed ? "Expand architecture controls" : "Condense architecture controls"}
                title={architectureControlsCollapsed ? "Expand controls" : "Condense controls"}
              >
                <SlidersHorizontal size={15} />
              </button>
              <span className="architecture-detail-mode">{(zoom * 100).toFixed(0)}%</span>
              {!architectureControlsCollapsed ? (
                <>
                  <span className="architecture-controls-divider" />
                  <button type="button" onClick={() => zoomFromCenter(0.82)} aria-label="Zoom out" title="Zoom out">
                    <ZoomOut size={15} />
                  </button>
                  <button type="button" onClick={() => zoomFromCenter(1.22)} aria-label="Zoom in" title="Zoom in">
                    <ZoomIn size={15} />
                  </button>
                  <button type="button" onClick={fitCurrentArchitectureView} aria-label="Fit architecture to view" title="Fit to view">Fit</button>
                  <button type="button" onClick={resetArchitectureLayout} aria-label="Reset deterministic layout" title="Reset layout">
                    <RotateCcw size={15} />
                  </button>
                  {architectureViewMode === "electrical_detail" ? (
                    <>
                      <button type="button" className={showConnectionLabels ? "active" : ""} onClick={() => setShowConnectionLabels((shown) => !shown)} aria-pressed={showConnectionLabels} title="Toggle connection labels">Labels</button>
                      <button type="button" className={showSupportItems ? "active" : ""} onClick={() => setShowSupportItems((shown) => !shown)} aria-pressed={showSupportItems} title="Toggle support and tooling nodes">Support</button>
                    </>
                  ) : null}
                </>
              ) : null}
            </div>

            {architectureViewMode === "electrical_detail" ? (
              <WireInspector
                selectedEdge={selectedEdge}
                onClose={() => setSelectedEdge(null)}
              />
            ) : null}

            {architectureViewMode === "electrical_detail" && contextMenu && (
              <div
                className="context-menu"
                style={{ left: contextMenu.x, top: contextMenu.y }}
                onPointerDown={(e) => e.stopPropagation()}
              >
                <button type="button" onClick={openCreateDialog}>
                  <Plus size={16} />
                  Create component
                </button>
              </div>
            )}

            {createDialogOpen && (
              <div
                className="create-dialog-backdrop"
                onPointerDown={(e) => {
                  if (e.target === e.currentTarget) setCreateDialogOpen(false);
                }}
              >
                <form className="create-dialog" onSubmit={submitCreateNode} onPointerDown={(e) => e.stopPropagation()}>
                  <div className="create-dialog-header">
                    <h2>Create component</h2>
                    <button
                      type="button"
                      className="create-dialog-close"
                      aria-label="Close"
                      onClick={() => setCreateDialogOpen(false)}
                    >
                      <X size={18} />
                    </button>
                  </div>

                  <label htmlFor="create-label">Name</label>
                  <input
                    id="create-label"
                    autoFocus
                    placeholder="e.g. Arduino Nano"
                    value={createForm.label}
                    onChange={(e) => setCreateForm((form) => ({ ...form, label: e.target.value }))}
                  />

                  <label htmlFor="create-type">Type</label>
                  <select
                    id="create-type"
                    value={createForm.type}
                    onChange={(e) => setCreateForm((form) => ({ ...form, type: e.target.value }))}
                  >
                    {NODE_TYPES.map((type) => (
                      <option key={type} value={type}>
                        {type}
                      </option>
                    ))}
                  </select>

                  <label htmlFor="create-pins">Connections</label>
                  <textarea
                    id="create-pins"
                    rows={4}
                    placeholder="Comma or line separated, e.g. 5V, GND, SDA, SCL"
                    value={createForm.pinsText}
                    onChange={(e) => setCreateForm((form) => ({ ...form, pinsText: e.target.value }))}
                  />

                  <div className="create-dialog-actions">
                    <button type="button" className="secondary" onClick={() => setCreateDialogOpen(false)}>
                      Cancel
                    </button>
                    <button type="submit" disabled={!createForm.label.trim()}>
                      <Plus size={16} />
                      Create
                    </button>
                  </div>
                </form>
              </div>
            )}
          </>
          )
        ) : viewMode === "connections" ? (
          (hasGeneratedSchematic || schematicPrompting || connectionWorkspaceState?.manualWorkspaceOpen) ? (
            <ArduinoNanoPage
              key={`${activeWorkspaceId || "unlinked-schematic"}:${connectionWorkspaceState?.generationCommitId || "steady"}`}
              connectionData={connectionData}
              uploadedPdf={uploadedPdf}
              workspaceKey={activeWorkspaceId || "unlinked-schematic"}
              externalStateRevision={schematicExternalStateRevision(connectionWorkspaceState)}
              initialState={connectionWorkspaceState}
              onStateChange={handleConnectionWorkspaceChange}
              onHydratedState={handleSchematicHydrated}
              showLegacyCore={false}
              generationActive={schematicPrompting}
              generationState={schematicGenerationState}
              title={schematicTitle || activeWorkspace?.title || ""}
              focusRequest={schematicFocusRequest}
              assistantInset={assistantOpen ? assistantPanelWidth : 0}
              netEditorActive={sidebarOpen && schematicSidebarTab === "nets"}
              onNetInspectorChange={setSchematicNetInspector}
              onNetControllerReady={(controller) => { schematicNetControllerRef.current = controller; }}
            />
          ) : (
            <ArtifactGenerationGate
              kind="schematic"
              prerequisiteReady={schematicConversionReady}
              draftMode={schematicConversionReady && !architectureArtifactReady}
              blockerCount={architectureBlockerCount}
              generating={schematicPrompting}
              projectTitle={architectureTitle || activeWorkspace?.title || "this project"}
              onGenerate={createSchematicFromCurrentArchitecture}
              onGenerateDraft={createDraftSchematicFromCurrentArchitecture}
              onCreateManual={createManualSchematicWorkspace}
              onOpenPrerequisite={() => openUnifiedDestination("system_design")}
            />
          )
        ) : viewMode === "virtual_prototype" ? (
          (virtualPrototype?.parts?.length || prototypePrompting) ? (
            <VirtualPrototype
              architecture={prototypeArchitecture}
              prototype={virtualPrototype}
              generationActive={prototypePrompting}
              viewState={prototypeViewState}
              onViewStateChange={setPrototypeViewState}
              command={prototypeViewCommand}
              onLocateArchitecture={(item) => {
                setViewMode("architecture");
                const nodeId = item?.source_node_ids?.[0];
                const componentId = item?.source_component_ids?.[0];
                if (nodeId && systemMapAvailable) {
                  setArchitectureViewMode("system_map");
                  setSelectedSystemMapNodeId(nodeId);
                  setSelectedSystemMapRelationshipId(null);
                } else if (componentId) {
                  setArchitectureViewMode("electrical_detail");
                  focusGraphTarget({ subjectId: componentId, subjectType: "component" });
                }
              }}
              onLocateSchematic={(componentId) => {
                setViewMode("connections");
                setSchematicFocusRequest({ id: `prototype_schematic_${Date.now()}`, partId: componentId, subjectId: componentId });
              }}
            />
          ) : (
            <ArtifactGenerationGate
              kind="physical"
              prerequisiteReady={architectureDraftReady}
              draftMode={architectureDraftReady && !architectureArtifactReady}
              blockerCount={architectureBlockerCount}
              projectTitle={architectureTitle || activeWorkspace?.title || "this project"}
              onGenerate={() => queueVirtualPrototypeGeneration({ replaceExisting: false })}
              onGenerateDraft={() => queueVirtualPrototypeGeneration({
                replaceExisting: false,
                allowWorkingArchitecture: true,
                userConfirmedBlockerOverride: true,
              })}
              onOpenPrerequisite={() => openUnifiedDestination("system_design")}
            />
          )
        ) : viewMode === "software_workspace" ? (
          softwareWorkspaceHasContent(softwareWorkspaceState) ? (
            <SoftwareWorkspace
              architecture={currentArchitectureForAudit()}
              workspace={softwareWorkspaceState}
              generating={softwareWorkspaceGenerating}
              generationError={softwareWorkspaceError}
              onWorkspaceChange={persistSoftwareWorkspaceState}
              onGenerate={queueSoftwareWorkspaceGeneration}
              currentSection={viewMode}
              onSectionChange={handleWorkspaceSectionChange}
              onBackToLifecycle={() => openUnifiedDestination("overview")}
            />
          ) : (
            <ArtifactGenerationGate
              kind="software"
              prerequisiteReady={architectureDraftReady}
              draftMode={architectureDraftReady && !architectureArtifactReady}
              blockerCount={architectureBlockerCount}
              generating={softwareWorkspaceGenerating}
              error={softwareWorkspaceError}
              projectTitle={architectureTitle || activeWorkspace?.title || "this project"}
              onGenerate={() => queueSoftwareWorkspaceGeneration({
                replaceExisting: false,
                prompt: buildCanonicalSoftwareGenerationRequest(currentArchitectureForAudit()),
              })}
              onGenerateDraft={() => queueSoftwareWorkspaceGeneration({
                replaceExisting: false,
                prompt: buildCanonicalSoftwareGenerationRequest(currentArchitectureForAudit()),
                allowWorkingArchitecture: true,
                userConfirmedBlockerOverride: true,
              })}
              onOpenPrerequisite={() => openUnifiedDestination("system_design")}
            />
          )
        ) : null}
      </main>

      {/* Keep architecture and schematic assistants mounted independently. Hiding one must not
          abort its in-flight request when the user moves between Maverick sections. */}
      <ArchitectureAssistant
        open={assistantOpen}
        onToggle={() => setAssistantOpen((open) => !open)}
        nodes={nodes}
        edges={edges}
        onApplyArchitecture={applyArchitecture}
        architectureModel={architectureModel}
        architectureRevision={architectureRevision}
        systemArtifacts={{
          schematic: downstreamSchematicState && schematicStateHasGeneratedContent(downstreamSchematicState)
            ? serializeSchematicState(stripFileReferences(downstreamSchematicState))
            : null,
          working_schematic_candidate: connectionWorkspaceState?.workingSchematicCandidate === true
            ? serializeSchematicState(stripFileReferences(connectionWorkspaceState))
            : null,
          virtual_prototype: virtualPrototypeState ? stripFileReferences(virtualPrototypeState) : null,
          software_workspace: softwareWorkspaceHasContent(softwareWorkspaceState)
            ? stripFileReferences(normalizeSoftwareWorkspace(softwareWorkspaceState))
            : null,
        }}
        onApplySystemPatch={applySystemPatchResult}
        onUndoSystemPatch={applySystemPatchResult}
        architectureValidationSummary={validationSummary}
        architectureAuditorState={auditorState}
        architectureAuditorBusy={auditorBusy}
        architectureAuditorProgress={auditorProgress}
        architectureAuditorElapsed={auditorChatElapsed}
        architectureAuditorActivityLabel={auditorActivityLabel}
        onRunArchitectureAudit={runArchitectureAudit}
        onResolveArchitectureIssues={resolveAllSafeIssues}
        onRecoverArchitecture={recoverArchitectureManually}
        onProposeArchitectureIssue={proposeAuditorOperation}
        onApplyArchitectureAuditProposal={applyArchitectureAuditorChatProposal}
        onDismissArchitectureAuditProposal={() => setAuditorState((current) => normalizeAuditorState({ ...normalizeAuditorState(current), pendingProposal: null, pendingDecision: null, recoveryReplanRequired: false }))}
        onOpenArchitectureIssues={() => { setArchitectureSidebarTab("blockers"); setSidebarOpen(true); }}
        onSendArchitectureAuditChat={sendArchitectureAuditorMessage}
        workspaceId={activeWorkspaceId || "unlinked-architecture"}
        hasSchematic={schematicStateHasGeneratedContent(connectionWorkspaceState)}
        canCreateSchematic={nodes.length > 0}
        schematicState={connectionWorkspaceState}
        onPromptingChange={handlePromptingArchitectureChange}
        workflowSteps={workflowSteps}
        workflowStep={workflowStep}
        onWorkflowStepChange={setWorkflowStep}
        visible={viewMode === "architecture"}
        queuedPrompt={queuedArchitecturePrompt}
        sessionKey={`${activeWorkspaceId || "unlinked"}:architecture`}
        initialMessages={architectureAssistantMessages}
        onMessagesChange={handleArchitectureAssistantMessagesChange}
        mode={architectureAssistantMode}
        onModeChange={setArchitectureAssistantMode}
        workspaceSection="architecture"
        width={assistantPanelWidth}
        onWidthChange={setAssistantPanelWidth}
        showToggle={!(architectureViewMode === "system_map" && systemMapAvailable)}
        onQueuedPromptConsumed={(queuedId) => {
          setQueuedArchitecturePrompt((current) =>
            current?.id === queuedId ? null : current
          );
        }}
      />

      <ArchitectureAssistant
        open={assistantOpen}
        onToggle={() => setAssistantOpen((open) => !open)}
        nodes={nodes}
        edges={edges}
        onApplyGeneratedSchematic={applyGeneratedSchematicPlan}
        onApplyWorkingSchematicCandidate={applyWorkingSchematicCandidate}
        onApplySchematicPatch={applySchematicPatch}
        onUndoSchematicPatch={undoSchematicPatch}
        onHighlightSchematicPatch={highlightSchematicPatch}
        schematicPatchHistory={schematicPatchHistory}
        schematicRevision={Number(connectionWorkspaceState?.schematicRevision || 1)}
        architectureSourceRevision={Number(
          connectionWorkspaceState?.architectureSourceRevision || schematicSourceRevision || 0
        )}
        schematicValidationSummary={schematicValidationSummary}
        schematicGenerationState={schematicGenerationState}
        schematicEvidence={schematicEvidence}
        schematicAuditorState={schematicAuditorState}
        schematicAuditorBusy={schematicAuditorBusy}
        schematicAuditorProgress={schematicAuditorProgress}
        schematicAuditorElapsed={schematicAuditorElapsed}
        schematicAuditorActivityLabel={schematicAuditorActivityLabel}
        onRunSchematicAudit={runSchematicAudit}
        onResolveSafeSchematicIssues={resolveAllSafeSchematicIssues}
        onVerifySchematic={runVerifiedSchematicReview}
        schematicVerifyBusy={["queued", "running", "reviewing", "chatting"].includes(schematicEvidence?.status)}
        schematicVerifyElapsed={schematicReviewElapsed}
        onApplySchematicEvidenceProposal={applyPendingSchematicProposal}
        onDismissSchematicEvidenceProposal={dismissPendingSchematicProposal}
        onUndoSchematicEvidenceProposal={undoPendingSchematicProposal}
        onOpenSchematicIssues={() => {
          setSchematicSidebarTab("blockers");
          setSidebarOpen(true);
        }}
        workspaceId={activeWorkspaceId || "unlinked-schematic"}
        onCreateSchematic={createSchematicFromCurrentArchitecture}
        hasSchematic={schematicStateHasGeneratedContent(connectionWorkspaceState)}
        canCreateSchematic={nodes.length > 0}
        schematicState={connectionWorkspaceState}
        onPromptingChange={setSchematicPrompting}
        architectureModel={currentArchitectureForAudit()}
        architectureRevision={architectureRevision}
        workflowSteps={workflowSteps}
        workflowStep={workflowStep}
        onWorkflowStepChange={setWorkflowStep}
        visible={viewMode === "connections"}
        queuedPrompt={queuedSchematicPrompt}
        onQueuedPromptConsumed={(queuedId) => {
          setQueuedSchematicPrompt((current) => current?.id === queuedId ? null : current);
        }}
        sessionKey={`${activeWorkspaceId || "unlinked"}:schematic`}
        initialMessages={schematicAssistantMessages}
        onMessagesChange={handleSchematicAssistantMessagesChange}
        mode={schematicAssistantMode}
        onModeChange={setSchematicAssistantMode}
        workspaceSection="schematic"
        width={assistantPanelWidth}
        onWidthChange={setAssistantPanelWidth}
      />

      <VirtualPrototypeAssistant
        visible={viewMode === "virtual_prototype"}
        open={assistantOpen}
        onToggle={() => setAssistantOpen((open) => !open)}
        width={assistantPanelWidth}
        onWidthChange={setAssistantPanelWidth}
        architecture={currentArchitectureForAudit()}
        prototype={virtualPrototype}
        mode={prototypeAssistantMode}
        onModeChange={setPrototypeAssistantMode}
        queuedPrompt={queuedPrototypePrompt}
        onQueuedPromptConsumed={(queuedId) => setQueuedPrototypePrompt((current) => current?.id === queuedId ? null : current)}
        initialMessages={prototypeAssistantMessages}
        onMessagesChange={setPrototypeAssistantMessages}
        onApplyPrototype={applyGeneratedVirtualPrototype}
        onPromptingChange={setPrototypePrompting}
        onArchitectureChangeProposal={(proposal) => {
          if (!proposal || !Object.keys(proposal).length) return;
          setViewMode("architecture");
          setArchitectureSidebarTab("auditor");
          setSidebarOpen(true);
          setAssistantOpen(true);
          setArchitectureAssistantMode("agent");
          setQueuedArchitecturePrompt({
            id: `cad-architecture-proposal-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
            mode: "agent",
            action: "review_cad_architecture_change",
            prompt: [
              "A CAD review discovered a fundamental architecture change. Do not apply it silently.",
              "Use the Architecture Auditor to validate the proposal, show requirement/cost/downstream impact, and request explicit user approval before applying a typed architecture patch.",
              JSON.stringify(proposal),
            ].join("\n\n"),
          });
        }}
      />

      <ConfirmDialog
        open={Boolean(pendingLibraryConversationDeleteId)}
        title={`Delete “${
          conversationLibrary.find((conversation) => conversation.id === pendingLibraryConversationDeleteId)?.title || "this conversation"
        }”?`}
        description="This draft conversation will be permanently removed from the project library."
        confirmLabel="Delete conversation"
        onCancel={() => setPendingLibraryConversationDeleteId(null)}
        onConfirm={confirmDeleteLibraryConversation}
      />

      <ConfirmDialog
        open={Boolean(pendingWorkspaceDeleteId)}
        title={`Delete “${
          workspaces.find((workspace) => workspace.id === pendingWorkspaceDeleteId)?.title || "this project"
        }”?`}
        description="The project, its linked engineering artifacts, and its linked chat will be permanently removed."
        confirmLabel="Delete project"
        onCancel={() => setPendingWorkspaceDeleteId(null)}
        onConfirm={confirmDeleteWorkspace}
      />

      <ConfirmDialog
        open={Boolean(pendingWorkspaceDelinkId)}
        title="Delink this project?"
        description="The architecture and chat will remain saved, but they will become separate projects and will no longer open together."
        confirmLabel="Delink project"
        destructive={false}
        onConfirm={confirmDelinkWorkspace}
        onCancel={() => setPendingWorkspaceDelinkId(null)}
      />

      <TextInputDialog
        open={Boolean(pendingWorkspaceRenameId)}
        title="Rename project"
        description="Linked chat, architecture, and schematic histories will use the same name."
        initialValue={
          workspaces.find((workspace) => workspace.id === pendingWorkspaceRenameId)?.title || ""
        }
        onConfirm={renameWorkspace}
        onCancel={() => setPendingWorkspaceRenameId(null)}
      />
    </div>
  );
}

export default App;
