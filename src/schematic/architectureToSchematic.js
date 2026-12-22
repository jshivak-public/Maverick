import { GRID_SIZE, snapToGrid } from "./constants.js";
import { getIcGeometry, getPlacedPartY } from "./geometry.js";
import { orthogonalSegmentIntersectsRect, routeDirectNetLabelStub } from "./orthogonalRouter.js";
import { lockedPartPositionMap, restoreLockedPartPositions } from "./editorState.js";
import { connectionDisplayGroup } from "./connectionDisplay.js";

const EXCLUDED_TYPES = new Set([
  "mechanical structure",
  "mechanical load",
  "tool",
  "support",
  "safety support",
  "external tool",
]);

const NON_ELECTRICAL_KINDS = new Set(["mechanical", "structural"]);
export const normalizeSchematicToken = (value) =>
  String(value || "")
    .trim()
    .toLowerCase()
    .replace(/([a-z])([A-Z])/g, "$1_$2")
    .replace(/[^a-z0-9+.-]+/g, "_")
    .replace(/^_+|_+$/g, "");

export function schematicExternalStateRevision(state) {
  const safeState = state && typeof state === "object" ? state : {};
  return [
    Number(safeState.generatedAt) || 0,
    Number(safeState.supportGeneratedAt) || 0,
    Number(safeState.schemaVersion) || 0,
    Number(safeState.layoutEngineVersion) || 0,
    Number(safeState.schematicRevision) || 0,
  ].join(":");
}

const asArray = (value) => {
  if (Array.isArray(value)) return value;
  if (value === undefined || value === null || value === "") return [];
  return [value];
};

const cleanLabel = (value) => String(value || "").replace(/\s+/g, " ").trim();

function nodeText(node) {
  return [node?.id, node?.label, node?.name, node?.type, node?.layer, node?.role]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

function edgeText(edge) {
  return [
    edge?.id,
    edge?.label,
    edge?.short_label,
    edge?.interface,
    edge?.wire,
    edge?.kind,
    edge?.wire_kind,
    edge?.description,
    edge?.from_pin,
    edge?.to_pin,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

function isNonConductiveRelationship(edge) {
  if (edge?.nonConductiveRelationship || edge?.nonConductive || edge?.wirelessLink) return true;
  return /\b(wireless|radiated|over[- ]?the[- ]?air|air link|radio link)\b/i.test(edgeText(edge));
}

function isElectricalNode(node, connectedIds) {
  const id = String(node?.id || "");
  const type = String(node?.type || "").trim().toLowerCase();
  const layer = String(node?.layer || "").trim().toLowerCase();
  const sourceKind = String(node?.source_kind || node?.sourceKind || "").trim().toLowerCase();
  const aiElectricalSupport = sourceKind === "ai_support_network";
  if (!id || (node?.support_only === true && !aiElectricalSupport)) return false;
  if (EXCLUDED_TYPES.has(type)) return false;
  if (["mechanical", "structure"].includes(layer)) return false;
  // "support" is normally a mechanical/BOM-only lane, but AI-authored
  // decoupling, bulk-capacitance, protection, and pull networks are real
  // electrical parts and must remain in the schematic graph.
  if (layer === "support" && !aiElectricalSupport) return false;
  if (connectedIds.has(id)) return true;
  return asArray(node?.pins).length > 0;
}

function isElectricalEdge(edge) {
  const kind = String(edge?.kind || edge?.wire_kind || "").trim().toLowerCase();
  if (NON_ELECTRICAL_KINDS.has(kind)) return false;
  const text = edgeText(edge);
  if (/\b(mount|mounting|mechanical|structural|bracket|enclosure)\b/.test(text)) return false;
  return Boolean(edge?.from && edge?.to && edge.from !== edge.to);
}

function pinLabel(pin, fallback) {
  if (pin && typeof pin === "object") {
    return cleanLabel(pin.label || pin.name || pin.function || pin.number || fallback);
  }
  return cleanLabel(pin || fallback);
}

function edgePinValue(edge, side) {
  return side === "from"
    ? edge?.from_pin ?? edge?.fromPin ?? edge?.from_interface ?? edge?.fromInterface
    : edge?.to_pin ?? edge?.toPin ?? edge?.to_interface ?? edge?.toInterface;
}

function splitPowerPairPhrase(text) {
  const clean = cleanLabel(text);
  if (!clean) return [];

  const patterns = [
    /^(.*?)(?:\bpositive\b|\bpos\b|\+)\s*(?:and|&|\/)\s*(?:\bnegative\b|\bneg\b|-)$/i,
    /^(.*?)(?:\bnegative\b|\bneg\b|-)\s*(?:and|&|\/)\s*(?:\bpositive\b|\bpos\b|\+)$/i,
  ];

  for (const pattern of patterns) {
    const match = clean.match(pattern);
    if (!match) continue;
    const prefix = cleanLabel(match[1]).replace(/[-_/]+$/g, "").trim();
    const pairText = match[0].slice(match[1].length);
    const firstToken = pairText.split(/\s*(?:and|&|\/)\s*/i)[0].toLowerCase();
    const firstPositive = /positive|\bpos\b|\+/.test(firstToken);
    const positive = cleanLabel(`${prefix} positive`);
    const negative = cleanLabel(`${prefix} negative`);
    return firstPositive ? [positive, negative] : [negative, positive];
  }

  return [];
}

function splitSharedPrefixSlashList(text) {
  const clean = cleanLabel(text);
  if (!clean || /^USB[-/]?C$/i.test(clean)) return [];
  const match = clean.match(/^(.*?)([A-Za-z0-9+.-]+(?:\/[A-Za-z0-9+.-]+)+)$/);
  if (!match) return [];
  let prefix = match[1];
  let suffixes = match[2].split("/").map(cleanLabel).filter(Boolean);
  if (suffixes.length < 2 || suffixes.some((token) => token.length > 12)) return [];

  // Compact channel notation often carries the shared prefix only on the
  // first conductor: M1A/B/C, UART_TX/RX, CH1+/-. Repeat that prefix rather
  // than inventing generic B/C or RX pins shared by unrelated channels.
  if (!prefix) {
    const first = suffixes[0].match(/^(.*?)([A-Za-z]|[+-])$/);
    if (first && first[1] && suffixes.slice(1).every((token) => /^(?:[A-Za-z]|[+-])$/.test(token))) {
      prefix = first[1];
      suffixes = [first[2], ...suffixes.slice(1)];
    }
  }
  return suffixes.map((suffix) => cleanLabel(`${prefix}${suffix}`));
}

function commonPinPrefix(labels) {
  if (!labels.length) return "";
  const words = labels.map((label) => cleanLabel(label).split(/\s+/));
  const common = [];
  for (let index = 0; ; index += 1) {
    const candidate = words[0][index];
    if (!candidate || !words.every((tokens) => tokens[index]?.toLowerCase() === candidate.toLowerCase())) break;
    common.push(candidate);
  }
  return common.join(" ");
}

function expandAggregatePin(singlePin, counterpartPins) {
  const single = cleanLabel(singlePin);
  if (!single || counterpartPins.length < 2) return [];
  if (!/\b(phase|pair|bus|harness|channels?|outputs?|inputs?|pins?|pads?|conductors?|wires?|contacts?)\b/i.test(single)) {
    return [];
  }
  const commonPrefix = commonPinPrefix(counterpartPins);
  const suffixes = counterpartPins.map((label) => {
    const clean = cleanLabel(label);
    return commonPrefix && clean.toLowerCase().startsWith(commonPrefix.toLowerCase())
      ? cleanLabel(clean.slice(commonPrefix.length))
      : clean;
  });
  if (suffixes.some((suffix) => !suffix || suffix.length > 24)) return [];
  const base = cleanLabel(single.replace(/\b(pads?|pins?|wires?|conductors?|contacts?)\b\s*$/i, ""));
  return suffixes.map((suffix) => cleanLabel(`${base} ${suffix}`));
}

function splitPinList(value) {
  if (Array.isArray(value)) return value.flatMap(splitPinList);
  const text = cleanLabel(value);
  if (!text) return [];

  const powerPair = splitPowerPairPhrase(text);
  if (powerPair.length) return powerPair;

  // Split only on explicit conductor separators. Hyphenated ranges such as M1-M4
  // and protocol names such as USB-C remain intact.
  const pieces = text
    .split(/\s*(?:,|;|\n|\||\s\/\s)\s*/g)
    .map(cleanLabel)
    .filter(Boolean);

  if (pieces.length > 1) {
    return pieces.flatMap((piece) => {
      const pair = splitPowerPairPhrase(piece);
      return pair.length ? pair : [piece];
    });
  }

  // Compact and shared-prefix notation such as TX/RX, L+/L-, or
  // "phase A/B/C" is a conductor list.
  const sharedPrefixList = splitSharedPrefixSlashList(text);
  if (sharedPrefixList.length) return sharedPrefixList;

  return [text];
}

function edgeFallbackLabel(edge, index) {
  return cleanLabel(
    edge?.short_label || edge?.label || edge?.interface || edge?.wire || edge?.id || `NET_${index + 1}`,
  );
}

function expandEdgeConductors(edge, index) {
  const fromPins = splitPinList(edgePinValue(edge, "from"));
  const toPins = splitPinList(edgePinValue(edge, "to"));
  const fallback = edgeFallbackLabel(edge, index);
  const issues = [];

  if (fromPins.length > 1 || toPins.length > 1) {
    let resolvedFromPins = fromPins;
    let resolvedToPins = toPins;
    let inferredBundle = false;

    if (fromPins.length === 1 && toPins.length > 1) {
      const expanded = expandAggregatePin(fromPins[0], toPins);
      if (expanded.length === toPins.length) {
        resolvedFromPins = expanded;
        inferredBundle = true;
      }
    } else if (toPins.length === 1 && fromPins.length > 1) {
      const expanded = expandAggregatePin(toPins[0], fromPins);
      if (expanded.length === fromPins.length) {
        resolvedToPins = expanded;
        inferredBundle = true;
      }
    }

    if (resolvedFromPins.length === resolvedToPins.length) {
      if (inferredBundle) {
        issues.push({
          code: "CONVERSION.BUNDLE_PIN_ORDER_VERIFY",
          severity: "verification",
          subjectId: String(edge.id || `edge_${index + 1}`),
          subjectType: "connection",
          message: `Connection ${fallback} was expanded into ${resolvedFromPins.length} individual conductors from aggregate bundle notation. Confirm the exact physical pin order against the component documentation.`,
        });
      }
      return {
        conductors: resolvedFromPins.map((fromPin, conductorIndex) => ({
          ...edge,
          sourceEdgeId: String(edge.id || `edge_${index + 1}`),
          conductorIndex,
          conductorCount: resolvedFromPins.length,
          bundleExpansionInferred: inferredBundle,
          from_pin: fromPin,
          to_pin: resolvedToPins[conductorIndex],
          label: cleanLabel(edge.label || `${fallback} ${conductorIndex + 1}`),
        })),
        issues,
      };
    }

    issues.push({
      code: "CONVERSION.AMBIGUOUS_CONDUCTOR_BUNDLE",
      severity: "verification",
      subjectId: String(edge.id || `edge_${index + 1}`),
      subjectType: "connection",
      message: `Connection ${fallback} describes ${fromPins.length || 1} source conductor(s) and ${toPins.length || 1} destination conductor(s); it was kept as one aggregate connection for review.`,
    });
  }

  return {
    conductors: [{
      ...edge,
      sourceEdgeId: String(edge.id || `edge_${index + 1}`),
      conductorIndex: 0,
      conductorCount: 1,
      from_pin: fromPins[0] || cleanLabel(edgePinValue(edge, "from")) || `${fallback}_OUT`,
      to_pin: toPins[0] || cleanLabel(edgePinValue(edge, "to")) || `${fallback}_IN`,
    }],
    issues,
  };
}

function pinEntryAliasKeys(entry) {
  const original = entry?.original || {};
  return new Set([
    entry?.label,
    original.number,
    original.label,
    original.name,
    original.function,
    ...asArray(original.aliases),
    ...asArray(original.preferred_aliases),
  ].map(normalizeSchematicToken).filter(Boolean));
}

function pinEntryKey(entry) {
  const labelKey = normalizeSchematicToken(entry?.label);
  const number = cleanLabel(entry?.original?.number || entry?.number);
  if (entry?.original?.catalog_pin && number) return `${labelKey}::${number}`;
  return labelKey;
}

function dedupePinEntries(entries) {
  const byKey = new Map();
  entries.forEach((entry) => {
    const label = cleanLabel(entry?.label);
    if (!label) return;

    // Conductor-only entries do not carry catalog metadata. Merge them into the
    // one exact catalog pin whose aliases contain the requested endpoint label.
    if (!entry?.original?.catalog_pin) {
      const requested = normalizeSchematicToken(label);
      const catalogMatches = [...byKey.values()].filter((candidate) =>
        candidate?.original?.catalog_pin && pinEntryAliasKeys(candidate).has(requested)
      );
      const preferredMatches = catalogMatches.filter((candidate) =>
        asArray(candidate?.original?.preferred_aliases).map(normalizeSchematicToken).includes(requested)
      );
      const resolvedCatalogMatches = preferredMatches.length === 1 ? preferredMatches : catalogMatches;
      if (resolvedCatalogMatches.length === 1) {
        const current = resolvedCatalogMatches[0];
        current.incoming = (current.incoming || 0) + (entry.incoming || 0);
        current.outgoing = (current.outgoing || 0) + (entry.outgoing || 0);
        return;
      }
    }

    const key = pinEntryKey({ ...entry, label });
    if (!key) return;
    const current = byKey.get(key);
    if (!current) {
      byKey.set(key, { ...entry, label });
      return;
    }
    byKey.set(key, {
      ...current,
      incoming: (current.incoming || 0) + (entry.incoming || 0),
      outgoing: (current.outgoing || 0) + (entry.outgoing || 0),
      original: current.original || entry.original,
      electrical_type: current.electrical_type || entry.electrical_type,
      function: current.function || entry.function,
      display_side: current.display_side || entry.display_side,
    });
  });
  return [...byKey.values()];
}

function inferElectricalType(label, original = {}) {
  const explicit = cleanLabel(original.electrical_type || original.electricalType).toLowerCase();
  if (explicit) return explicit;
  const token = normalizeSchematicToken(label).toUpperCase();
  if (/GND|GROUND|RETURN|NEGATIVE|\bNEG\b|BATT-/.test(token)) return "ground";
  if (/VBAT|VBUS|VCC|VDD|VIN|POWER|SUPPLY|POSITIVE|\bPOS\b|BATT\+|(^|_)\d+(V|V\d)/.test(token)) return "power";
  if (/TX|OUT|OUTPUT/.test(token)) return "output";
  if (/RX|IN|INPUT/.test(token)) return "input";
  return "unspecified";
}

function isSourceLike(node) {
  const type = cleanLabel(node?.type || node?.category).toLowerCase();
  const role = cleanLabel(node?.role).toLowerCase();
  const identity = cleanLabel(`${node?.label || ""} ${node?.name || ""}`).toLowerCase();

  // Source classification is about the physical component itself.  A
  // controller with a "battery input" or a regulator that "powers" another
  // block is not an energy source merely because those words occur in its
  // description.
  if (/\b(controller|computer|processor|driver|regulator|converter|distribution|protection|fuse|switch|charger|communication|sensor|display|actuator)\b/.test(type)) {
    return false;
  }
  if (/^(?:power source|source|external source|energy source)$/.test(type)) return true;
  if (/\b(?:primary|main|external|portable) (?:power|energy) source\b/.test(role)) return true;
  return /\b(?:battery|battery pack|cell pack|power supply|bench supply|wall adapter|power bank|generator|solar panel)\b/.test(identity);
}

function nodeRankHint(node) {
  const text = nodeText(node);
  if (isSourceLike(node) || /external.*source|input connector/.test(text)) return 0;
  if (/connector|fuse|switch|protection|distribution|regulator|converter|charger/.test(text)) return 1;
  if (/controller|compute|processor|mcu|fpga/.test(text)) return 2;
  if (/driver|amplifier|transmitter|interface|communication/.test(text)) return 3;
  if (/display|speaker|motor|actuator|load|output/.test(text)) return 4;
  return 2;
}

function alignPowerChainNodePositions(nodes, edges, positions) {
  const nodeById = new Map(nodes.map((node) => [String(node.id), node]));
  const groups = new Map();
  edges.forEach((edge) => {
    const chainId = cleanLabel(edge?.powerChainId || edge?.power_chain_id);
    const chainIndex = Number(edge?.powerChainIndex ?? edge?.power_chain_index);
    if (!chainId || !Number.isFinite(chainIndex) || chainIndex < 0) return;
    if (!groups.has(chainId)) groups.set(chainId, []);
    groups.get(chainId).push({ edge, chainIndex });
  });

  groups.forEach((records) => {
    records.sort((a, b) => a.chainIndex - b.chainIndex);
    const sequence = [];
    records.forEach(({ edge }, index) => {
      const fromId = String(edge.from || "");
      const toId = String(edge.to || "");
      if (!fromId || !toId) return;
      if (!sequence.length) sequence.push(fromId);
      if (sequence[sequence.length - 1] === fromId) sequence.push(toId);
      else if (!sequence.includes(toId)) sequence.push(toId);
      if (index === 0 && !sequence.includes(fromId)) sequence.unshift(fromId);
    });
    const partIds = sequence.filter((id) => nodeById.has(id));
    if (partIds.length < 3) return;

    const currentXs = partIds.map((id) => Number(positions.get(id)?.x)).filter(Number.isFinite);
    const currentYs = partIds.map((id) => Number(positions.get(id)?.y)).filter(Number.isFinite);
    const centerX = currentXs.length ? currentXs.reduce((sum, value) => sum + value, 0) / currentXs.length : 0;
    const chainY = currentYs.length ? Math.min(...currentYs) : 0;
    const widths = partIds.map((id) => {
      const pinCount = Math.max(2, asArray(nodeById.get(id)?.pins).length);
      return Math.max(GRID_SIZE * 12, GRID_SIZE * (10 + Math.min(pinCount, 10) * 0.4));
    });
    const gap = GRID_SIZE * 8;
    const totalWidth = widths.reduce((sum, value) => sum + value, 0) + gap * Math.max(0, widths.length - 1);
    let cursor = centerX - totalWidth / 2;
    partIds.forEach((id, index) => {
      const width = widths[index];
      positions.set(id, {
        x: snapToGrid(cursor + width / 2),
        y: snapToGrid(chainY),
      });
      cursor += width + gap;
    });
  });
}

function makeTopologyPositions(nodes, edges) {
  if (!nodes.length) return new Map();
  const nodeById = new Map(nodes.map((node) => [String(node.id), node]));
  const incoming = new Map(nodes.map((node) => [String(node.id), []]));
  const outgoing = new Map(nodes.map((node) => [String(node.id), []]));
  // Return conductors describe electrical reference, not left-to-right functional flow.
  // Ignoring them for placement prevents a direct ground edge from pulling every load
  // into the source column while the actual positive/signal chain remains multi-stage.
  const layoutEdges = edges.filter(
    (edge) => canonicalNetClass(edge) !== "GND" && !isNonConductiveRelationship(edge),
  );

  layoutEdges.forEach((edge) => {
    if (!nodeById.has(String(edge.from)) || !nodeById.has(String(edge.to))) return;
    outgoing.get(String(edge.from)).push(String(edge.to));
    incoming.get(String(edge.to)).push(String(edge.from));
  });

  const roots = nodes
    .filter((node) => isSourceLike(node) || incoming.get(String(node.id)).length === 0)
    .map((node) => String(node.id));
  if (!roots.length) roots.push(String(nodes[0].id));

  const levels = new Map(nodes.map((node) => [String(node.id), Number.POSITIVE_INFINITY]));
  const queue = roots.map((id) => ({ id, level: 0 }));
  while (queue.length) {
    const { id, level } = queue.shift();
    if (level >= (levels.get(id) ?? Number.POSITIVE_INFINITY)) continue;
    levels.set(id, level);
    (outgoing.get(id) || []).forEach((nextId) => queue.push({ id: nextId, level: level + 1 }));
  }

  nodes.forEach((node) => {
    const id = String(node.id);
    const current = levels.get(id);
    if (!Number.isFinite(current)) levels.set(id, nodeRankHint(node));
  });

  // Keep the drawing compact while preserving source-to-load flow.
  const maxRaw = Math.max(...levels.values());
  const scale = maxRaw > 5 ? 5 / maxRaw : 1;
  levels.forEach((value, key) => levels.set(key, Math.round(value * scale)));

  const columns = new Map();
  nodes.forEach((node) => {
    const level = levels.get(String(node.id)) || 0;
    if (!columns.has(level)) columns.set(level, []);
    columns.get(level).push(node);
  });

  const order = new Map();
  [...columns.keys()].sort((a, b) => a - b).forEach((level) => {
    const column = columns.get(level);
    column.sort((a, b) => {
      const aNeighbors = [...(incoming.get(String(a.id)) || []), ...(outgoing.get(String(a.id)) || [])];
      const bNeighbors = [...(incoming.get(String(b.id)) || []), ...(outgoing.get(String(b.id)) || [])];
      const barycenter = (ids) => {
        const values = ids.map((id) => order.get(id)).filter(Number.isFinite);
        return values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : Number.POSITIVE_INFINITY;
      };
      const delta = barycenter(aNeighbors) - barycenter(bNeighbors);
      if (Number.isFinite(delta) && delta !== 0) return delta;
      const rankDelta = nodeRankHint(a) - nodeRankHint(b);
      if (rankDelta) return rankDelta;
      return cleanLabel(a.label || a.name || a.id).localeCompare(cleanLabel(b.label || b.name || b.id));
    });
    column.forEach((node, index) => order.set(String(node.id), index));
  });

  const sortedLevels = [...columns.keys()].sort((a, b) => a - b);
  const centerLevel = (Math.min(...sortedLevels) + Math.max(...sortedLevels)) / 2;
  const positions = new Map();
  const COLUMN_GAP = GRID_SIZE * 23;
  const ROW_GAP = GRID_SIZE * 4;

  sortedLevels.forEach((level) => {
    const column = columns.get(level);
    const heights = column.map((node) => {
      const pinCount = Math.max(2, asArray(node.pins).length);
      return Math.max(GRID_SIZE * 10, Math.ceil(pinCount / 2) * GRID_SIZE * 2 + GRID_SIZE * 5);
    });
    const totalHeight = heights.reduce((sum, height) => sum + height, 0) + ROW_GAP * Math.max(0, column.length - 1);
    let yCursor = -totalHeight / 2;
    column.forEach((node, index) => {
      const height = heights[index];
      positions.set(String(node.id), {
        x: snapToGrid((level - centerLevel) * COLUMN_GAP),
        y: snapToGrid(yCursor + height / 2),
      });
      yCursor += height + ROW_GAP;
    });
  });

  alignPowerChainNodePositions(nodes, edges, positions);

  return positions;
}

function refPrefix(node) {
  const text = nodeText(node);
  if (/power source|battery|cell/.test(text)) return "B";
  if (/connector|jack/.test(text)) return "J";
  if (/capacitor/.test(text)) return "C";
  if (/resistor/.test(text)) return "R";
  if (/inductor/.test(text)) return "L";
  if (/switch/.test(text)) return "SW";
  if (/motor|actuator|speaker/.test(text)) return "M";
  if (/sensor|camera/.test(text)) return "S";
  if (/display|monitor/.test(text)) return "D";
  return "U";
}

function isLikelySelfContainedModule(node) {
  if (node?.requires_external_decoupling === true || node?.requiresExternalDecoupling === true) return false;
  if (
    node?.self_contained_module === true ||
    node?.selfContainedModule === true ||
    node?.module_level === true ||
    node?.moduleLevel === true ||
    node?.includes_decoupling === true ||
    node?.includesDecoupling === true
  ) return true;
  const symbolType = cleanLabel(node?.schematic_symbol_type || node?.symbol_type).toLowerCase();
  if (symbolType === "datasheet_ic") return false;
  const text = nodeText(node);
  if (/\b(bare|discrete|integrated circuit|\bic\b|chip|soc|die|sensor ic|transceiver ic)\b/.test(text)) {
    return false;
  }
  const explicitModule = /\b(development board|dev board|evaluation board|single-board|single board|pcb assembly|breakout|carrier(?: board)?|controller board|compute module|sensor module|imu module|tof module|camera module|power module|regulator module|converter module|motor driver|driver board|nucleo|arduino|raspberry pi|openmv|pololu|adafruit|matek|stack|receiver|transmitter|handheld|radio controller|monitor|display unit|commercial assembly|finished module|off[- ]the[- ]shelf module)\b/.test(text);
  if (explicitModule) return true;

  // Architecture components with a selected physical material and connector-
  // level pins are module-level by default. Bare ICs must opt into a datasheet
  // symbol/pin catalog or carry an explicit bare/discrete identity above.
  const selectedPhysicalPart = Boolean(node?.part_id || node?.physical_part_id);
  const architectureType = cleanLabel(node?.type).toLowerCase();
  return selectedPhysicalPart && ["controller", "computer", "sensor", "communication", "regulator", "driver"].includes(architectureType);
}

export function canonicalNetClass(conductor) {
  const allText = [
    conductor.label,
    conductor.short_label,
    conductor.interface,
    conductor.from_pin,
    conductor.to_pin,
    conductor.fromPinLabel,
    conductor.toPinLabel,
    conductor.description,
    conductor.netClass,
    conductor.netId,
    conductor.wire,
    conductor.kind,
    conductor.wire_kind,
  ]
    .filter(Boolean)
    .join(" ")
    .toUpperCase()
    .replace(/[–—]/g, "-");
  const semanticToken = normalizeSchematicToken(allText).toUpperCase();
  const explicitClass = normalizeSchematicToken(
    conductor.netClass || conductor.net_class || conductor.kind || conductor.wire_kind,
  ).toUpperCase();

  // Classify wireless/RF relationships before broad words such as "ground".
  // A "ground monitor" is a location, not an electrical return.
  if (
    /\b(WIRELESS|RADIATED|OVER[-_ ]?THE[-_ ]?AIR|AIR[-_ ]?LINK|RADIO[-_ ]?LINK)\b/.test(allText) ||
    /(^|_)(RF|ANTENNA|MMCX|SMA|RP_SMA|U_FL|WIRELESS|ELRS_2G4|ANALOG_FPV_5G8)(_|$)/.test(semanticToken)
  ) {
    return "RF";
  }

  const groundText = [
    conductor.label,
    conductor.short_label,
    conductor.interface,
    conductor.from_pin,
    conductor.to_pin,
    conductor.fromPinLabel,
    conductor.toPinLabel,
    conductor.netClass,
    conductor.netId,
    conductor.wire,
  ]
    .filter(Boolean)
    .join(" ")
    .toUpperCase()
    .replace(/[–—]/g, "-");
  const groundToken = normalizeSchematicToken(groundText).toUpperCase();
  if (
    explicitClass === "GND" ||
    /(^|_)(GND|GROUND|RETURN|COMMON|0V|VSS|NEGATIVE|NEG|BATT-|VBAT-|BT2_0_-)(_|$)/.test(groundToken) ||
    /(?:^|\s)(?:NEGATIVE|RETURN|GROUND|VSS)(?:\s|$)/.test(groundText)
  ) {
    return "GND";
  }

  // Typed semantic-net classes are authoritative. In particular, do not let a
  // description such as "powers the motor driver" turn an ordinary supply rail
  // or a UART command into a motor-output net.
  if (/^(MOTOR_OUTPUT|MOTOR_PHASE|ESC_OUTPUT|HBRIDGE_OUTPUT)$/.test(explicitClass)) return "MOTOR_PHASE";
  if (/^(UART|SERIAL)$/.test(explicitClass)) return "UART";
  if (/^(I2C|SMBUS)$/.test(explicitClass)) return "I2C";
  if (explicitClass === "SPI") return "SPI";
  if (explicitClass === "CAN") return "CAN";
  if (/^(ANALOG|AUDIO)$/.test(explicitClass)) return "ANALOG";
  if (/^(CONTROL|DIGITAL|GPIO|PWM|SIGNAL)$/.test(explicitClass)) return explicitClass === "SIGNAL" ? "SIGNAL" : "CONTROL";
  if (/^(BATTERY|VBAT|RAW_POWER|HIGH_CURRENT)$/.test(explicitClass)) return "VBAT";

  // Match only actual phase/H-bridge endpoint notation, not any sentence that
  // happens to contain the word "motor".
  if (
    /(^|_)(?:M\d+_)?PHASE_[ABC](?:_|$)/.test(semanticToken) ||
    /(^|_)M\d+_?[ABCUVW](?:_|$)/.test(semanticToken) ||
    /(^|_)(BLDC_PHASE|THREE_PHASE|3PHASE|ESC_OUTPUT|HBRIDGE_OUTPUT)(_|$)/.test(semanticToken)
  ) {
    return "MOTOR_PHASE";
  }

  const prioritizedTokens = [
    ["3V3", /(^|_)(?:3V3|3_3V)(_|$)/],
    ["1V8", /(^|_)(?:1V8|1_8V)(_|$)/],
    ["VBUS", /(^|_)VBUS(_|$)/],
    ["VBAT", /(^|_)(?:VBAT|BAT(?:TERY)?_(?:POS|POSITIVE)|\d+S_(?:BAT|LIHV)|BT2_0_POSITIVE|BT\+|BAT\+)(_|$)/],
    ["VCC", /(^|_)VCC(_|$)/],
    ["VDD", /(^|_)VDD(_|$)/],
    ["VIN", /(^|_)VIN(_|$)/],
    ["VOUT", /(^|_)VOUT(_|$)/],
  ];
  for (const [label, pattern] of prioritizedTokens) {
    if (pattern.test(semanticToken)) return label;
  }
  const voltageMatch = semanticToken.match(/(?:^|_)(\d+(?:_\d+)?V)(?:_|$)/);
  if (voltageMatch) return voltageMatch[1];
  if (/^(POWER|REGULATED_POWER|SUPPLY)$/.test(explicitClass)) return "POWER";
  if (/(^|_)(?:POWER|PWR|SUPPLY|POSITIVE|POS|SUPPLY_POSITIVE|POWER_POSITIVE)(_|$)/.test(semanticToken)) return "POWER";

  if (/(^|_)(UART|TX|RX|CRSF|SERIAL)(_|$)/.test(semanticToken)) return "UART";
  if (/(^|_)(I2C|SDA|SCL|SMBUS)(_|$)/.test(semanticToken)) return "I2C";
  if (/(^|_)(SPI|MOSI|MISO|SCLK|SCK|CS)(_|$)/.test(semanticToken)) return "SPI";
  if (/(^|_)(CANH|CANL|CAN_BUS)(_|$)/.test(semanticToken)) return "CAN";
  if (/(^|_)(VIDEO|CVBS|AUDIO|ANALOG)(_|$)/.test(semanticToken)) return "ANALOG";
  if (/(^|_)(BUZ|CONTROL|DSHOT|PWM|SIGNAL)(_|$)/.test(semanticToken)) return "CONTROL";
  return "SIGNAL";
}

function assignNetIds(conductors) {
  const parent = conductors.map((_, index) => index);
  const find = (index) => {
    let root = index;
    while (parent[root] !== root) root = parent[root];
    while (parent[index] !== index) {
      const next = parent[index];
      parent[index] = root;
      index = next;
    }
    return root;
  };
  const union = (a, b) => {
    const rootA = find(a);
    const rootB = find(b);
    if (rootA !== rootB) parent[rootB] = rootA;
  };

  const classes = conductors.map(canonicalNetClass);
  const endpointKeys = conductors.map((conductor) => new Set([
    `${conductor.from}:${schematicPinAliasKey(conductor.from_pin)}`,
    `${conductor.to}:${schematicPinAliasKey(conductor.to_pin)}`,
  ]));

  // Two conductors are the same electrical net only when they share the same
  // component pin. Wire gauge, generic words such as "signal", and merely
  // touching the same component are not sufficient to merge them.
  for (let i = 0; i < conductors.length; i += 1) {
    for (let j = i + 1; j < conductors.length; j += 1) {
      if (isNonConductiveRelationship(conductors[i]) || isNonConductiveRelationship(conductors[j])) continue;
      const sharesExactPin = [...endpointKeys[i]].some((key) => endpointKeys[j].has(key));
      if (sharesExactPin) union(i, j);
    }
  }

  const indexesByRoot = new Map();
  conductors.forEach((_, index) => {
    const root = find(index);
    if (!indexesByRoot.has(root)) indexesByRoot.set(root, []);
    indexesByRoot.get(root).push(index);
  });

  const classByRoot = new Map();
  indexesByRoot.forEach((indexes, root) => {
    const rootClasses = indexes.map((index) => classes[index]).filter(Boolean);
    const selected = rootClasses.includes("GND")
      ? "GND"
      : rootClasses.find((value) => /^(POWER|VBAT|VBUS|VCC|VDD|VIN|VOUT|3V3|1V8|\d+V)$/.test(value))
        || rootClasses[0]
        || "SIGNAL";
    classByRoot.set(root, selected);
  });

  const rootCountsByClass = new Map();
  const rootId = new Map();
  [...indexesByRoot.keys()]
    .sort((a, b) => {
      const aKey = [...endpointKeys[indexesByRoot.get(a)[0]]].sort().join("|");
      const bKey = [...endpointKeys[indexesByRoot.get(b)[0]]].sort().join("|");
      return aKey.localeCompare(bKey);
    })
    .forEach((root) => {
      const netClass = classByRoot.get(root);
      const count = (rootCountsByClass.get(netClass) || 0) + 1;
      rootCountsByClass.set(netClass, count);
      rootId.set(root, `${netClass}:${count}`);
    });

  return {
    ids: conductors.map((_, index) => rootId.get(find(index))),
    classes: conductors.map((_, index) => classByRoot.get(find(index))),
  };
}

function makePinEntries(node, conductors) {
  const entries = asArray(node.pins).map((pin, index) => ({
    label: pinLabel(pin, `P${index + 1}`),
    original: pin && typeof pin === "object" ? pin : {},
    function: pin && typeof pin === "object" ? cleanLabel(pin.function) : "",
    electrical_type: pin && typeof pin === "object" ? cleanLabel(pin.electrical_type) : "",
    display_side: pin && typeof pin === "object" ? cleanLabel(pin.display_side) : "",
    incoming: 0,
    outgoing: 0,
  }));

  conductors.forEach((conductor) => {
    if (String(conductor.from) === String(node.id)) {
      entries.push({ label: conductor.from_pin, incoming: 0, outgoing: 1 });
    }
    if (String(conductor.to) === String(node.id)) {
      entries.push({ label: conductor.to_pin, incoming: 1, outgoing: 0 });
    }
  });

  const sourceLike = isSourceLike(node);
  return pruneCoveredBundleEntries(dedupePinEntries(entries))
    .map((entry) => {
      let displaySide = String(entry.display_side || "").toLowerCase();
      if (displaySide !== "left" && displaySide !== "right") {
        if ((entry.outgoing || 0) > (entry.incoming || 0)) displaySide = "right";
        else if ((entry.incoming || 0) > (entry.outgoing || 0)) displaySide = "left";
        else displaySide = sourceLike ? "right" : "left";
      }
      const inferredType = inferElectricalType(entry.label, entry.original);
      let electricalType = inferredType;
      if (inferredType === "power") {
        if ((entry.incoming || 0) > (entry.outgoing || 0)) electricalType = "power_in";
        else if ((entry.outgoing || 0) > (entry.incoming || 0)) electricalType = "power_out";
        else electricalType = sourceLike ? "power_out" : "power";
      }
      return {
        ...entry,
        display_side: displaySide,
        electrical_type: electricalType,
      };
    })
    .sort((a, b) => {
      if (a.display_side !== b.display_side) return a.display_side === "left" ? -1 : 1;
      const powerRank = (entry) => {
        if (entry.electrical_type === "power") return 0;
        if (entry.electrical_type === "ground") return 2;
        return 1;
      };
      return powerRank(a) - powerRank(b) || a.label.localeCompare(b.label);
    });
}

function resolvePinNumber(pinInfo, requestedLabel) {
  const requestedKey = normalizeSchematicToken(requestedLabel);
  if (!requestedKey) return { number: null, status: "missing" };
  const exact = pinInfo.byKey.get(requestedKey) || [];
  if (exact.length === 1) return { number: exact[0], status: "exact" };
  if (exact.length > 1) return { number: null, status: "ambiguous" };

  const alias = pinInfo.byAlias?.get(schematicPinAliasKey(requestedLabel)) || [];
  if (alias.length === 1) return { number: alias[0], status: "connector_alias" };
  if (alias.length > 1) return { number: null, status: "ambiguous" };

  const candidates = [...pinInfo.byKey.entries()]
    .filter(([key]) => key && (key.endsWith(`_${requestedKey}`) || requestedKey.endsWith(`_${key}`)))
    .flatMap(([, numbers]) => numbers);
  if (candidates.length === 1) return { number: candidates[0], status: "alias" };
  return { number: null, status: candidates.length ? "ambiguous" : "missing" };
}

function stableTraceToken(value) {
  let hash = 2166136261;
  for (const character of String(value || "")) {
    hash ^= character.charCodeAt(0);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0).toString(36);
}

export function schematicTraceIdentity(trace) {
  if (!trace) return "";
  const metadata = Array.isArray(trace)
    ? Object.fromEntries(Object.entries(trace).filter(([key]) => !/^\d+$/.test(key)))
    : trace;
  const explicit = cleanLabel(metadata?.id || metadata?.traceId);
  if (explicit) return explicit;
  const points = Array.isArray(trace)
    ? trace
    : Array.isArray(trace?.points) ? trace.points : [];
  const endpoints = points.map((point) => (
    point?.pinId
      ? `pin:${point.pinId}`
      : `xy:${Number(point?.x) || 0},${Number(point?.y) || 0}`
  )).join("|");
  const seed = [
    metadata?.sourceArchitectureEdgeId,
    metadata?.sourceConductorIndex,
    metadata?.supportRequirementId,
    metadata?.netId,
    endpoints,
  ].map((value) => String(value ?? "")).join("::");
  return `trace_${stableTraceToken(seed)}`;
}

export function serializeSchematicTrace(trace) {
  if (!trace) return null;
  let record;
  if (!Array.isArray(trace)) {
    const points = Array.isArray(trace.points) ? trace.points : [];
    record = { ...trace, points: points.map((point) => ({ ...point })) };
  } else {
    const metadata = {};
    Object.keys(trace).forEach((key) => {
      if (!/^\d+$/.test(key)) metadata[key] = trace[key];
    });
    record = { ...metadata, points: trace.map((point) => ({ ...point })) };
  }
  const id = schematicTraceIdentity(record);
  const pinAnchors = record.points
    .map((point) => cleanLabel(point?.pinId))
    .filter(Boolean);
  return {
    ...record,
    id,
    traceId: cleanLabel(record.traceId) || id,
    routeId: cleanLabel(record.routeId) || `route_${id}`,
    endpointAnchorIds: pinAnchors.length >= 2 ? [pinAnchors[0], pinAnchors[pinAnchors.length - 1]] : pinAnchors,
    validationState: cleanLabel(record.validationState) || "pending_geometry",
  };
}

export function hydrateSchematicTrace(record) {
  if (Array.isArray(record)) return record;
  const anchors = asArray(record?.endpointAnchorIds).map(cleanLabel).filter(Boolean);
  const points = Array.isArray(record?.points) ? record.points.map((point) => ({ ...point })) : [];
  if (!points.length && anchors.length >= 2) points.push({ pinId: anchors[0] }, { pinId: anchors[anchors.length - 1] });
  if (points.length && anchors.length) {
    if (!points[0]?.pinId) points[0] = { ...points[0], pinId: anchors[0] };
    const last = points.length - 1;
    if (!points[last]?.pinId && anchors.length > 1) points[last] = { ...points[last], pinId: anchors[anchors.length - 1] };
  }
  Object.entries(record || {}).forEach(([key, value]) => {
    if (key !== "points") points[key] = value;
  });
  return points;
}

export function serializeSchematicState(state) {
  if (!state || typeof state !== "object") return state;
  return {
    ...state,
    traces: asArray(state.traces).map(serializeSchematicTrace).filter(Boolean),
    strapTraces: asArray(state.strapTraces).map(serializeSchematicTrace).filter(Boolean),
  };
}

export function compactSchematicStateForApi(state) {
  const serialized = serializeSchematicState(state || {}) || {};
  const graph = serialized.sourceGraph && typeof serialized.sourceGraph === "object"
    ? serialized.sourceGraph
    : {};
  const compactGraph = {
    nodes: asArray(graph.nodes).map((node) => ({ id: cleanLabel(node?.id) })).filter((node) => node.id),
    edges: asArray(graph.edges).map((edge) => ({
      id: cleanLabel(edge?.id),
      from: cleanLabel(edge?.from),
      to: cleanLabel(edge?.to),
      conductorIndex: Number(edge?.conductorIndex || 0),
    })).filter((edge) => edge.id),
  };
  return {
    schemaVersion: serialized.schemaVersion || serialized.schema_version || 1,
    schematicRevision: Number(serialized.schematicRevision || 1),
    architectureSourceRevision: Number(serialized.architectureSourceRevision || 0),
    generationCommitId: cleanLabel(serialized.generationCommitId),
    schematicParts: asArray(serialized.schematicParts),
    traces: asArray(serialized.traces),
    strapTraces: asArray(serialized.strapTraces),
    conversionIssues: asArray(serialized.conversionIssues),
    renderedRouteIssues: asArray(serialized.renderedRouteIssues),
    renderedSemanticIssues: asArray(serialized.renderedSemanticIssues),
    generatedFromArchitecture: serialized.generatedFromArchitecture !== false,
    sourceGraph: compactGraph,
  };
}


function physicalPartKey(node) {
  return cleanLabel(
    node?.physical_part_id ||
      node?.part_id ||
      node?.bom_part_id ||
      node?._source_material_id,
  );
}

function materialForPart(options, partId) {
  return asArray(options?.materials).find(
    (material) => cleanLabel(material?.id) === cleanLabel(partId),
  );
}

function integratedPhysicalEvidence(group, edges, options, partId) {
  if (group.some((node) => node?.internal_subcomponent || node?.embedded || node?.host_component_id)) {
    return true;
  }
  const ids = new Set(group.map((node) => String(node.id)));
  const text = group.map(nodeText).join(" ");
  if (/\b(integrated|internal|on[ -]?board|embedded|all[ -]?in[ -]?one|aio|same (?:pcb|board|module))\b/i.test(text)) {
    return true;
  }
  const internalEdge = edges.some((edge) =>
    ids.has(String(edge.from)) &&
    ids.has(String(edge.to)) &&
    (edge?.internal === true ||
      String(edge?.connection_scope || "").toLowerCase() === "internal" ||
      /\b(internal|on[ -]?board|pcb (?:trace|plane|copper)|same board)\b/i.test(edgeText(edge)))
  );
  if (internalEdge) return true;

  // A single purchased BoM line referenced by multiple quantity-1 functional
  // nodes is one physical module even when the model omitted the word
  // "integrated".  Do not apply this to multi-unit material lines.
  const material = materialForPart(options, partId);
  const materialQuantity = numericQuantity(material?.quantity);
  return Boolean(material && materialQuantity === 1 && group.every((node) => numericQuantity(node?.quantity) === 1));
}

function collapseIntegratedPhysicalNodes(rawNodes, rawEdges, options = {}) {
  const nodes = rawNodes.map((node) => ({ ...node }));
  const edges = rawEdges.map((edge) => ({ ...edge }));
  const groups = new Map();
  nodes.forEach((node) => {
    const key = physicalPartKey(node);
    if (!key) return;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(node);
  });

  const replacement = new Map();
  const mergedByPart = new Map();
  const removedInternalEdgeIds = [];

  groups.forEach((group, partId) => {
    if (group.length < 2) return;
    const explicitInstanceIds = group
      .map((node) => cleanLabel(node?.source_instance_id || node?.physical_instance_id))
      .filter(Boolean);
    const explicitInstanceIndexes = group
      .map((node) => Number(node?.source_instance_index || node?.architectureInstanceIndex))
      .filter((value) => Number.isFinite(value) && value > 0);
    const hasDistinctPhysicalInstances =
      (explicitInstanceIds.length === group.length && new Set(explicitInstanceIds).size === group.length) ||
      (explicitInstanceIndexes.length === group.length && new Set(explicitInstanceIndexes).size === group.length);
    if (hasDistinctPhysicalInstances) return;
    if (!integratedPhysicalEvidence(group, edges, options, partId)) return;
    const ids = new Set(group.map((node) => String(node.id)));
    const material = materialForPart(options, partId);
    const incident = edges.filter((edge) => ids.has(String(edge.from)) || ids.has(String(edge.to)));
    const externalIncident = incident.filter(
      (edge) => !(ids.has(String(edge.from)) && ids.has(String(edge.to))),
    );

    const host = [...group].sort((a, b) => {
      const score = (node) => {
        const kind = String(node?.type || "").toLowerCase();
        const text = nodeText(node);
        const externalCount = externalIncident.filter(
          (edge) => String(edge.from) === String(node.id) || String(edge.to) === String(node.id),
        ).length;
        return (
          (/(controller|computer)/.test(kind) ? 50 : 0) +
          (/\b(board|module|controller|aio|system)\b/.test(text) ? 20 : 0) +
          externalCount * 4 +
          asArray(node?.pins).length
        );
      };
      return score(b) - score(a) || String(a.id).localeCompare(String(b.id));
    })[0];

    const mergedId = `physical_${normalizeSchematicToken(partId) || normalizeSchematicToken(host.id)}`;
    const externalPins = [];
    externalIncident.forEach((edge) => {
      if (ids.has(String(edge.from))) externalPins.push(...splitPinList(edgePinValue(edge, "from")));
      if (ids.has(String(edge.to))) externalPins.push(...splitPinList(edgePinValue(edge, "to")));
    });
    const fallbackPins = group.flatMap((node) => asArray(node?.pins).map((pin, index) => pinLabel(pin, `P${index + 1}`)));
    const pins = [...new Map((externalPins.length ? externalPins : fallbackPins)
      .map((pin) => [normalizeSchematicToken(pin), cleanLabel(pin)]))
      .values()]
      .filter(Boolean);
    const exactName = cleanLabel(material?.exact_part || material?.name);
    const role = [...new Set(group.map((node) => cleanLabel(node?.role)).filter(Boolean))].join("; ");
    const interfaces = [...new Set(group.flatMap((node) => asArray(node?.interfaces).map(cleanLabel)).filter(Boolean))];
    const merged = {
      ...host,
      id: mergedId,
      label: exactName || cleanLabel(host?.label || host?.name || partId),
      name: exactName || cleanLabel(host?.name || host?.label || partId),
      role,
      part_id: partId,
      physical_part_id: partId,
      physicalComposite: true,
      sourceArchitectureNodeIds: [...ids].sort(),
      semanticPartIds: [...ids].sort(),
      pins,
      interfaces,
      quantity: 1,
    };
    mergedByPart.set(partId, merged);
    group.forEach((node) => replacement.set(String(node.id), mergedId));
  });

  if (!replacement.size) {
    return { nodes, edges, removedInternalEdgeIds };
  }

  const outputNodes = [];
  const emittedMerged = new Set();
  nodes.forEach((node) => {
    const mergedId = replacement.get(String(node.id));
    if (!mergedId) {
      outputNodes.push(node);
      return;
    }
    if (emittedMerged.has(mergedId)) return;
    emittedMerged.add(mergedId);
    const partId = physicalPartKey(node);
    outputNodes.push(mergedByPart.get(partId));
  });

  const outputEdges = [];
  edges.forEach((edge, index) => {
    const originalFrom = String(edge.from || "");
    const originalTo = String(edge.to || "");
    const from = replacement.get(originalFrom) || originalFrom;
    const to = replacement.get(originalTo) || originalTo;
    if (from === to) {
      removedInternalEdgeIds.push(String(edge.id || `edge_${index + 1}`));
      return;
    }
    outputEdges.push({
      ...edge,
      from,
      to,
      sourceFromNodeId: edge.sourceFromNodeId || originalFrom,
      sourceToNodeId: edge.sourceToNodeId || originalTo,
    });
  });

  return { nodes: outputNodes, edges: outputEdges, removedInternalEdgeIds };
}

function expandOrdinalRangePin(value, ordinal, quantity) {
  let text = cleanLabel(value);
  if (!text) return text;
  text = text.replace(
    new RegExp(`\\b([A-Za-z]+)1\\s*[-–—]\\s*\\1?${quantity}\\b`, "gi"),
    (_, prefix) => `${prefix}${ordinal}`,
  );
  text = text.replace(
    new RegExp(`\\b(?:motor|channel|output|out)\\s*1\\s*[-–—]\\s*${quantity}\\b`, "gi"),
    (match) => match.replace(/1\s*[-–—]\s*\d+/, String(ordinal)),
  );
  return text;
}

function stripAggregateInstancePrefix(value, ordinal) {
  const text = cleanLabel(value);
  if (!text) return text;
  return cleanLabel(text.replace(
    new RegExp(`^(?:motor|motor_set|channel|output|out|speaker|load|m|ch)\\s*[_-]?${ordinal}\\s*[_ .:-]*`, "i"),
    "",
  ));
}

function pinForAggregateInstance(value, ordinal, quantity, localize = false) {
  const text = cleanLabel(value);
  if (!text) return text;
  const explicitItems = text
    .split(/\s*(?:,|;|\n|\|)\s*/g)
    .map(cleanLabel)
    .filter(Boolean);
  const selected = explicitItems.length === quantity
    ? expandOrdinalRangePin(explicitItems[ordinal - 1], ordinal, quantity)
    : expandOrdinalRangePin(text, ordinal, quantity);
  if (!localize) return selected;
  const terminals = splitPinList(selected);
  if (terminals.length > 1) {
    return terminals.map((terminal) => stripAggregateInstancePrefix(terminal, ordinal)).join("/");
  }
  return stripAggregateInstancePrefix(selected, ordinal);
}


function referencedInstanceOrdinal(value, quantity) {
  const text = cleanLabel(value);
  if (!text) return null;
  const range = text.match(new RegExp(`\\b(?:motor\\s*)?1\\s*[-–—]\\s*${quantity}\\b`, "i"));
  if (range) return "range";
  const explicit = text.match(/(?:^|[^a-z0-9])(?:motor|motor_set|channel|output|out|speaker|load|m|ch)[\s_-]*(\d+)(?=$|[\s_:/.\-])/i);
  if (explicit) return Number.parseInt(explicit[1], 10);
  const compact = text.match(/\bM(\d+)(?=[A-Z+/-]|\s|$)/i);
  return compact ? Number.parseInt(compact[1], 10) : null;
}

function specializeRepeatedNodePins(node, ordinal, quantity) {
  const output = [];
  let sourcePins = asArray(node?.pins);
  const groupedDeclaration = sourcePins.find((rawPin) => {
    const groups = pinLabel(rawPin, "")
      .split(/\s*(?:;|\n|\|)\s*/g)
      .map(cleanLabel)
      .filter(Boolean);
    return groups.length === quantity;
  });
  if (groupedDeclaration !== undefined) {
    const groups = pinLabel(groupedDeclaration, "")
      .split(/\s*(?:;|\n|\|)\s*/g)
      .map(cleanLabel)
      .filter(Boolean);
    sourcePins = splitPinList(groups[ordinal - 1]);
  }
  sourcePins.forEach((rawPin, index) => {
    const original = pinLabel(rawPin, `P${index + 1}`);
    const reference = referencedInstanceOrdinal(original, quantity);
    if (Number.isFinite(reference) && reference !== ordinal) return;
    let label = reference === "range"
      ? expandOrdinalRangePin(original, ordinal, quantity)
      : original;
    if (reference === ordinal) {
      label = cleanLabel(label.replace(
        new RegExp(`^(?:motor|motor_set|channel|output|out|speaker|load|m|ch)\\s*[_-]?${ordinal}\\s*[_ .:-]*`, "i"),
        "",
      ));
    }
    if (rawPin && typeof rawPin === "object") output.push({ ...rawPin, label, name: label });
    else output.push(label);
  });
  return output;
}

function schematicPinAliasKey(label) {
  const text = cleanLabel(label).toUpperCase();
  const compactChannel = normalizeSchematicToken(text).match(/^M(\d+)_?([ABC])$/);
  if (compactChannel) return `M${compactChannel[1]}${compactChannel[2]}`;
  // Connector channels are commonly written as SMA_A/SMA_B. Underscores are
  // word characters in JavaScript regexes, so a plain word-boundary matcher
  // collapses both labels to the same connector alias and drops channel B.
  // Treat common separators as explicit channel boundaries instead.
  const ordinal = text.match(/(?:^|[\s_:\/.\-])([AB]|[12])(?:$|[\s_:\/.\-])/)?.[1] || "";
  if (/U\.?FL/.test(text)) return `UFL:${ordinal}`;
  if (/MMCX/.test(text)) return `MMCX:${ordinal}`;
  if (/RP[- ]?SMA/.test(text)) return `RPSMA:${ordinal}`;
  if (/SMA/.test(text)) return `SMA:${ordinal}`;
  if (/2\.?4\s*GHZ.*ANT|ANT.*2\.?4\s*GHZ/.test(text)) return `RF24:${ordinal}`;
  if (/5\.?8\s*GHZ.*ANT|ANT.*5\.?8\s*GHZ/.test(text)) return `RF58:${ordinal}`;
  return normalizeSchematicToken(text);
}

function isMechanicalOnlyPinLabel(label) {
  return /\b(?:mounts?|mounting|holes?|standoffs?|shafts?|frame|body|canopy|deck|cutout|bracket|screws?)\b/i.test(cleanLabel(label));
}

function rangePinCovered(label, concreteKeys) {
  const text = cleanLabel(label);
  let match = text.match(/^(.*?)([A-Za-z]+)1\s*[-–—]\s*\2?(\d+)(.*)$/i);
  if (match) {
    const [, prefix, channelPrefix, endText, suffix] = match;
    const end = Number.parseInt(endText, 10);
    if (end > 1 && end <= 16) {
      return Array.from({ length: end }, (_, index) =>
        normalizeSchematicToken(`${prefix}${channelPrefix}${index + 1}${suffix}`)
      ).every((key) => concreteKeys.has(key));
    }
  }
  match = text.match(/^(.*?)(\d+)\s*[-–—]\s*(\d+)(.*)$/);
  if (match) {
    const [, prefix, startText, endText, suffix] = match;
    const first = Number.parseInt(startText, 10);
    const last = Number.parseInt(endText, 10);
    if (first >= 1 && last >= first && last <= 16) {
      return Array.from({ length: last - first + 1 }, (_, index) =>
        normalizeSchematicToken(`${prefix}${first + index}${suffix}`)
      ).every((key) => concreteKeys.has(key));
    }
  }
  return false;
}

function pruneCoveredBundleEntries(entries) {
  const concreteKeys = new Set(entries.map((entry) => schematicPinAliasKey(entry.label)));
  const filtered = entries.filter((entry) => {
    if (isMechanicalOnlyPinLabel(entry.label)) return false;
    if (rangePinCovered(entry.label, concreteKeys)) return false;
    const expanded = splitPinList(entry.label);
    if (expanded.length <= 1) return true;
    const ownKey = schematicPinAliasKey(entry.label);
    const expandedKeys = expanded.map(schematicPinAliasKey).filter(Boolean);
    return !expandedKeys.every((key) => key !== ownKey && concreteKeys.has(key));
  });

  const byAlias = new Map();
  filtered.forEach((entry) => {
    const alias = entry?.original?.catalog_pin
      ? `${schematicPinAliasKey(entry.label)}::${cleanLabel(entry.original.number)}`
      : schematicPinAliasKey(entry.label);
    const current = byAlias.get(alias);
    if (!current) {
      byAlias.set(alias, { ...entry });
      return;
    }
    const currentUsed = (current.incoming || 0) + (current.outgoing || 0);
    const nextUsed = (entry.incoming || 0) + (entry.outgoing || 0);
    const preferred = nextUsed > currentUsed || (nextUsed === currentUsed && cleanLabel(entry.label).length < cleanLabel(current.label).length)
      ? entry
      : current;
    byAlias.set(alias, {
      ...preferred,
      incoming: (current.incoming || 0) + (entry.incoming || 0),
      outgoing: (current.outgoing || 0) + (entry.outgoing || 0),
      original: preferred.original || current.original || entry.original,
    });
  });
  return [...byAlias.values()];
}

function numericQuantity(value) {
  const number = Number.parseInt(String(value ?? "").match(/\d+/)?.[0] || "", 10);
  return Number.isFinite(number) && number > 1 && number <= 16 ? number : 1;
}

function edgeInstanceOrdinal(edge) {
  const text = [
    edge?.id,
    edge?.label,
    edge?.short_label,
    edge?.from_pin,
    edge?.to_pin,
    edge?.description,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();

  const explicit = text.match(
    /(?:^|[^a-z0-9])(?:motor|channel|output|out|speaker|antenna|cell|m|ch)[\s_-]*([1-9]\d*)(?:[^a-z0-9]|$)/i,
  );
  if (explicit) return Number.parseInt(explicit[1], 10);
  if (/\bleft\b/.test(text)) return 1;
  if (/\bright\b/.test(text)) return 2;
  const suffix = String(edge?.id || "").match(/(?:_|-)([1-9]\d*)$/);
  return suffix ? Number.parseInt(suffix[1], 10) : null;
}

function expandRepeatedArchitectureNodes(rawNodes, rawEdges) {
  const nodes = rawNodes.map((node) => ({ ...node }));
  const edges = rawEdges.map((edge) => ({ ...edge }));
  const replacements = new Map();

  nodes.forEach((node) => {
    const nodeId = String(node?.id || "");
    const quantity = numericQuantity(node?.quantity);
    if (!nodeId || quantity <= 1) return;

    const incident = edges
      .map((edge, index) => ({ edge, index }))
      .filter(({ edge }) => isElectricalEdge(edge) && (
        String(edge.from) === nodeId || String(edge.to) === nodeId
      ));
    if (!incident.length) return;

    const byOrdinal = new Map();
    incident.forEach((item) => {
      const ordinal = edgeInstanceOrdinal(item.edge);
      if (ordinal && ordinal >= 1 && ordinal <= quantity && !byOrdinal.has(ordinal)) {
        byOrdinal.set(ordinal, item);
      }
    });

    const clones = Array.from({ length: quantity }, (_, index) => ({
      ...node,
      id: `${nodeId}__${index + 1}`,
      label: cleanLabel(`${node.label || node.name || nodeId} ${index + 1}`),
      name: cleanLabel(`${node.name || node.label || nodeId} ${index + 1}`),
      pins: specializeRepeatedNodePins(node, index + 1, quantity),
      quantity: 1,
      sourceArchitectureNodeId: nodeId,
      architectureQuantity: quantity,
      architectureInstanceIndex: index + 1,
    }));

    if (byOrdinal.size === quantity && incident.length === quantity) {
      replacements.set(nodeId, clones);
      [...byOrdinal.entries()].forEach(([ordinal, { index }]) => {
        const edge = edges[index];
        if (String(edge.from) === nodeId) {
          edge.sourceFromNodeId = nodeId;
          edge.from = clones[ordinal - 1].id;
        }
        if (String(edge.to) === nodeId) {
          edge.sourceToNodeId = nodeId;
          edge.to = clones[ordinal - 1].id;
        }
      });
      return;
    }

    if (incident.length === quantity) {
      replacements.set(nodeId, clones);
      [...incident]
        .sort((a, b) => String(a.edge.id || "").localeCompare(String(b.edge.id || "")))
        .forEach(({ index }, cloneIndex) => {
          const edge = edges[index];
          if (String(edge.from) === nodeId) {
            edge.sourceFromNodeId = nodeId;
            edge.from = clones[cloneIndex].id;
          }
          if (String(edge.to) === nodeId) {
            edge.sourceToNodeId = nodeId;
            edge.to = clones[cloneIndex].id;
          }
        });
      return;
    }

    // One aggregate electrical relationship may describe N repeated physical
    // units (for example one 4-channel driver edge to four motors). Expand the
    // relationship into one edge per instance and preserve source provenance.
    if (incident.length === 1) {
      const { edge, index } = incident[0];
      const aggregateText = edgeText(edge);
      const numberWords = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen"];
      const quantityWord = numberWords[quantity] || String(quantity);
      const explicitFromGroups = cleanLabel(edge.from_pin)
        .split(/\s*(?:;|\n|\|)\s*/g).map(cleanLabel).filter(Boolean);
      const explicitToGroups = cleanLabel(edge.to_pin)
        .split(/\s*(?:;|\n|\|)\s*/g).map(cleanLabel).filter(Boolean);
      const hasAggregateEvidence =
        explicitFromGroups.length === quantity ||
        explicitToGroups.length === quantity ||
        new RegExp(`\\b(?:1\\s*[-–—]\\s*${quantity}|x\\s*${quantity}|${quantity}\\s+(?:channels?|outputs?|motors?|speakers?|loads?)|${quantityWord}\\s+(?:channels?|outputs?|motors?|speakers?|loads?))\\b`, "i").test(aggregateText) ||
        /\b(?:aggregate|repeated|all four|multiple identical|each (?:channel|output|motor|speaker|load))\b/i.test(aggregateText);
      if (!hasAggregateEvidence) return;
      replacements.set(nodeId, clones);
      const generated = clones.map((clone, cloneIndex) => {
        const ordinal = cloneIndex + 1;
        const next = {
          ...edge,
          id: `${edge.id || `edge_${index + 1}`}__${ordinal}`,
          sourceEdgeId: String(edge.sourceEdgeId || edge.id || `edge_${index + 1}`),
          aggregateInstanceIndex: ordinal,
          aggregateInstanceCount: quantity,
          from_pin: pinForAggregateInstance(edge.from_pin, ordinal, quantity, String(edge.from) === nodeId),
          to_pin: pinForAggregateInstance(edge.to_pin, ordinal, quantity, String(edge.to) === nodeId),
        };
        if (String(edge.from) === nodeId) {
          next.sourceFromNodeId = nodeId;
          next.from = clone.id;
        } else {
          next.sourceToNodeId = nodeId;
          next.to = clone.id;
        }
        return next;
      });
      edges.splice(index, 1, ...generated);
    }
  });

  if (!replacements.size) return { nodes, edges };
  const expandedNodes = [];
  nodes.forEach((node) => {
    const clones = replacements.get(String(node.id));
    if (clones) expandedNodes.push(...clones);
    else expandedNodes.push(node);
  });
  return { nodes: expandedNodes, edges };
}



export function generatedPartPinTargets(part) {
  if (!part || !part.id) return [];
  const y0 = snapToGrid(getPlacedPartY(part));
  const declaredPins = asArray(part.pins).map((rawPin, index) => {
    const pin = rawPin && typeof rawPin === "object" ? rawPin : { label: rawPin };
    return {
      ...pin,
      number: cleanLabel(pin.number || pin.pin_number || pin.id || index + 1),
      label: cleanLabel(pin.label || pin.name || pin.function || pin.number || pin.pin_number || index + 1),
    };
  });
  const declaredPin = (index, fallbackNumber, fallbackLabel) => {
    const pin = declaredPins[index] || {};
    return {
      ...pin,
      number: cleanLabel(pin.number || fallbackNumber),
      label: cleanLabel(pin.label || fallbackLabel || pin.number || fallbackNumber),
    };
  };
  const make = (pin, x, y, side = 0) => {
    const pinFunction = cleanLabel(pin.function);
    const electricalType = cleanLabel(pin.electrical_type || pin.electricalType);
    return {
      id: `${part.id}-pin-${pin.number}`,
      partId: String(part.id),
      number: String(pin.number),
      label: cleanLabel(pin.label),
      ...(pinFunction ? { function: pinFunction } : {}),
      ...(electricalType ? { electrical_type: electricalType } : {}),
      x: snapToGrid(x),
      y: snapToGrid(y),
      side: Math.sign(Number(side) || 0),
    };
  };

  if (["resistor", "capacitor"].includes(part.type)) {
    const left = declaredPin(0, "A", "A");
    const right = declaredPin(1, "B", "B");
    return [
      make(left, Number(part.x) - GRID_SIZE * 2, y0, -1),
      make(right, Number(part.x) + GRID_SIZE * 2, y0, 1),
    ];
  }
  if (["inductor", "led", "pushbutton", "switch", "diode"].includes(part.type)) {
    const left = declaredPin(0, "A", part.type === "led" || part.type === "diode" ? "A" : "1");
    const right = declaredPin(1, "B", part.type === "led" || part.type === "diode" ? "K" : "2");
    return [
      make(left, Number(part.x) - GRID_SIZE * 2.5, y0, -1),
      make(right, Number(part.x) + GRID_SIZE * 2.5, y0, 1),
    ];
  }
  if (part.type === "potentiometer") {
    const left = declaredPin(0, "A", "A");
    const wiper = declaredPin(1, "W", "W");
    const right = declaredPin(2, "B", "B");
    return [
      make(left, Number(part.x) - GRID_SIZE * 2.5, y0, -1),
      make(wiper, Number(part.x), y0 - GRID_SIZE * 2.5, 0),
      make(right, Number(part.x) + GRID_SIZE * 2.5, y0, 1),
    ];
  }
  if (part.type === "connector" || part.type === "blank_connector") {
    const pinCount = Math.max(1, declaredPins.length || Number(part.pinCount) || 4);
    const spacing = 24;
    const firstY = -((pinCount - 1) * spacing) / 2;
    return Array.from({ length: pinCount }, (_, index) => {
      const pin = declaredPin(index, index + 1, index + 1);
      return make(pin, Number(part.x) - 24, y0 + firstY + index * spacing, -1);
    });
  }
  if (part.type === "blank_ic" || part.type === "datasheet_ic") {
    const geometry = getIcGeometry(part);
    return geometry.pins.map((pin, index) => {
      const isLeft = index < geometry.leftCount;
      const rowIndex = isLeft ? index : index - geometry.leftCount;
      const normalizedPin = {
        ...pin,
        number: cleanLabel(pin.number || index + 1),
        label: cleanLabel(pin.label || pin.name || `P${index + 1}`),
      };
      return make(
        normalizedPin,
        Number(part.x) + (isLeft ? geometry.leftPinOuterX : geometry.rightPinOuterX),
        y0 + geometry.firstPinY + rowIndex * geometry.spacing,
        isLeft ? -1 : 1,
      );
    });
  }
  if (part.type === "gnd" || part.type === "vcc" || part.type === "net_label") {
    const pin = declaredPin(0, "1", part.label || part.type.toUpperCase());
    return [make(pin, Number(part.x), y0, 0)];
  }
  return [];
}

function generatedPinTargetMap(parts) {
  const map = new Map();
  asArray(parts).forEach((part) => {
    generatedPartPinTargets(part).forEach((pin) => map.set(pin.id, pin));
  });
  return map;
}

export function generatedPartRoutingBounds(part, margin = GRID_SIZE * 3) {
  const size = estimatedPartSize(part);
  const centerX = Number(part?.x) || 0;
  const centerY = Number(part?.y) || 0;
  const body = {
    left: centerX - size.width / 2,
    right: centerX + size.width / 2,
    top: centerY - size.height / 2,
    bottom: centerY + size.height / 2,
  };
  const pinTargets = generatedPartPinTargets(part);
  const xs = pinTargets.map((pin) => Number(pin.x)).filter(Number.isFinite);
  const ys = pinTargets.map((pin) => Number(pin.y)).filter(Number.isFinite);
  // Keepouts must include the symbol body as well as its lead endpoints. The
  // previous pin-only box collapsed to a line when multiple pins were on one
  // side, allowing components and generated wires to overlap the visible IC.
  return {
    left: Math.min(body.left, ...(xs.length ? xs : [body.left])) - margin,
    right: Math.max(body.right, ...(xs.length ? xs : [body.right])) + margin,
    top: Math.min(body.top, ...(ys.length ? ys : [body.top])) - margin,
    bottom: Math.max(body.bottom, ...(ys.length ? ys : [body.bottom])) + margin,
  };
}

function estimatedPartSize(part) {
  if (part?.type === "gnd" || part?.type === "vcc") {
    return { width: GRID_SIZE * 4, height: GRID_SIZE * 4 };
  }
  if (part?.type === "net_label") {
    const length = Math.max(5, cleanLabel(part?.label).length);
    return { width: GRID_SIZE * Math.min(12, 3 + length * 0.55), height: GRID_SIZE * 3 };
  }
  if (part?.type === "capacitor" || part?.type === "resistor") {
    return { width: GRID_SIZE * 4, height: GRID_SIZE * 3 };
  }
  if (["inductor", "led", "pushbutton", "switch"].includes(part?.type)) {
    return { width: GRID_SIZE * 5, height: GRID_SIZE * 3 };
  }
  const pinCount = Math.max(2, asArray(part?.pins).length || Number(part?.pinCount) || 2);
  const rows = Math.max(4, Math.ceil(pinCount / 2));
  return {
    // Mirrors getIcGeometry: 10-grid body, two-grid leads, and margins.
    width: GRID_SIZE * 14,
    height: rows * GRID_SIZE * 2 + GRID_SIZE * 5,
  };
}

function schematicDomainLabel(parts, index, isPrimary) {
  const text = parts
    .map((part) => [part?.label, part?.name, part?.architectureType, part?.architectureLayer, part?.voltage].filter(Boolean).join(" "))
    .join(" ")
    .toLowerCase();
  if (/\b(?:flight controller|quadcopter|drone|esc|motor|aircraft|fpv camera|video transmitter|vtx)\b/.test(text)) {
    return "Aircraft electrical system";
  }
  if (/\b(?:ground monitor|fpv monitor|diversity monitor|display|monitor battery)\b/.test(text)) {
    return "Ground monitor station";
  }
  if (/\b(?:pilot(?:\s+\w+){0,2}\s+radio|handheld(?:\s+\w+){0,2}\s+radio|radio transmitter|transmitter battery|boxer|controller radio|elrs radio)\b/.test(text)) {
    return "Pilot radio";
  }
  if (isPrimary) return "Primary electrical system";
  const named = cleanLabel(parts[0]?.label || parts[0]?.name || "");
  return named ? `${named} subsystem` : `Electrical subsystem ${index + 1}`;
}

export function deriveSchematicDomains(parts = [], traces = []) {
  const physicalParts = asArray(parts).filter((part) => part && !part.visualOnly);
  const partById = new Map(physicalParts.map((part) => [String(part.id), part]));
  const pinToPartId = new Map();
  physicalParts.forEach((part) => {
    asArray(part.pins).forEach((pin, pinIndex) => {
      const number = String(pin?.number || pinIndex + 1);
      pinToPartId.set(`${part.id}-pin-${number}`, String(part.id));
    });
  });
  const adjacency = new Map(physicalParts.map((part) => [String(part.id), new Set()]));
  asArray(traces).forEach((trace) => {
    if (!trace || trace.visualOnly || trace.wirelessLink || trace.nonConductiveRelationship) return;
    const pinIds = asArray(trace.points).map((point) => String(point?.pinId || "")).filter(Boolean);
    if (pinIds.length < 2) return;
    const fromId = pinToPartId.get(pinIds[0]);
    const toId = pinToPartId.get(pinIds[pinIds.length - 1]);
    if (!fromId || !toId || fromId === toId) return;
    adjacency.get(fromId)?.add(toId);
    adjacency.get(toId)?.add(fromId);
  });

  const remaining = new Set(physicalParts.map((part) => String(part.id)));
  const groups = [];
  while (remaining.size) {
    const start = [...remaining].sort()[0];
    const queue = [start];
    const memberIds = [];
    remaining.delete(start);
    while (queue.length) {
      const current = queue.shift();
      memberIds.push(current);
      [...(adjacency.get(current) || [])].sort().forEach((neighbor) => {
        if (!remaining.has(neighbor)) return;
        remaining.delete(neighbor);
        queue.push(neighbor);
      });
    }
    groups.push(memberIds.sort());
  }

  groups.sort((a, b) => b.length - a.length || a.join("|").localeCompare(b.join("|")));
  return groups.map((partIds, index) => {
    const domainParts = partIds.map((id) => partById.get(id)).filter(Boolean);
    const label = schematicDomainLabel(domainParts, index, index === 0);
    const identity = partIds.map(normalizeSchematicToken).join("_").slice(0, 72) || String(index + 1);
    return {
      id: `domain_${normalizeSchematicToken(label) || "electrical"}_${identity}`,
      label,
      partIds,
      primary: index === 0,
      order: index,
    };
  });
}

function annotateSchematicDomains(parts, traces) {
  const domains = deriveSchematicDomains(parts, traces);
  const domainByPartId = new Map();
  domains.forEach((domain) => domain.partIds.forEach((partId) => domainByPartId.set(String(partId), domain)));
  asArray(parts).forEach((part) => {
    if (!part || part.visualOnly) return;
    const domain = domainByPartId.get(String(part.id));
    if (!domain) return;
    part.schematicDomainId = domain.id;
    part.schematicDomainLabel = domain.label;
    part.schematicDomainPrimary = domain.primary;
  });
  return domains;
}

export function schematicDomainFramesFromParts(parts = [], domains = []) {
  const physicalParts = asArray(parts).filter((part) => part && !part.visualOnly);
  const declaredDomains = asArray(domains);
  const domainById = new Map(declaredDomains.map((domain) => [String(domain?.id || ""), domain]));
  const grouped = new Map();
  physicalParts.forEach((part) => {
    const domainId = String(part.schematicDomainId || "");
    if (!domainId) return;
    if (!grouped.has(domainId)) grouped.set(domainId, []);
    grouped.get(domainId).push(part);
  });
  if (grouped.size < 2) return [];
  return [...grouped.entries()].map(([domainId, domainParts]) => {
    const bounds = domainParts.reduce((box, part) => {
      const routeBounds = generatedPartRoutingBounds(part, GRID_SIZE * 2);
      return {
        left: Math.min(box.left, routeBounds.left),
        right: Math.max(box.right, routeBounds.right),
        top: Math.min(box.top, routeBounds.top),
        bottom: Math.max(box.bottom, routeBounds.bottom),
      };
    }, { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity });
    const paddingX = GRID_SIZE * 7;
    const paddingTop = GRID_SIZE * 8;
    const paddingBottom = GRID_SIZE * 6;
    const domain = domainById.get(domainId) || {};
    return {
      id: domainId,
      label: cleanLabel(domain.label || domainParts[0]?.schematicDomainLabel || "Electrical subsystem"),
      primary: Boolean(domain.primary || domainParts.some((part) => part.schematicDomainPrimary)),
      x: snapToGrid(bounds.left - paddingX),
      y: snapToGrid(bounds.top - paddingTop),
      width: snapToGrid(bounds.right - bounds.left + paddingX * 2),
      height: snapToGrid(bounds.bottom - bounds.top + paddingTop + paddingBottom),
      partIds: domainParts.map((part) => String(part.id)),
    };
  }).sort((a, b) => Number(b.primary) - Number(a.primary) || a.label.localeCompare(b.label));
}

export function schematicLayoutDiagnostics(state, minimumGap = GRID_SIZE * 2) {
  const parts = asArray(state?.schematicParts).filter((part) => !part?.visualOnly);
  const rectangles = parts.map((part) => {
    const size = estimatedPartSize(part);
    return {
      id: String(part.id || ""),
      left: (Number(part.x) || 0) - size.width / 2,
      right: (Number(part.x) || 0) + size.width / 2,
      top: (Number(part.y) || 0) - size.height / 2,
      bottom: (Number(part.y) || 0) + size.height / 2,
    };
  });
  const overlaps = [];
  for (let first = 0; first < rectangles.length; first += 1) {
    for (let second = first + 1; second < rectangles.length; second += 1) {
      const a = rectangles[first];
      const b = rectangles[second];
      const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left) + minimumGap;
      const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) + minimumGap;
      if (overlapX > 0 && overlapY > 0) overlaps.push({ firstId: a.id, secondId: b.id });
    }
  }
  const bounds = rectangles.reduce((box, rect) => ({
    left: Math.min(box.left, rect.left),
    right: Math.max(box.right, rect.right),
    top: Math.min(box.top, rect.top),
    bottom: Math.max(box.bottom, rect.bottom),
  }), { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity });
  return {
    overlaps,
    bounds,
    width: Number.isFinite(bounds.left) ? bounds.right - bounds.left : 0,
    height: Number.isFinite(bounds.top) ? bounds.bottom - bounds.top : 0,
  };
}

function generatedNetLabelMode(state) {
  const explicit = String(state?.visualNetLabelMode || "").trim().toLowerCase();
  if (["off", "auto"].includes(explicit)) return explicit;
  // Generated semantic schematics benefit most from standard local rail and
  // bus labels: they keep shared grounds, regulated rails, and repeated buses
  // readable without hiding any protected series power conductor.
  return "auto";
}

export function stripGeneratedNetLabels(state) {
  if (!state || typeof state !== "object") return state || {};
  return {
    ...state,
    schematicParts: asArray(state.schematicParts).filter(
      (part) => !(part?.visualOnly && part?.generatedNetLabel),
    ),
    traces: asArray(state.traces)
      .filter((trace) => !(trace?.visualOnly && trace?.netLabelTrace))
      .map((trace) => ({
        ...trace,
        renderAsNetLabel: false,
        visualLabelEndpointCount: 0,
      })),
    visualNetLabelMode: "off",
    visualNetLabelVersion: 3,
  };
}

export function upgradeGeneratedSchematicLayout(state) {
  if (!state || typeof state !== "object") return state || {};
  if (!state.generatedFromArchitecture) return state;

  const visualNetLabelMode = generatedNetLabelMode(state);
  const hasGeneratedLabels =
    asArray(state.schematicParts).some((part) => part?.visualOnly && part?.generatedNetLabel) ||
    asArray(state.traces).some((trace) => trace?.visualOnly && trace?.netLabelTrace);
  if (
    Number(state.layoutEngineVersion || 0) >= 5 &&
    Number(state.visualNetLabelVersion || 0) >= 3 &&
    String(state.visualNetLabelMode || "") === visualNetLabelMode &&
    !(visualNetLabelMode === "off" && hasGeneratedLabels)
  ) return state;
  const normalizedState = visualNetLabelMode === "off"
    ? stripGeneratedNetLabels(state)
    : { ...state, visualNetLabelMode: "auto" };

  const diagnostics = schematicLayoutDiagnostics(normalizedState);
  const needsReflow =
    Number(normalizedState.layoutEngineVersion || 0) < 5 ||
    Number(normalizedState.visualNetLabelVersion || 0) < 3 ||
    diagnostics.overlaps.length > 0 ||
    diagnostics.width > GRID_SIZE * 125 ||
    diagnostics.height > GRID_SIZE * 88;
  const base = {
    ...normalizedState,
    schemaVersion: Math.max(Number(normalizedState.schemaVersion) || 0, 9),
    layoutEngineVersion: 5,
    visualNetLabelMode,
  };
  if (!needsReflow) return base;
  const labeled = visualNetLabelMode === "off"
    ? stripGeneratedNetLabels(base)
    : addVisualNetLabels(base);
  return {
    ...reflowSchematicState(labeled),
    schemaVersion: Math.max(Number(base.schemaVersion) || 0, 9),
    layoutEngineVersion: 5,
    visualNetLabelVersion: 3,
    visualNetLabelMode,
    layoutMigratedAt: Date.now(),
  };
}

function isPowerRailClass(value) {
  return /^(?:GND|POWER|VBAT|VBUS|VCC|VDD|VIN|VOUT|3V3|1V8|\d+V)$/.test(String(value || "").toUpperCase());
}

function isLocalSupportPart(part) {
  const topologyRole = cleanLabel(part?.topologyRole || part?.topology_role).toLowerCase();
  const renderPolicy = cleanLabel(part?.renderPolicy || part?.render_policy).toLowerCase();
  return Boolean(
    topologyRole === "local_parallel_support" ||
    (renderPolicy === "explicit_wire" && cleanLabel(part?.targetPartId || part?.target_part_id)) ||
    part?.generatedSupport
  );
}

function traceRequiresExplicitWire(trace, partById = new Map()) {
  const topologyRole = cleanLabel(trace?.topologyRole || trace?.topology_role).toLowerCase();
  const renderPolicy = cleanLabel(trace?.renderPolicy || trace?.render_policy).toLowerCase();
  if (
    trace?.generatedSupport ||
    trace?.criticalRoute ||
    trace?.requiredRenderedRoute ||
    trace?.powerChainId ||
    renderPolicy === "explicit_wire" ||
    topologyRole === "local_parallel_support" ||
    topologyRole === "series_power_segment" ||
    topologyRole === "series_inline"
  ) return true;
  const endpointParts = asArray(trace?.points)
    .map((point) => cleanLabel(point?.pinId).split("-pin-")[0])
    .map((partId) => partById.get(partId))
    .filter(Boolean);
  return endpointParts.some(isLocalSupportPart);
}

function displayRailLabel(trace) {
  const netClass = String(trace?.netClass || supportNetClass(trace?.netId, "POWER")).toUpperCase();
  if (netClass === "GND") return "GND";

  const candidates = [trace?.label, trace?.fromPinLabel, trace?.toPinLabel]
    .map(cleanLabel)
    .filter(Boolean);

  for (const candidate of candidates) {
    const token = normalizeSchematicToken(candidate).toUpperCase();
    if (!token || /(?:AWG|WIRE|CONDUCTOR|LEAD)$/.test(token)) continue;
    if (/(^|_)(?:VBAT|\d+S_(?:BAT|LIHV)|BT2_0_POSITIVE)(_|$)/.test(token)) {
      return token.includes("1S") ? "VBAT_1S" : "VBAT";
    }
    if (/(^|_)3V3(_|$)/.test(token)) return "3V3";
    if (/(^|_)1V8(_|$)/.test(token)) return "1V8";
    if (/(^|_)5V(_|$)/.test(token)) return "5V";
    if (/(^|_)9V(_|$)/.test(token)) return "9V";
    if (/(^|_)12V(_|$)/.test(token)) return "12V";
    if (/(^|_)VBUS(_|$)/.test(token)) return "VBUS";
    if (/(^|_)VCC(_|$)/.test(token)) return "VCC";
    if (/(^|_)VDD(_|$)/.test(token)) return "VDD";
    if (/(^|_)VIN(_|$)/.test(token)) return "VIN";
  }

  const explicitNetName = cleanLabel(trace?.semanticNetLabel || trace?.label || trace?.netId)
    .toUpperCase()
    .replace(/[^A-Z0-9+_.-]+/g, "_");
  if (netClass === "POWER" && explicitNetName && !/^POWER(?::|_|$)/.test(explicitNetName)) {
    return explicitNetName;
  }
  return netClass === "POWER" ? "POWER" : netClass;
}

function addVisualNetLabels(state) {
  if (!state || typeof state !== "object") return state;
  const baseParts = asArray(state.schematicParts)
    .filter((part) => !part?.visualOnly)
    .map((part) => ({ ...part }));
  const baseTraces = asArray(state.traces)
    .map(serializeSchematicTrace)
    .filter((trace) => trace && !trace.visualOnly)
    .map((trace) => ({
      ...trace,
      netClass: canonicalNetClass(trace),
      renderAsNetLabel: false,
      visualLabelEndpointCount: 0,
    }));

  const partById = new Map(baseParts.map((part) => [String(part.id), part]));
  const pinTargets = generatedPinTargetMap(baseParts);
  const pinToPart = new Map();
  pinTargets.forEach((pin, pinId) => {
    const part = partById.get(String(pin.partId));
    if (part) pinToPart.set(pinId, part);
  });

  // Net labels are global electrical names. Distinct isolated nets must never
  // receive the same visible label, or the drawing would imply connectivity
  // that does not exist. Keep the conventional short label when it is unique;
  // suffix only genuinely separate nets of the same class.
  const semanticGenerated = Boolean(
    state?.schematicGenerationMode === "ai_semantic_netlist" ||
    state?.connectionData?.source === "ai_schematic_agent" ||
    state?.generatedByAi === true
  );
  const endpointsByNetId = new Map();
  baseTraces.forEach((trace) => {
    const netId = String(trace.netId || "");
    if (!netId || traceRequiresExplicitWire(trace, partById)) return;
    if (!endpointsByNetId.has(netId)) endpointsByNetId.set(netId, new Set());
    asArray(trace.points).forEach((point) => {
      const pinId = String(point?.pinId || "");
      if (pinId) endpointsByNetId.get(netId).add(pinId);
    });
  });

  const representativeByNetId = new Map();
  baseTraces.forEach((trace) => {
    const netClass = String(trace.netClass || "").toUpperCase();
    const netId = String(trace.netId || "");
    const endpointCount = endpointsByNetId.get(netId)?.size || 0;
    const sharedNamedBus = endpointCount >= 3 && /(?:I2C|SDA|SCL|SPI|MOSI|MISO|SCK|UART|TX|RX|CAN|RS485|ENABLE|XSHUT)/i.test(
      `${trace.label || ""} ${trace.netId || ""}`,
    );
    const sharedRail = endpointCount >= (semanticGenerated ? 3 : 2) && (netClass === "GND" || isPowerRailClass(netClass));
    if (netId && !traceRequiresExplicitWire(trace, partById) && (sharedRail || sharedNamedBus)) {
      if (!representativeByNetId.has(netId)) representativeByNetId.set(netId, trace);
    }
  });
  const netIdsByBaseLabel = new Map();
  representativeByNetId.forEach((trace, netId) => {
    const netClass = String(trace.netClass || "").toUpperCase();
    const baseLabel = netClass === "GND" || isPowerRailClass(netClass)
      ? displayRailLabel(trace)
      : cleanLabel(trace.label || String(netId).split(":").slice(1).join(":") || netId).toUpperCase();
    if (!netIdsByBaseLabel.has(baseLabel)) netIdsByBaseLabel.set(baseLabel, []);
    netIdsByBaseLabel.get(baseLabel).push(netId);
  });
  const displayLabelByNetId = new Map();
  netIdsByBaseLabel.forEach((netIds, baseLabel) => {
    const sorted = [...new Set(netIds)].sort();
    sorted.forEach((netId, index) => {
      displayLabelByNetId.set(netId, sorted.length === 1 ? baseLabel : `${baseLabel}_${index + 1}`);
    });
  });

  const markerParts = [];
  const markerTraces = [];
  const directTraces = [];
  const directGeneratedNetIds = new Set();
  const markerByKey = new Map();
  const markerCountByPartType = new Map();

  const directSourcePinFor = (endpointPinIds, trace) => {
    const group = connectionDisplayGroup(trace);
    const netClass = String(trace?.netClass || "").toUpperCase();
    const preferredHubPartId = cleanLabel(trace?.preferredHubPartId || trace?.preferred_hub_part_id);
    const score = (pinId) => {
      const pin = pinTargets.get(pinId) || {};
      const part = partById.get(String(pin.partId || "")) || {};
      const partText = [part.type, part.label, part.name, part.role, part.architectureType, part.architectureLayer]
        .filter(Boolean).join(" ").toLowerCase();
      const pinText = [pin.number, pin.label, pin.function, pin.electrical_type]
        .filter(Boolean).join(" ").toUpperCase();
      let value = 0;
      if (preferredHubPartId && String(pin.partId || "") === preferredHubPartId) value += 28;
      if (group === "power") {
        if (/power source|battery|cell/.test(partText)) value += 120;
        if (/regulator|buck|converter|power supply/.test(partText)) value += netClass === "GND" ? 45 : 105;
        if (/power distribution|distribution|fuse block|bus bar/.test(partText)) value += 85;
        if (/contactor|disconnect|fuse/.test(partText)) value += 40;
        if (/BAT\+|VBAT\+|VOUT\+|OUTPUT\+|\bOUT\b|\bLOAD\b|3V3|5V|12V|24V/.test(pinText)) value += 42;
        if (netClass === "GND" && /BAT-|VBAT-|GND|GROUND|RETURN|VOUT-|OUTPUT-/.test(pinText)) value += 55;
        if (/VIN|INPUT|\bIN\b/.test(pinText)) value -= 18;
      } else if (group === "buses") {
        if (/controller|microcontroller|mcu|processor|computer/.test(partText)) value += 100;
        if (/communication|transceiver|multiplexer|hub/.test(partText)) value += 45;
        if (/TX|SCL|SCK|MOSI|CANH|CANL/.test(pinText)) value += 25;
        if (/sensor|actuator|motor/.test(partText)) value -= 10;
      }
      return value;
    };
    return [...endpointPinIds].sort((a, b) => score(b) - score(a) || a.localeCompare(b))[0] || "";
  };

  const markerFor = (pinId, trace) => {
    const part = pinToPart.get(pinId);
    const targetPin = pinTargets.get(pinId);
    if (!part || !targetPin) return null;
    const netId = String(trace.netId || "");
    if (!netId) return null;
    const key = `${pinId}:${netId}`;
    if (markerByKey.has(key)) return markerByKey.get(key);

    const netClass = String(trace.netClass || supportNetClass(netId, "POWER")).toUpperCase();
    const isGround = netClass === "GND";
    const isPower = isGround || isPowerRailClass(netClass);
    const markerType = isGround ? "gnd" : isPower ? "vcc" : "net_label";
    const railLabel = displayLabelByNetId.get(netId) || (isPower ? displayRailLabel(trace) : cleanLabel(trace.label || netId));
    const countKey = `${part.id}:${markerType}`;
    const index = markerCountByPartType.get(countKey) || 0;
    markerCountByPartType.set(countKey, index + 1);
    const side = targetPin.side || (targetPin.x < Number(part.x || 0) ? -1 : 1);
    const ring = Math.floor(index / 3);
    const slot = index % 3;
    const verticalDirection = isGround ? 1 : -1;
    const marker = {
      id: `netlabel_${normalizeSchematicToken(part.id)}_${normalizeSchematicToken(pinId)}_${normalizeSchematicToken(netId)}`,
      type: markerType,
      label: railLabel,
      name: isGround ? `${railLabel} reference` : `${railLabel} net label`,
      ref: "",
      pinCount: 1,
      pins: [{ number: "1", label: railLabel, electrical_type: isGround ? "ground" : "power" }],
      x: snapToGrid(targetPin.x + side * (GRID_SIZE * (5 + ring * 3))),
      y: snapToGrid(targetPin.y + verticalDirection * GRID_SIZE * (4 + slot * 3)),
      visualOnly: true,
      generatedNetLabel: true,
      visualNetLabelVersion: 3,
      targetPartId: part.id,
      targetPinId: pinId,
      anchorPinId: pinId,
      anchorSide: side,
      anchorIndex: index,
      netId,
      netClass,
    };
    markerByKey.set(key, marker);
    markerParts.push(marker);
    return marker;
  };

  representativeByNetId.forEach((representativeTrace, netId) => {
    const netClass = String(
      representativeTrace.netClass || supportNetClass(netId, "POWER"),
    ).toUpperCase();
    const endpoints = [...(endpointsByNetId.get(netId) || new Set())]
      .filter(Boolean)
      .sort();
    if (endpoints.length < 2 || endpoints.some((pinId) => !pinTargets.has(pinId))) return;

    const markers = endpoints.map((pinId) => markerFor(pinId, representativeTrace));
    if (markers.some((marker) => !marker)) return;

    const nextMarkerTraces = [];
    endpoints.forEach((pinId, endpointIndex) => {
      const marker = markers[endpointIndex];
      const markerPinId = `${marker.id}-pin-1`;
      nextMarkerTraces.push({
        points: [{ pinId }, { pinId: markerPinId }],
        manual: false,
        autoGenerated: true,
        visualOnly: true,
        netLabelTrace: true,
        directNetLabelStub: true,
        visualNetLabelVersion: 3,
        targetPartId: marker.targetPartId,
        targetPinId: pinId,
        netLabelPartId: marker.id,
        netId,
        netClass,
        netKeys: [`NET:${netId}`],
        label: marker.label,
        routeLane: endpointIndex,
        sourceArchitectureEdgeId: representativeTrace.sourceArchitectureEdgeId,
      });
    });

    // Labels mode uses one local symbol at every endpoint. Direct mode hides
    // those symbols and renders an explicit source-rooted conductor to every
    // load endpoint. Build the direct representation from the complete
    // semantic net rather than from the first pairwise trace; otherwise only
    // the first branch appears and the control looks like it merely hid labels.
    const netTraces = baseTraces.filter((trace) => (
      String(trace.netId || "") === netId && !traceRequiresExplicitWire(trace, partById)
    ));
    if (!netTraces.length) return;

    netTraces.forEach((trace) => {
      trace.renderAsNetLabel = true;
      trace.directDisplaySuppressed = true;
      trace.visualLabelEndpointCount = new Set(
        asArray(trace.points).map((point) => String(point?.pinId || "")).filter(Boolean),
      ).size;
    });
    markerTraces.push(...nextMarkerTraces);

    const rootPinId = directSourcePinFor(endpoints, representativeTrace);
    if (!rootPinId) return;
    endpoints
      .filter((pinId) => pinId !== rootPinId)
      .forEach((pinId, branchIndex) => {
        directTraces.push({
          id: `direct_${normalizeSchematicToken(netId)}_${branchIndex + 1}`,
          points: [{ pinId: rootPinId }, { pinId }],
          manual: false,
          autoGenerated: true,
          visualOnly: true,
          directDisplayTrace: true,
          renderAsNetLabel: true,
          preserveEndpointContinuity: true,
          requiredRenderedRoute: false,
          netId,
          netClass,
          netKeys: [`NET:${netId}`],
          label: displayLabelByNetId.get(netId) || representativeTrace.label || netId,
          routeLane: branchIndex,
          preferredHubPartId: pinTargets.get(rootPinId)?.partId || representativeTrace.preferredHubPartId || "",
        });
      });
  });

  return {
    ...state,
    schematicParts: [...baseParts, ...markerParts],
    traces: [...baseTraces, ...markerTraces, ...directTraces],
    visualNetLabelVersion: 3,
    visualNetLabelGeneratedAt: Date.now(),
  };
}

export function reflowSchematicState(state) {
  if (!state || typeof state !== "object") return state;
  const lockedPositions = lockedPartPositionMap(state.schematicParts);
  const parts = asArray(state.schematicParts).map((part) => ({ ...part }));
  const mainParts = parts.filter((part) => !isLocalSupportPart(part) && !part.visualOnly);
  if (!mainParts.length) return state;

  const columnKeys = [];
  mainParts
    .map((part) => Number(part.x) || 0)
    .sort((a, b) => a - b)
    .forEach((x) => {
      if (!columnKeys.length || Math.abs(x - columnKeys[columnKeys.length - 1]) > GRID_SIZE * 12) {
        columnKeys.push(x);
      }
    });
  const center = (columnKeys.length - 1) / 2;
  const columnX = new Map(columnKeys.map((key, index) => [key, snapToGrid((index - center) * GRID_SIZE * 23)]));
  const nearestColumn = (x) => columnKeys.reduce(
    (best, key) => Math.abs(key - x) < Math.abs(best - x) ? key : best,
    columnKeys[0],
  );

  const columns = new Map();
  mainParts.forEach((part) => {
    const key = nearestColumn(Number(part.x) || 0);
    if (!columns.has(key)) columns.set(key, []);
    columns.get(key).push(part);
  });

  columns.forEach((column, key) => {
    column.sort((a, b) => (Number(a.y) || 0) - (Number(b.y) || 0));
    const heights = column.map((part) => estimatedPartSize(part).height);
    const margin = GRID_SIZE * 4;
    const total = heights.reduce((sum, value) => sum + value, 0) + margin * Math.max(0, column.length - 1);
    let cursor = -total / 2;
    column.forEach((part, index) => {
      const height = heights[index];
      part.x = columnX.get(key);
      part.y = snapToGrid(cursor + height / 2);
      cursor += height + margin;
    });
  });

  // Keep protected source chains visually and electrically legible. Generic
  // column packing previously separated a fuse from its downstream disconnect,
  // forcing the renderer to route around the entire drawing and occasionally
  // suppress the required segment. A series chain is now one ordered row.
  const partIdByPinId = new Map();
  mainParts.forEach((part) => {
    asArray(part.pins).forEach((pin, index) => {
      const number = String(pin?.number || index + 1);
      partIdByPinId.set(`${part.id}-pin-${number}`, String(part.id));
    });
  });
  const powerChains = new Map();
  asArray(state.traces).forEach((trace) => {
    const chainId = cleanLabel(trace?.powerChainId);
    const chainIndex = Number(trace?.powerChainIndex);
    if (!chainId || !Number.isFinite(chainIndex) || chainIndex < 0) return;
    const pinIds = asArray(trace?.points).map((point) => String(point?.pinId || "")).filter(Boolean);
    if (pinIds.length < 2) return;
    const fromId = partIdByPinId.get(pinIds[0]);
    const toId = partIdByPinId.get(pinIds[pinIds.length - 1]);
    if (!fromId || !toId) return;
    if (!powerChains.has(chainId)) powerChains.set(chainId, []);
    powerChains.get(chainId).push({ chainIndex, fromId, toId });
  });
  powerChains.forEach((records, chainId) => {
    records.sort((a, b) => a.chainIndex - b.chainIndex);
    const sequence = [];
    records.forEach((record) => {
      if (!sequence.length) sequence.push(record.fromId);
      if (sequence[sequence.length - 1] === record.fromId) sequence.push(record.toId);
      else if (!sequence.includes(record.toId)) sequence.push(record.toId);
    });
    const chainParts = sequence
      .map((id) => mainParts.find((part) => String(part.id) === id))
      .filter(Boolean);
    if (chainParts.length < 3) return;
    const centerX = chainParts.reduce((sum, part) => sum + Number(part.x || 0), 0) / chainParts.length;
    const y = Math.min(...chainParts.map((part) => Number(part.y || 0)));
    const widths = chainParts.map((part) => estimatedPartSize(part).width);
    const gap = GRID_SIZE * 8;
    const totalWidth = widths.reduce((sum, width) => sum + width, 0) + gap * Math.max(0, widths.length - 1);
    let cursor = centerX - totalWidth / 2;
    chainParts.forEach((part, index) => {
      part.x = snapToGrid(cursor + widths[index] / 2);
      part.y = snapToGrid(y);
      part.powerChainId = chainId;
      part.powerChainOrder = index;
      cursor += widths[index] + gap;
    });
  });

  // Repeated physical units such as four motors or four speakers are easier to
  // read as a compact grid than as a single very tall column.
  const repeatedGroupKey = (part) => {
    const sourceId = String(part.architectureNodeId || "");
    if (sourceId && Number(part.architectureQuantity || 1) > 1) return `node:${sourceId}`;
    const physicalPartId = String(part.physicalPartId || "");
    return physicalPartId ? `bom:${physicalPartId}` : "";
  };
  const repeatedGroups = new Map();
  mainParts.forEach((part) => {
    const key = repeatedGroupKey(part);
    if (!key) return;
    if (!repeatedGroups.has(key)) repeatedGroups.set(key, []);
    repeatedGroups.get(key).push(part);
  });

  const pinToMainPartIdForLayout = new Map();
  mainParts.forEach((part) => {
    asArray(part.pins).forEach((pin, index) => {
      const number = String(pin?.number || index + 1);
      pinToMainPartIdForLayout.set(`${part.id}-pin-${number}`, String(part.id));
    });
  });
  const tracePartPair = (trace) => {
    const pinIds = asArray(trace?.points)
      .map((point) => String(point?.pinId || ""))
      .filter(Boolean);
    if (pinIds.length < 2) return ["", ""];
    return [
      pinToMainPartIdForLayout.get(pinIds[0]) || "",
      pinToMainPartIdForLayout.get(pinIds[pinIds.length - 1]) || "",
    ];
  };

  repeatedGroups.forEach((group) => {
    if (group.length < 3) return;
    group.sort((a, b) =>
      Number(a.architectureInstanceIndex || 0) - Number(b.architectureInstanceIndex || 0) ||
      cleanLabel(a.label || a.name || a.id).localeCompare(cleanLabel(b.label || b.name || b.id)),
    );
    const groupIds = new Set(group.map((part) => String(part.id)));
    const neighborCounts = new Map();
    asArray(state.traces).forEach((trace) => {
      if (!trace || trace.visualOnly || trace.wirelessLink || String(trace.netClass || "").toUpperCase() === "RF") return;
      const [fromId, toId] = tracePartPair(trace);
      if (groupIds.has(fromId) && toId && !groupIds.has(toId)) {
        neighborCounts.set(toId, (neighborCounts.get(toId) || 0) + 1);
      }
      if (groupIds.has(toId) && fromId && !groupIds.has(fromId)) {
        neighborCounts.set(fromId, (neighborCounts.get(fromId) || 0) + 1);
      }
    });
    const anchorId = [...neighborCounts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0]?.[0];
    const anchor = mainParts.find((part) => String(part.id) === anchorId);
    const sampleSize = estimatedPartSize(group[0]);
    if (anchor) {
      const anchorSize = estimatedPartSize(anchor);
      const originalCenterX = group.reduce((sum, part) => sum + (Number(part.x) || 0), 0) / group.length;
      const side = originalCenterX < Number(anchor.x || 0) - GRID_SIZE * 2 ? -1 : 1;
      const groupX = snapToGrid(
        Number(anchor.x || 0) + side * (anchorSize.width / 2 + sampleSize.width / 2 + GRID_SIZE * 12),
      );
      const yGap = sampleSize.height + GRID_SIZE * 3;
      const top = Number(anchor.y || 0) - ((group.length - 1) * yGap) / 2;
      group.forEach((part, index) => {
        part.x = groupX;
        part.y = snapToGrid(top + index * yGap);
      });
      return;
    }

    const centerX = group.reduce((sum, part) => sum + (Number(part.x) || 0), 0) / group.length;
    const centerY = group.reduce((sum, part) => sum + (Number(part.y) || 0), 0) / group.length;
    const columnsCount = Math.ceil(Math.sqrt(group.length));
    const rowsCount = Math.ceil(group.length / columnsCount);
    const xGap = sampleSize.width + GRID_SIZE * 4;
    const yGap = sampleSize.height + GRID_SIZE * 4;
    group.forEach((part, index) => {
      const column = index % columnsCount;
      const row = Math.floor(index / columnsCount);
      part.x = snapToGrid(centerX + (column - (columnsCount - 1) / 2) * xGap);
      part.y = snapToGrid(centerY + (row - (rowsCount - 1) / 2) * yGap);
    });
  });

  // Separate independently powered/physical domains (for example an airborne
  // unit, handheld controller, and ground display) while ignoring wireless RF
  // links. Secondary domains are arranged as labeled cards beside the primary
  // assembly so valid external equipment is not mistaken for random orphan parts.
  const schematicDomains = annotateSchematicDomains(mainParts, state.traces);
  if (schematicDomains.length > 1) {
    const boundsForDomain = (domain) => domain.partIds
      .map((id) => mainParts.find((part) => String(part.id) === String(id)))
      .filter(Boolean)
      .reduce((box, part) => {
        const size = estimatedPartSize(part);
        return {
          left: Math.min(box.left, part.x - size.width / 2),
          right: Math.max(box.right, part.x + size.width / 2),
          top: Math.min(box.top, part.y - size.height / 2),
          bottom: Math.max(box.bottom, part.y + size.height / 2),
        };
      }, { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity });
    const moveDomain = (domain, deltaX, deltaY) => {
      const memberIds = new Set(domain.partIds.map(String));
      mainParts.forEach((part) => {
        if (!memberIds.has(String(part.id))) return;
        part.x = snapToGrid(part.x + deltaX);
        part.y = snapToGrid(part.y + deltaY);
      });
    };

    const primary = schematicDomains[0];
    const primaryBounds = boundsForDomain(primary);
    const sideGap = GRID_SIZE * 18;
    const verticalGap = GRID_SIZE * 12;
    const secondaryLeft = primaryBounds.right + sideGap;
    let secondaryTop = primaryBounds.top;
    schematicDomains.slice(1).forEach((domain) => {
      const bounds = boundsForDomain(domain);
      moveDomain(domain, secondaryLeft - bounds.left, secondaryTop - bounds.top);
      const movedBounds = boundsForDomain(domain);
      secondaryTop = movedBounds.bottom + verticalGap;
    });
  }

  // Resolve any residual component collisions created by repeated-unit grids
  // or unusually tall integrated modules. Move related repeated instances as a
  // group so the drawing stays coherent instead of scattering one motor or
  // speaker away from its peers.
  const collisionGap = GRID_SIZE * 3;
  const groupKey = (part) => part.powerChainId
    ? `power-chain:${part.powerChainId}`
    : repeatedGroupKey(part) || `part:${part.id}`;
  const groupsByKey = new Map();
  mainParts.forEach((part) => {
    const key = groupKey(part);
    if (!groupsByKey.has(key)) groupsByKey.set(key, []);
    groupsByKey.get(key).push(part);
  });
  // Match the actual canvas keepout geometry rather than only the visual
  // component body. Generated IC leads extend beyond the body, and a layout
  // that permits another component to occupy that lead corridor creates an
  // impossible route even though the rectangles appear not to overlap.
  const boundsFor = (part) => generatedPartRoutingBounds(part);
  for (let pass = 0; pass < 80; pass += 1) {
    let moved = false;
    outer: for (let firstIndex = 0; firstIndex < mainParts.length; firstIndex += 1) {
      for (let secondIndex = firstIndex + 1; secondIndex < mainParts.length; secondIndex += 1) {
        const first = mainParts[firstIndex];
        const second = mainParts[secondIndex];
        if (groupKey(first) === groupKey(second)) continue;
        const a = boundsFor(first);
        const b = boundsFor(second);
        const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left) + collisionGap;
        const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) + collisionGap;
        if (overlapX <= 0 || overlapY <= 0) continue;

        const horizontal = Math.abs(first.x - second.x) >= Math.abs(first.y - second.y) * 0.55;
        if (horizontal) {
          const moving = first.x <= second.x ? second : first;
          const direction = first.x <= second.x ? 1 : -1;
          groupsByKey.get(groupKey(moving)).forEach((part) => {
            part.x = snapToGrid(part.x + direction * overlapX);
          });
        } else {
          const moving = first.y <= second.y ? second : first;
          const direction = first.y <= second.y ? 1 : -1;
          groupsByKey.get(groupKey(moving)).forEach((part) => {
            part.y = snapToGrid(part.y + direction * overlapY);
          });
        }
        moved = true;
        break outer;
      }
    }
    if (!moved) break;
  }


  // Pairwise relaxation can oscillate in dense drawings: moving a busbar away
  // from one sensor may push it into the next sensor, and the following pass
  // moves it back. Finish with deterministic group packing. Each group keeps
  // its internal geometry, while later groups search the nearest grid-aligned
  // offset that clears every already-placed component keepout.
  const boundsOverlapWithGap = (a, b, gap = collisionGap) => (
    Math.min(a.right, b.right) - Math.max(a.left, b.left) + gap > 0 &&
    Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) + gap > 0
  );
  const groupCenter = (members) => ({
    x: members.reduce((sum, part) => sum + Number(part.x || 0), 0) / Math.max(1, members.length),
    y: members.reduce((sum, part) => sum + Number(part.y || 0), 0) / Math.max(1, members.length),
  });
  const orderedGroups = [...groupsByKey.entries()].sort(([firstKey, firstMembers], [secondKey, secondMembers]) => {
    const firstPower = firstKey.startsWith("power-chain:") ? 0 : 1;
    const secondPower = secondKey.startsWith("power-chain:") ? 0 : 1;
    if (firstPower !== secondPower) return firstPower - secondPower;
    const firstCenter = groupCenter(firstMembers);
    const secondCenter = groupCenter(secondMembers);
    return firstCenter.y - secondCenter.y || firstCenter.x - secondCenter.x || firstKey.localeCompare(secondKey);
  });
  const placedParts = [];
  const groupFitsAt = (members, deltaX, deltaY) => members.every((part) => {
    const bounds = boundsFor(part);
    const shifted = {
      left: bounds.left + deltaX,
      right: bounds.right + deltaX,
      top: bounds.top + deltaY,
      bottom: bounds.bottom + deltaY,
    };
    return placedParts.every((placed) => !boundsOverlapWithGap(shifted, boundsFor(placed)));
  });
  const searchStep = GRID_SIZE * 4;
  orderedGroups.forEach(([, members], groupIndex) => {
    let selected = { x: 0, y: 0 };
    if (groupIndex > 0 && !groupFitsAt(members, 0, 0)) {
      selected = null;
      for (let ring = 1; ring <= 96 && !selected; ring += 1) {
        const offsets = [];
        for (let axis = -ring; axis <= ring; axis += 1) {
          offsets.push(
            { x: axis * searchStep, y: -ring * searchStep },
            { x: axis * searchStep, y: ring * searchStep },
          );
          if (Math.abs(axis) < ring) {
            offsets.push(
              { x: -ring * searchStep, y: axis * searchStep },
              { x: ring * searchStep, y: axis * searchStep },
            );
          }
        }
        offsets.sort((a, b) => (
          Math.abs(a.x) + Math.abs(a.y) - (Math.abs(b.x) + Math.abs(b.y)) ||
          Math.abs(a.y) - Math.abs(b.y) ||
          a.y - b.y ||
          a.x - b.x
        ));
        selected = offsets.find((offset) => groupFitsAt(members, offset.x, offset.y)) || null;
      }
    }
    if (selected && (selected.x || selected.y)) {
      members.forEach((part) => {
        part.x = snapToGrid(Number(part.x || 0) + selected.x);
        part.y = snapToGrid(Number(part.y || 0) + selected.y);
      });
    }
    placedParts.push(...members);
  });

  // Recenter the electrical drawing after collision resolution so Fit and the
  // initial viewport do not inherit arbitrary positive-only coordinates.
  const mainBounds = mainParts.reduce((box, part) => {
    // Keep the historic component-origin centering behavior. Routing keepouts
    // are intentionally asymmetric for some IC geometries, but using those
    // bounds for global recentering would move an otherwise unchanged design.
    const size = estimatedPartSize(part);
    const bounds = {
      left: part.x - size.width / 2,
      right: part.x + size.width / 2,
      top: part.y - size.height / 2,
      bottom: part.y + size.height / 2,
    };
    return {
      left: Math.min(box.left, bounds.left),
      right: Math.max(box.right, bounds.right),
      top: Math.min(box.top, bounds.top),
      bottom: Math.max(box.bottom, bounds.bottom),
    };
  }, { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity });
  if (Number.isFinite(mainBounds.left)) {
    const centerX = snapToGrid((mainBounds.left + mainBounds.right) / 2);
    const centerY = snapToGrid((mainBounds.top + mainBounds.bottom) / 2);
    mainParts.forEach((part) => {
      part.x = snapToGrid(part.x - centerX);
      part.y = snapToGrid(part.y - centerY);
    });
  }

  const restoredParts = restoreLockedPartPositions(parts, lockedPositions);
  const byId = new Map(restoredParts.map((part) => [String(part.id), part]));
  const occupied = restoredParts.filter((part) => !isLocalSupportPart(part) && !part.visualOnly).map((part) => {
    const size = estimatedPartSize(part);
    return { x: part.x - size.width / 2, y: part.y - size.height / 2, width: size.width, height: size.height };
  });
  const collides = (candidate) => occupied.some((rect) =>
    candidate.x < rect.x + rect.width + GRID_SIZE * 5 &&
    candidate.x + candidate.width + GRID_SIZE * 5 > rect.x &&
    candidate.y < rect.y + rect.height + GRID_SIZE * 5 &&
    candidate.y + candidate.height + GRID_SIZE * 5 > rect.y
  );
  const addOccupied = (part) => {
    const size = estimatedPartSize(part);
    occupied.push({ x: part.x - size.width / 2, y: part.y - size.height / 2, width: size.width, height: size.height });
  };

  restoredParts
    .filter((part) => isLocalSupportPart(part) && !part.visualOnly)
    .sort((a, b) => String(a.id).localeCompare(String(b.id)))
    .forEach((part, index) => {
      const target = byId.get(String(part.targetPartId || ""));
      if (!target) return;
      const size = estimatedPartSize(part);
      const targetSize = estimatedPartSize(target);
      const maximumDistanceGrid = Math.max(
        5,
        Number(part?.placementConstraints?.maximum_distance_grid || part?.placementConstraints?.maximumDistanceGrid || 10),
      );
      const baseX = targetSize.width / 2 + size.width / 2 + GRID_SIZE * 3;
      const baseY = targetSize.height / 2 + size.height / 2 + GRID_SIZE * 3;
      const slots = [];
      for (let ring = 0; ring < Math.max(2, Math.ceil(maximumDistanceGrid / 2)); ring += 1) {
        const extra = ring * GRID_SIZE * 2;
        slots.push(
          { x: target.x, y: target.y - baseY - extra },
          { x: target.x, y: target.y + baseY + extra },
          { x: target.x - baseX - extra, y: target.y },
          { x: target.x + baseX + extra, y: target.y },
          { x: target.x - baseX - extra, y: target.y - baseY - extra },
          { x: target.x + baseX + extra, y: target.y - baseY - extra },
          { x: target.x - baseX - extra, y: target.y + baseY + extra },
          { x: target.x + baseX + extra, y: target.y + baseY + extra },
        );
      }
      let selected = slots[index % slots.length];
      for (const slot of slots) {
        const candidate = {
          x: slot.x - size.width / 2,
          y: slot.y - size.height / 2,
          width: size.width,
          height: size.height,
        };
        if (!collides(candidate)) {
          selected = slot;
          break;
        }
      }
      part.x = snapToGrid(selected.x);
      part.y = snapToGrid(selected.y);
      addOccupied(part);
    });

  const markerOccupied = restoredParts
    .filter((part) => !part.visualOnly)
    .map((part) => {
      const bounds = boundsFor(part);
      return {
        id: String(part.id || ""),
        x: bounds.left,
        y: bounds.top,
        width: bounds.right - bounds.left,
        height: bounds.bottom - bounds.top,
      };
    });
  const markerCollides = (candidate) => markerOccupied.some((rect) =>
    candidate.x < rect.x + rect.width + GRID_SIZE * 2 &&
    candidate.x + candidate.width + GRID_SIZE * 2 > rect.x &&
    candidate.y < rect.y + rect.height + GRID_SIZE * 2 &&
    candidate.y + candidate.height + GRID_SIZE * 2 > rect.y
  );
  const finalPinTargets = generatedPinTargetMap(restoredParts.filter((part) => !part.visualOnly));

  restoredParts
    .filter((part) => part.visualOnly && part.generatedNetLabel)
    .sort((a, b) => String(a.id).localeCompare(String(b.id)))
    .forEach((part) => {
      const target = byId.get(String(part.targetPartId || ""));
      if (!target) return;
      const targetPin = finalPinTargets.get(String(part.targetPinId || part.anchorPinId || ""));
      const targetSize = estimatedPartSize(target);
      const markerSize = estimatedPartSize(part);
      const isGround = part.type === "gnd";
      const isSignalLabel = part.type === "net_label";
      const direction = isGround ? 1 : -1;
      const siblingIndex = Math.max(0, Number(part.anchorIndex) || 0);

      // Labels belong to a specific electrical endpoint, not merely to a
      // component. Anchor every symbol to the exact generated pin position so
      // a reflow cannot leave a convincing-looking but electrically floating
      // GND/VCC symbol near the wrong pin.
      const anchorX = Number(targetPin?.x);
      const anchorY = Number(targetPin?.y);
      const hasExactAnchor = Number.isFinite(anchorX) && Number.isFinite(anchorY);
      const inferredSide = hasExactAnchor
        ? Math.sign(Number(targetPin?.side) || anchorX - Number(target.x || 0))
        : 0;
      const side = inferredSide || Math.sign(Number(part.anchorSide) || 0);
      const baseAnchorX = hasExactAnchor ? anchorX : Number(target.x || 0);
      const baseAnchorY = hasExactAnchor ? anchorY : Number(target.y || 0);
      const outward = side || (siblingIndex % 2 === 0 ? -1 : 1);
      const horizontalClearance = hasExactAnchor && side
        ? markerSize.width / 2 + GRID_SIZE * 3
        : 0;
      const verticalClearance = markerSize.height / 2 + GRID_SIZE * 2;
      const baseX = hasExactAnchor
        ? baseAnchorX + outward * horizontalClearance
        : baseAnchorX + (siblingIndex - 1) * GRID_SIZE * 9;
      const baseY = hasExactAnchor
        ? baseAnchorY + direction * verticalClearance
        : baseAnchorY + direction * (targetSize.height / 2 + verticalClearance);

      const targetBounds = boundsFor(target);
      const markerMargin = GRID_SIZE * 3;
      const slots = [];
      for (let ring = 0; ring < 12; ring += 1) {
        const step = ring * GRID_SIZE * 4;
        const belowY = targetBounds.bottom + markerSize.height / 2 + markerMargin + step;
        const aboveY = targetBounds.top - markerSize.height / 2 - markerMargin - step;
        const leftX = targetBounds.left - markerSize.width / 2 - markerMargin - step;
        const rightX = targetBounds.right + markerSize.width / 2 + markerMargin + step;
        const preferredVerticalY = direction > 0 ? belowY : aboveY;
        const alternateVerticalY = direction > 0 ? aboveY : belowY;
        const preferredHorizontalX = outward < 0 ? leftX : rightX;
        const alternateHorizontalX = outward < 0 ? rightX : leftX;
        slots.push(
          // Named signal buses read best as short horizontal flags. Power
          // symbols conventionally sit above a supply pin and below a return
          // pin. Both remain anchored to the exact physical endpoint.
          ...(isSignalLabel
            ? [{ x: preferredHorizontalX, y: baseAnchorY }, { x: baseAnchorX, y: preferredVerticalY }]
            : [{ x: baseAnchorX, y: preferredVerticalY }, { x: preferredHorizontalX, y: baseAnchorY }]),
          { x: preferredHorizontalX, y: preferredVerticalY },
          { x: baseAnchorX, y: alternateVerticalY },
          { x: alternateHorizontalX, y: baseAnchorY },
          { x: alternateHorizontalX, y: preferredVerticalY },
        );
      }

      const routeAvoidsOtherComponents = (slot) => {
        if (!hasExactAnchor) return true;
        const positioned = { ...part, x: snapToGrid(slot.x), y: snapToGrid(slot.y) };
        const symbolPin = generatedPartPinTargets(positioned)[0];
        if (!symbolPin) return false;
        const route = routeDirectNetLabelStub(targetPin, symbolPin);
        if (route.length < 2) return false;
        const obstacles = restoredParts
          .filter((candidatePart) => !candidatePart.visualOnly && String(candidatePart.id) !== String(target.id))
          .map((candidatePart) => {
            const bounds = boundsFor(candidatePart);
            return {
              x: bounds.left,
              y: bounds.top,
              width: bounds.right - bounds.left,
              height: bounds.bottom - bounds.top,
            };
          });
        return !route.some((point, index) => index < route.length - 1 && obstacles.some((rect) =>
          orthogonalSegmentIntersectsRect(point, route[index + 1], rect)
        ));
      };

      let selected = null;
      let collisionFreeFallback = null;
      for (const slot of slots) {
        const candidate = {
          x: slot.x - markerSize.width / 2,
          y: slot.y - markerSize.height / 2,
          width: markerSize.width,
          height: markerSize.height,
        };
        if (markerCollides(candidate)) continue;
        if (!collisionFreeFallback) collisionFreeFallback = slot;
        if (routeAvoidsOtherComponents(slot)) {
          selected = slot;
          break;
        }
      }
      // In a dense drawing a short direct stub may not have a collision-free
      // L-shaped path even though the marker itself has a safe location. Keep
      // that safe marker position; the renderer's obstacle router will create
      // the smallest valid orthogonal detour instead of dropping the net.
      selected = selected || collisionFreeFallback || slots[slots.length - 1];
      part.x = snapToGrid(selected.x);
      part.y = snapToGrid(selected.y);
      part.anchorResolved = hasExactAnchor;
      markerOccupied.push({
        x: part.x - markerSize.width / 2,
        y: part.y - markerSize.height / 2,
        width: markerSize.width,
        height: markerSize.height,
      });
    });

  const finalDomains = annotateSchematicDomains(restoredParts.filter((part) => !part.visualOnly), state.traces);
  return {
    ...state,
    schematicParts: restoredParts,
    schematicDomains: finalDomains,
    layoutRevision: Number(state.layoutRevision || 0) + 1,
  };
}

export function schematicValidationFingerprint(state) {
  const safe = serializeSchematicState(state || {});
  const parts = asArray(safe?.schematicParts)
    .filter((part) => !part?.visualOnly)
    .map((part) => ({
      id: part.id,
      architectureNodeId: part.architectureNodeId,
      architectureInstanceId: part.architectureInstanceId,
      architectureQuantity: part.architectureQuantity,
      type: part.type,
      pins: asArray(part.pins).map((pin) => ({
        number: pin?.number,
        label: pin?.label,
        electrical_type: pin?.electrical_type,
      })),
      supportRequirementId: part.supportRequirementId,
    }))
    .sort((a, b) => String(a.id).localeCompare(String(b.id)));
  const traces = asArray(safe?.traces)
    .filter((trace) => !trace?.visualOnly)
    .map((trace) => ({
      pins: asArray(trace.points).map((point) => point?.pinId || ""),
      netId: trace.netId,
      netClass: trace.netClass,
      sourceArchitectureEdgeId: trace.sourceArchitectureEdgeId,
      sourceConductorIndex: trace.sourceConductorIndex,
      supportRequirementId: trace.supportRequirementId,
    }))
    .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
  const renderedRouteIssues = asArray(safe?.renderedRouteIssues)
    .map((issue) => ({
      id: issue?.id || issue?.issue_id || "",
      code: issue?.code || issue?.rule_id || "",
      severity: issue?.severity || "",
      subjectId: issue?.subjectId || issue?.subject_id || "",
      message: issue?.message || "",
      focus: issue?.focus || null,
    }))
    .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
  return JSON.stringify({
    schemaVersion: safe?.schemaVersion,
    parts,
    traces,
    conversionIssues: safe?.conversionIssues || [],
    renderedRouteIssues,
  });
}

export function architectureGraphToSchematicState(nodes = [], edges = [], options = {}) {
  const originalNodes = asArray(nodes).filter((node) => node && typeof node === "object" && node.id);
  const originalEdges = asArray(edges).filter((edge) => edge && typeof edge === "object");
  // AI-authored semantic plans already define the canonical physical symbols.
  // Re-collapsing those parts from the architecture BOM can silently merge or
  // remove valid plan identities (for example a vision computer and a
  // supervision endpoint that share one purchased module). Preserve the plan
  // exactly unless the caller is converting a raw architecture graph.
  const collapsed = options.preserveSemanticParts
    ? { nodes: originalNodes, edges: originalEdges, removedInternalEdgeIds: [] }
    : collapseIntegratedPhysicalNodes(originalNodes, originalEdges, options);
  const expanded = expandRepeatedArchitectureNodes(collapsed.nodes, collapsed.edges);
  const safeNodes = expanded.nodes;
  const safeEdges = expanded.edges;
  const connectedIds = new Set();
  safeEdges.forEach((edge) => {
    if (edge.from) connectedIds.add(String(edge.from));
    if (edge.to) connectedIds.add(String(edge.to));
  });

  const schematicNodes = options.preserveSemanticParts
    ? safeNodes.filter((node) => node?.id && cleanLabel(node?.render_policy || node?.renderPolicy).toLowerCase() !== "omit")
    : safeNodes.filter((node) => isElectricalNode(node, connectedIds));
  const includedIds = new Set(schematicNodes.map((node) => String(node.id)));
  const conversionIssues = [];
  const conductors = [];
  safeEdges.forEach((edge, index) => {
    if (!isElectricalEdge(edge)) return;
    if (!includedIds.has(String(edge.from)) || !includedIds.has(String(edge.to))) {
      conversionIssues.push({
        code: "CONVERSION.MISSING_ENDPOINT_COMPONENT",
        severity: "structural_blockers",
        subjectId: String(edge.id || `edge_${index + 1}`),
        subjectType: "connection",
        message: `Connection ${edgeFallbackLabel(edge, index)} could not be converted because one of its electrical endpoint components is missing.`,
      });
      return;
    }
    const expanded = expandEdgeConductors(edge, index);
    conductors.push(...expanded.conductors);
    conversionIssues.push(...expanded.issues);
  });

  const positions = makeTopologyPositions(schematicNodes, conductors);
  const partByNodeId = new Map();
  const pinInfoByNodeId = new Map();
  const prefixCounts = new Map();

  const schematicParts = schematicNodes.map((node) => {
    const prefix = refPrefix(node);
    const nextCount = (prefixCounts.get(prefix) || 0) + 1;
    prefixCounts.set(prefix, nextCount);
    const partId = `arch_${normalizeSchematicToken(node.id) || `part_${nextCount}`}`;
    const pinEntries = makePinEntries(node, conductors);
    // Raw architecture preview mode historically invented P1/P2 so every box
    // was drawable. Canonical semantic-plan rendering must not mint physical
    // terminals: an unresolved part renders with zero pins instead.
    const usableEntries = pinEntries.length
      ? pinEntries
      : options.preserveSemanticParts
        ? []
        : [
            { label: "P1", display_side: "left", electrical_type: "unspecified" },
            { label: "P2", display_side: "right", electrical_type: "unspecified" },
          ];
    const usedPinNumbers = new Set();
    const pins = usableEntries.map((entry, index) => {
      const requestedNumber = cleanLabel(entry?.original?.number || entry?.number || "");
      let number = requestedNumber || String(index + 1);
      if (usedPinNumbers.has(number)) number = String(index + 1);
      while (usedPinNumbers.has(number)) number = `${number}_${index + 1}`;
      usedPinNumbers.add(number);
      return {
        number,
        label: entry.label,
        name: entry.label,
        function: entry.function || entry.label,
        electrical_type: entry.electrical_type || "unspecified",
        display_side: entry.display_side,
        source_pin_label: entry.label,
        voltageDomain: cleanLabel(entry?.original?.voltage_domain || entry?.original?.voltageDomain),
        protocol: cleanLabel(entry?.original?.protocol),
        aliases: asArray(entry?.original?.aliases).map(cleanLabel).filter(Boolean),
        preferred_aliases: asArray(entry?.original?.preferred_aliases).map(cleanLabel).filter(Boolean),
        catalog_pin: Boolean(entry?.original?.catalog_pin),
        allocatable: entry?.original?.allocatable !== false,
        input_only: Boolean(entry?.original?.input_only),
        reserved: Boolean(entry?.original?.reserved),
        header: cleanLabel(entry?.original?.header),
      };
    });
    const byKey = new Map();
    const byAlias = new Map();
    pins.forEach((pin) => {
      const keyValues = [
        pin.label,
        pin.number,
        pin.function,
        ...asArray(pin.aliases),
        ...asArray(pin.preferred_aliases),
      ];
      keyValues.forEach((value) => {
        const key = normalizeSchematicToken(value);
        if (!key) return;
        if (!byKey.has(key)) byKey.set(key, []);
        if (!byKey.get(key).includes(pin.number)) byKey.get(key).push(pin.number);
        const alias = schematicPinAliasKey(value);
        if (!alias) return;
        if (!byAlias.has(alias)) byAlias.set(alias, []);
        if (!byAlias.get(alias).includes(pin.number)) byAlias.get(alias).push(pin.number);
      });
    });
    pinInfoByNodeId.set(String(node.id), { byKey, byAlias, pins });
    const position = positions.get(String(node.id)) || { x: 0, y: 0 };
    const requestedSymbolType = cleanLabel(node?.schematic_symbol_type || node?.symbol_type).toLowerCase();
    const allowedSymbolTypes = new Set([
      "blank_ic", "datasheet_ic", "connector", "blank_connector", "resistor", "capacitor",
      "inductor", "diode", "led", "pushbutton", "switch", "potentiometer",
    ]);
    const part = {
      id: partId,
      type: allowedSymbolTypes.has(requestedSymbolType) ? requestedSymbolType : "blank_ic",
      label: node.label || node.name || node.id,
      name: node.label || node.name || node.id,
      ref: `${prefix}${nextCount}`,
      pinCount: pins.length,
      pins,
      x: position.x,
      y: position.y,
      architectureNodeId: String(node.sourceArchitectureNodeId || node.id),
      architectureNodeIds: asArray(node.sourceArchitectureNodeIds || node.sourceArchitectureNodeId || node.id).map(String),
      semanticPartIds: asArray(node.semanticPartIds || node.sourceArchitectureNodeIds || node.sourceArchitectureNodeId || node.id).map(String),
      sourceArchitectureNodeId: cleanLabel(node.sourceArchitectureNodeId),
      sourceArchitectureNodeIds: asArray(node.sourceArchitectureNodeIds).map(String),
      sourceComponentIds: asArray(node.source_component_ids || node.source_component_id).map(String),
      physicalPartId: physicalPartKey(node),
      physicalComposite: Boolean(node.physicalComposite),
      architectureInstanceId: String(node.id),
      architectureQuantity: Number(node.source_instance_count || node.architectureQuantity || node.quantity || 1),
      architectureInstanceIndex: Number(node.source_instance_index || node.architectureInstanceIndex || 1),
      architectureType: node.type || "",
      architectureLayer: node.layer || "",
      voltage: node.voltage || "",
      generatedFromArchitecture: true,
      source: cleanLabel(node?.source_kind) === "ai_support_network" ? "inferred_support" : "architecture_component",
      generatedByAi: Boolean(options.aiGenerated || node?.generated_by_ai),
      aiSupportKind: cleanLabel(node?.support_kind),
      aiRationale: cleanLabel(node?.rationale),
      aiEvidenceBasis: cleanLabel(node?.evidence_basis),
      value: cleanLabel(node?.value),
      moduleLevel: isLikelySelfContainedModule(node),
      requiresExternalDecoupling: node?.requires_external_decoupling === true || node?.requiresExternalDecoupling === true,
      pinCatalogId: cleanLabel(node?.pin_catalog_id),
      pinCatalogSource: cleanLabel(node?.pin_catalog_source),
      pinCatalogComplete: Boolean(node?.pin_catalog_complete),
      pinCatalogPinCount: Number(node?.pin_catalog_pin_count || pins.length),
      flexibleGpioMatrix: Boolean(node?.flexible_gpio_matrix),
      powerChainId: cleanLabel(node?.power_chain_id),
      powerChainOrder: Number.isFinite(Number(node?.power_chain_order)) ? Number(node.power_chain_order) : -1,
      topologyRole: cleanLabel(node?.topology_role || node?.topologyRole),
      renderPolicy: cleanLabel(node?.render_policy || node?.renderPolicy),
      targetPartId: cleanLabel(node?.target_part_id || node?.targetPartId),
      targetPinIds: asArray(node?.target_pin_ids || node?.targetPinIds).map(cleanLabel).filter(Boolean),
      supportPinIds: asArray(node?.support_pin_ids || node?.supportPinIds).map(cleanLabel).filter(Boolean),
      localSupportNetIds: asArray(node?.local_support_net_ids || node?.localSupportNetIds).map(cleanLabel).filter(Boolean),
      placementConstraints: node?.placement_constraints && typeof node.placement_constraints === "object"
        ? { ...node.placement_constraints }
        : node?.placementConstraints && typeof node.placementConstraints === "object"
          ? { ...node.placementConstraints }
          : {},
      manufacturer: cleanLabel(node?.manufacturer),
      mpn: cleanLabel(node?.mpn || node?.manufacturer_part_number),
      package: cleanLabel(node?.package || node?.package_name),
      schematicSymbol: node?.schematic_symbol || node?.schematicSymbol || {},
      symbolVerificationStatus: cleanLabel(node?.symbol_verification_status || node?.schematic_symbol_status),
      footprint: node?.footprint || node?.footprint_name || {},
      footprintVerificationStatus: cleanLabel(node?.footprint_verification_status || node?.footprint_status),
      pinPadMap: node?.pin_pad_map || node?.pin_to_pad_mapping || {},
      pinPadMappingStatus: cleanLabel(node?.pin_pad_mapping_status || node?.pin_mapping_status),
      keyRatings: node?.key_ratings || node?.electrical_ratings || node?.ratings || {},
      evidence: node?.evidence || node?.evidence_ids || [],
      evidenceStatus: cleanLabel(node?.evidence_status || node?.verification_status),
      datasheetUrl: cleanLabel(node?.datasheet_url),
      datasheetId: cleanLabel(node?.datasheet_id),
      mechanicalDimensions: node?.mechanical_dimensions || node?.package_dimensions || {},
      lifecycleStatus: cleanLabel(node?.lifecycle_status),
      availabilityStatus: cleanLabel(node?.availability_status),
      pcbBound: typeof node?.pcb_bound === "boolean" ? node.pcb_bound : node?.board_mounted,
      pcbReadiness: node?.pcb_readiness || node?.pcbReadiness || {},
    };
    partByNodeId.set(String(node.id), part);
    return part;
  });

  // Semantic plans refer to target parts by canonical plan ID, while the
  // editable renderer prefixes physical symbol IDs. Resolve that relation once
  // so local support placement can actually find its intended target.
  schematicParts.forEach((part) => {
    const semanticTargetId = cleanLabel(part.targetPartId);
    const renderedTarget = semanticTargetId ? partByNodeId.get(semanticTargetId) : null;
    if (renderedTarget) {
      part.semanticTargetPartId = semanticTargetId;
      part.targetPartId = renderedTarget.id;
    }
  });

  const assignedNets = assignNetIds(conductors);
  const preserveExplicitNetIds = Boolean(options.preserveExplicitNetIds);
  const netIds = conductors.map((conductor, index) => {
    const explicit = cleanLabel(conductor.sourceNetId || conductor.netId || conductor.net_id);
    return preserveExplicitNetIds && explicit ? explicit : assignedNets.ids[index];
  });
  const netClasses = conductors.map((conductor, index) => {
    const explicit = cleanLabel(conductor.netClass || conductor.net_class);
    return preserveExplicitNetIds && explicit ? canonicalNetClass(conductor) : assignedNets.classes[index];
  });
  const laneByEndpointPair = new Map();
  const traces = [];
  conductors.forEach((conductor, index) => {
    const fromPart = partByNodeId.get(String(conductor.from));
    const toPart = partByNodeId.get(String(conductor.to));
    const fromPin = resolvePinNumber(pinInfoByNodeId.get(String(conductor.from)), conductor.from_pin);
    const toPin = resolvePinNumber(pinInfoByNodeId.get(String(conductor.to)), conductor.to_pin);
    if (!fromPart || !toPart || !fromPin.number || !toPin.number) {
      conversionIssues.push({
        code: "CONVERSION.PIN_MAPPING_FAILED",
        severity: "structural_blockers",
        subjectId: conductor.sourceEdgeId,
        subjectType: "connection",
        message: `Connection ${cleanLabel(conductor.label || conductor.sourceEdgeId)} could not be mapped to a unique pair of schematic pins (${cleanLabel(conductor.from_pin)} → ${cleanLabel(conductor.to_pin)}).`,
      });
      return;
    }

    const netId = netIds[index];
    const pairKey = `${fromPart.id}->${toPart.id}`;
    const lane = laneByEndpointPair.get(pairKey) || 0;
    laneByEndpointPair.set(pairKey, lane + 1);
    traces.push({
      points: [
        { pinId: `${fromPart.id}-pin-${fromPin.number}` },
        { pinId: `${toPart.id}-pin-${toPin.number}` },
      ],
      manual: false,
      autoGenerated: true,
      sourceArchitectureEdgeId: conductor.sourceEdgeId,
      sourceConductorIndex: conductor.conductorIndex,
      sourceConductorCount: conductor.conductorCount,
      routeLane: Math.min(lane, 8),
      netId,
      netClass: netClasses[index],
      netKeys: [`NET:${netId}`],
      label: cleanLabel(conductor.short_label || conductor.label || conductor.interface || conductor.wire),
      kind: conductor.kind || conductor.wire_kind || "",
      wireKind: conductor.wire_kind || conductor.kind || "",
      fromArchitectureNodeId: String(
        fromPart.architectureNodeId || conductor.sourceFromNodeId || conductor.from
      ),
      toArchitectureNodeId: String(
        toPart.architectureNodeId || conductor.sourceToNodeId || conductor.to
      ),
      fromArchitectureInstanceId: String(conductor.from),
      toArchitectureInstanceId: String(conductor.to),
      fromPinLabel: cleanLabel(conductor.from_pin),
      toPinLabel: cleanLabel(conductor.to_pin),
      mappingStatus: fromPin.status === "exact" && toPin.status === "exact" ? "exact" : "alias",
      wirelessLink: isNonConductiveRelationship(conductor),
      nonConductiveRelationship: isNonConductiveRelationship(conductor),
      routingHint: cleanLabel(conductor.routingHint || conductor.routing_hint),
      topologyRole: cleanLabel(conductor.topologyRole || conductor.topology_role),
      renderPolicy: cleanLabel(conductor.renderPolicy || conductor.render_policy),
      criticalRoute: Boolean(conductor.criticalRoute || conductor.critical_route),
      requiredRenderedRoute: Boolean(conductor.requiredRenderedRoute || conductor.required_rendered_route),
      supportPartId: cleanLabel(conductor.supportPartId || conductor.support_part_id),
      targetPartId: cleanLabel(conductor.targetPartId || conductor.target_part_id),
      powerChainId: cleanLabel(conductor.powerChainId || conductor.power_chain_id),
      powerChainIndex: Number.isFinite(Number(conductor.powerChainIndex ?? conductor.power_chain_index))
        ? Number(conductor.powerChainIndex ?? conductor.power_chain_index)
        : -1,
    });
  });

  const netPriority = (trace) => {
    if (trace.netClass === "GND") return 0;
    if (/^(VBAT|VBUS|VCC|VDD|VIN|VOUT|\d)/.test(String(trace.netClass || ""))) return 1;
    return 2;
  };
  traces.sort((a, b) =>
    netPriority(a) - netPriority(b) ||
    String(a.netId || "").localeCompare(String(b.netId || "")) ||
    String(a.sourceArchitectureEdgeId || "").localeCompare(String(b.sourceArchitectureEdgeId || "")) ||
    Number(a.sourceConductorIndex || 0) - Number(b.sourceConductorIndex || 0),
  );

  const sourceNodeMap = new Map();
  schematicNodes.forEach((node) => {
    const sourceId = String(node.sourceArchitectureNodeId || node.id);
    if (sourceNodeMap.has(sourceId)) return;
    sourceNodeMap.set(sourceId, {
      id: sourceId,
      label: cleanLabel(node.label || node.name || sourceId).replace(/\s+\d+$/, ""),
      type: cleanLabel(node.type),
      layer: cleanLabel(node.layer),
      quantity: Number(node.architectureQuantity || node.quantity || 1),
      pins: asArray(node.pins).map((pin, index) => pinLabel(pin, `P${index + 1}`)),
    });
  });
  const sourceGraph = {
    nodes: [...sourceNodeMap.values()],
    edges: conductors.map((edge, index) => ({
      id: edge.sourceEdgeId,
      conductorIndex: edge.conductorIndex,
      conductorCount: edge.conductorCount,
      from: String(edge.sourceFromNodeId || partByNodeId.get(String(edge.from))?.architectureNodeId || edge.from),
      to: String(edge.sourceToNodeId || partByNodeId.get(String(edge.to))?.architectureNodeId || edge.to),
      from_pin: cleanLabel(edge.from_pin),
      to_pin: cleanLabel(edge.to_pin),
      label: cleanLabel(edge.label || edge.short_label || edge.interface),
      kind: cleanLabel(edge.kind || edge.wire_kind),
      netId: netIds[index],
      sourceNetId: cleanLabel(edge.sourceNetId || edge.netId || edge.net_id),
      nonConductiveRelationship: isNonConductiveRelationship(edge),
    })),
  };

  const initialState = {
    schemaVersion: 9,
    layoutEngineVersion: 5,
    visualNetLabelMode: options.useVisualNetLabels === false ? "off" : "auto",
    visualNetLabelVersion: 3,
    generatedByAi: Boolean(options.aiGenerated),
    schematicGenerationMode: options.aiGenerated ? "ai_semantic_netlist" : "architecture_projection",
    zoom: Number.isFinite(options.zoom) ? options.zoom : 0.9,
    offset: { x: 0, y: 0 },
    nanoPos: { x: -2400, y: 0 },
    uploadedComponent: {
      id: "sensor-1",
      ref: "U0",
      name: "",
      type: "Sensor",
      protocols: [],
      pins: [],
      x: 2400,
      y: 0,
    },
    mode: "select",
    traces,
    strapTraces: [],
    schematicParts,
    partsPalettePos: { x: 24, y: 110 },
    nextPartId: schematicParts.length + 1,
    generatedFromArchitecture: true,
    sourceArchitectureTitle: String(options.title || ""),
    sourceGraph,
    conversionIssues,
    generatedAt: Date.now(),
    connectionData: {
      source: "architecture",
      architectureTitle: String(options.title || ""),
      edgeCount: traces.length,
      sourceEdgeCount: conductors.length,
      componentCount: schematicParts.length,
      netCount: new Set(netIds).size,
      conversionIssueCount: conversionIssues.length,
      collapsedPhysicalPartCount: schematicNodes.filter((node) => node.physicalComposite).length,
      internalConnectionCount: collapsed.removedInternalEdgeIds.length,
      canonicalNetIdsPreserved: preserveExplicitNetIds,
    },
  };
  return options.useVisualNetLabels === false
    ? reflowSchematicState(stripGeneratedNetLabels(initialState))
    : reflowSchematicState(addVisualNetLabels(initialState));
}

export function schematicStateHasGeneratedContent(state) {
  return Boolean(
    state?.generatedFromArchitecture ||
      (Array.isArray(state?.schematicParts) && state.schematicParts.length) ||
      (Array.isArray(state?.traces) && state.traces.length),
  );
}

function supportNetClass(netId, fallback = "SIGNAL") {
  const value = String(netId || "").trim();
  if (!value) return fallback;
  return value.split(":", 1)[0] || fallback;
}

function supportRef(parts, prefix) {
  const used = new Set(
    asArray(parts)
      .map((part) => String(part?.ref || "").trim().toUpperCase())
      .filter(Boolean),
  );
  let index = 1;
  while (used.has(`${prefix}${index}`)) index += 1;
  return `${prefix}${index}`;
}

function supportPlacement(targetPart, requirement, siblingIndex) {
  const baseX = Number(targetPart?.x) || 0;
  const baseY = Number(targetPart?.y) || 0;
  const slots = [
    { x: -GRID_SIZE * 20, y: -GRID_SIZE * 14 },
    { x: GRID_SIZE * 20, y: -GRID_SIZE * 14 },
    { x: -GRID_SIZE * 20, y: GRID_SIZE * 14 },
    { x: GRID_SIZE * 20, y: GRID_SIZE * 14 },
    { x: 0, y: GRID_SIZE * 22 },
    { x: 0, y: -GRID_SIZE * 22 },
  ];
  const slot = slots[siblingIndex % slots.length];
  const ring = Math.floor(siblingIndex / slots.length);
  return {
    x: snapToGrid(baseX + slot.x + ring * GRID_SIZE * 8),
    y: snapToGrid(baseY + slot.y + ring * GRID_SIZE * 8),
  };
}

function makeSupportTrace({
  requirement,
  supportPartId,
  supportPin,
  targetPin,
  netId,
  label,
  netClass,
  branch,
}) {
  return {
    points: [
      { pinId: `${supportPartId}-pin-${supportPin}` },
      { pinId: targetPin },
    ],
    manual: false,
    autoGenerated: true,
    generatedSupport: true,
    supportRequirementId: requirement.id,
    supportKind: requirement.kind,
    targetPartId: requirement.targetPartId || "",
    routeLane: branch,
    netId,
    netClass: netClass || supportNetClass(netId),
    netKeys: netId ? [`NET:${netId}`] : [],
    label,
    kind: requirement.kind === "pullup" ? "signal" : "power",
    wireKind: requirement.kind === "pullup" ? "signal" : "power",
    mappingStatus: "support_inferred",
  };
}

/**
 * Merge backend-inferred generic support networks into an editable schematic.
 * The function is deterministic and idempotent: the same requirement ID can
 * never create duplicate parts or traces across autosave/validation cycles.
 */
export function applySchematicSupportRequirements(state, rawRequirements = []) {
  if (!state || typeof state !== "object") {
    return { state, addedCount: 0, addedRequirementIds: [] };
  }

  const requirements = asArray(rawRequirements).filter(
    (requirement) => requirement && typeof requirement === "object" && requirement.id,
  );
  if (!requirements.length) {
    return { state, addedCount: 0, addedRequirementIds: [] };
  }

  const parts = asArray(state.schematicParts).map((part) => ({ ...part }));
  const traces = asArray(state.traces).map(serializeSchematicTrace).filter(Boolean);
  const applied = new Set(asArray(state.supportRequirementIds).map(String));
  parts.forEach((part) => {
    if (part?.supportRequirementId) applied.add(String(part.supportRequirementId));
  });

  const partById = new Map(parts.map((part) => [String(part.id), part]));
  const netsByPinId = new Map();
  traces.forEach((trace) => {
    const netId = cleanLabel(trace?.netId);
    if (!netId) return;
    asArray(trace?.points).forEach((point) => {
      const pinId = cleanLabel(point?.pinId);
      if (!pinId) return;
      if (!netsByPinId.has(pinId)) netsByPinId.set(pinId, new Set());
      netsByPinId.get(pinId).add(netId);
    });
  });
  const hasEquivalentSupportPart = (requirement) => {
    const expectedType = requirement.kind === "pullup" ? "resistor" : "capacitor";
    const expectedNets = requirement.kind === "pullup"
      ? [cleanLabel(requirement.signalNetId), cleanLabel(requirement.supplyNetId)]
      : [cleanLabel(requirement.positiveNetId), cleanLabel(requirement.returnNetId)];
    if (expectedNets.some((netId) => !netId)) return false;
    return parts.some((part) => {
      if (cleanLabel(part?.type).toLowerCase() !== expectedType) return false;
      const connectedNets = new Set();
      asArray(part?.pins).forEach((pin, index) => {
        const number = cleanLabel(pin?.number || index + 1);
        netsByPinId.get(`${part.id}-pin-${number}`)?.forEach((netId) => connectedNets.add(netId));
      });
      return expectedNets.every((netId) => connectedNets.has(netId));
    });
  };
  const siblingCounts = new Map();
  const addedRequirementIds = [];

  requirements.forEach((requirement) => {
    const requirementId = String(requirement.id);
    if (applied.has(requirementId)) return;
    if (hasEquivalentSupportPart(requirement)) {
      applied.add(requirementId);
      return;
    }
    const targetPart = partById.get(String(requirement.targetPartId || ""));
    if (!targetPart) return;

    const targetKey = String(targetPart.id);
    const siblingIndex = siblingCounts.get(targetKey) || 0;
    siblingCounts.set(targetKey, siblingIndex + 1);
    const position = supportPlacement(targetPart, requirement, siblingIndex);
    const normalizedId = normalizeSchematicToken(requirementId) || `support_${parts.length + 1}`;
    const supportPartId = `support_${normalizedId}`;
    if (partById.has(supportPartId)) {
      applied.add(requirementId);
      return;
    }

    const isPullup = requirement.kind === "pullup";
    const partType = isPullup ? "resistor" : "capacitor";
    const prefix = isPullup ? "R" : "C";
    const part = {
      id: supportPartId,
      type: partType,
      label: String(requirement.label || (isPullup ? "4.7 kOhm" : "100 nF")),
      name: isPullup ? "Inferred pull-up resistor" : "Inferred decoupling capacitor",
      ref: supportRef(parts, prefix),
      pinCount: 2,
      pins: [
        { number: "A", label: "A", name: "A", electrical_type: "passive" },
        { number: "B", label: "B", name: "B", electrical_type: "passive" },
      ],
      x: position.x,
      y: position.y,
      generatedSupport: true,
      autoSupport: true,
      source: "inferred_support",
      supportRequirementId: requirementId,
      supportKind: requirement.kind,
      targetPartId: targetPart.id,
      targetPartLabel: requirement.targetPartLabel || targetPart.label || targetPart.name || targetPart.id,
      supportReason: requirement.reason || "",
      supportVerification: requirement.verification || "",
    };

    const nextTraces = isPullup
      ? [
          makeSupportTrace({
            requirement,
            supportPartId,
            supportPin: "A",
            targetPin: requirement.signalPinId,
            netId: requirement.signalNetId,
            netClass: supportNetClass(requirement.signalNetId),
            label: `${part.label} pull-up signal`,
            branch: siblingIndex * 2,
          }),
          makeSupportTrace({
            requirement,
            supportPartId,
            supportPin: "B",
            targetPin: requirement.supplyPinId,
            netId: requirement.supplyNetId,
            netClass: supportNetClass(requirement.supplyNetId, "POWER"),
            label: `${part.label} pull-up rail`,
            branch: siblingIndex * 2 + 1,
          }),
        ]
      : [
          makeSupportTrace({
            requirement,
            supportPartId,
            supportPin: "A",
            targetPin: requirement.positivePinId,
            netId: requirement.positiveNetId,
            netClass: supportNetClass(requirement.positiveNetId, "POWER"),
            label: `${part.label} bypass supply`,
            branch: siblingIndex * 2,
          }),
          makeSupportTrace({
            requirement,
            supportPartId,
            supportPin: "B",
            targetPin: requirement.returnPinId,
            netId: requirement.returnNetId,
            netClass: supportNetClass(requirement.returnNetId, "GND"),
            label: `${part.label} bypass return`,
            branch: siblingIndex * 2 + 1,
          }),
        ];

    if (nextTraces.some((trace) => !trace.points[1]?.pinId || !trace.netId)) return;
    parts.push(part);
    partById.set(part.id, part);
    traces.push(...nextTraces);
    applied.add(requirementId);
    addedRequirementIds.push(requirementId);
  });

  if (!addedRequirementIds.length) {
    return { state, addedCount: 0, addedRequirementIds: [] };
  }

  const nextState = {
    ...state,
    schemaVersion: Math.max(Number(state.schemaVersion) || 0, 8),
    layoutEngineVersion: 4,
    schematicParts: parts,
    traces,
    supportRequirementIds: [...applied],
    supportGeneratedAt: Date.now(),
    connectionData: {
      ...(state.connectionData || {}),
      supportComponentCount: parts.filter((part) => part.generatedSupport).length,
      supportRequirementCount: applied.size,
      edgeCount: traces.length,
    },
  };

  return {
    state: reflowSchematicState(
      generatedNetLabelMode(nextState) === "off"
        ? stripGeneratedNetLabels(nextState)
        : addVisualNetLabels(nextState),
    ),
    addedCount: addedRequirementIds.length,
    addedRequirementIds,
  };
}

function semanticEndpointPinId(part, endpoint) {
  if (!part || !endpoint) return "";
  // The rendered editor may renumber generated/quantity-expanded terminals
  // while preserving their semantic labels. Prefer a unique label/function
  // match before the backend's pre-render numeric index. Catalog-backed parts
  // with repeated labels (for example two Raspberry Pi 5 V header pins) still
  // fall back to the compiler-selected physical number.
  const requestedNumber = cleanLabel(endpoint.pin_number);
  const requestedLabel = cleanLabel(endpoint.pin);
  const requestedLabelToken = normalizeSchematicToken(requestedLabel);
  const pins = asArray(part.pins);
  const labelMatches = requestedLabelToken
    ? pins.filter((pin) => [pin?.label, pin?.name, pin?.function, ...asArray(pin?.aliases)]
      .some((value) => normalizeSchematicToken(value) === requestedLabelToken))
    : [];
  if (labelMatches.length === 1) {
    return `${part.id}-pin-${cleanLabel(labelMatches[0].number)}`;
  }
  const exactNumber = requestedNumber
    ? pins.find((pin) => cleanLabel(pin?.number) === requestedNumber)
    : null;
  if (exactNumber) return `${part.id}-pin-${cleanLabel(exactNumber.number)}`;
  const requestedTokens = new Set([requestedNumber, requestedLabel]
    .map(normalizeSchematicToken)
    .filter(Boolean));
  const alias = pins.find((pin) => {
    const values = [pin?.number, pin?.label, pin?.name, pin?.function, ...asArray(pin?.aliases)];
    return values.some((value) => requestedTokens.has(normalizeSchematicToken(value)));
  });
  if (!alias) return "";
  return `${part.id}-pin-${cleanLabel(alias.number)}`;
}

function semanticIssue(code, message, subjectId, subjectType = "net", focus = {}, evidence = {}) {
  return {
    code,
    rule_id: code,
    severity: "structural_blockers",
    subjectId,
    subject_id: subjectId,
    subjectType,
    subject_type: subjectType,
    message,
    focus,
    evidence,
  };
}

/**
 * Materialize any canonical endpoint that survived compilation but was omitted
 * by the renderer's pairwise presentation segments. The canonical semantic
 * netlist is authoritative, so this repair does not invent connectivity: it
 * adds the smallest explicit editable branch needed to place every resolved pin
 * on its declared net before the commit gate runs.
 */
export function repairRenderedSemanticEndpointCoverage(state = {}, plan = {}) {
  // Historical behavior added conductive traces when layout omitted a canonical
  // endpoint. That made the renderer a topology-repair authority. SemanticNet
  // is now the only connectivity authority, so rendering must fail closed and
  // let validateRenderedSemanticEquivalence report the omission instead.
  return {
    ...state,
    semanticEndpointRepairs: [],
    connectionData: {
      ...(state?.connectionData || {}),
      semanticEndpointRepairCount: 0,
      rendererTopologyRepairDisabled: true,
    },
  };
}


/**
 * Prove that the editable drawing still represents the backend semantic plan.
 * This is intentionally independent from route geometry: it checks stable net
 * identity, endpoint membership, explicit local-support routes, and placement
 * affinity before a generated schematic is committed to the workspace.
 */
export function validateRenderedSemanticEquivalence(state = {}, plan = {}) {
  const physicalParts = asArray(state?.schematicParts).filter((part) => part && !part.visualOnly);
  const partBySemanticId = new Map();
  physicalParts.forEach((part) => {
    // A single rendered symbol may intentionally represent several canonical
    // semantic parts when multiple functional architecture nodes map to one
    // purchased physical module. Register every preserved alias instead of
    // only the merged renderer ID, otherwise valid composite modules appear to
    // have vanished from the generated schematic.
    const semanticIds = [
      part.architectureInstanceId,
      part.semanticPartId,
      part.architectureNodeId,
      part.sourceArchitectureNodeId,
      ...asArray(part.semanticPartIds),
      ...asArray(part.architectureNodeIds),
      ...asArray(part.sourceArchitectureNodeIds),
      ...asArray(part.sourceComponentIds),
      ...asArray(part.source_component_ids),
    ].map(cleanLabel).filter(Boolean);
    semanticIds.forEach((semanticId) => {
      if (!partBySemanticId.has(semanticId)) partBySemanticId.set(semanticId, part);
    });
  });
  const logicalTraces = asArray(state?.traces).filter((trace) => trace && !trace.visualOnly && !trace.nonConductiveRelationship && !trace.wirelessLink);
  // Expand each rendered terminal into all stable semantic aliases carried by
  // its physical symbol. Composite modules can merge several canonical parts
  // into one editable symbol; exact string comparison alone incorrectly
  // reports a missing endpoint even when the correct physical pin is wired.
  const pinAliases = new Map();
  physicalParts.forEach((part) => {
    const semanticIds = [
      part.id,
      part.architectureInstanceId,
      part.semanticPartId,
      part.architectureNodeId,
      part.sourceArchitectureNodeId,
      ...asArray(part.semanticPartIds),
      ...asArray(part.architectureNodeIds),
      ...asArray(part.sourceArchitectureNodeIds),
      ...asArray(part.sourceComponentIds),
      ...asArray(part.source_component_ids),
    ].map(cleanLabel).filter(Boolean);
    asArray(part.pins).forEach((pin) => {
      const number = cleanLabel(pin?.number);
      if (!number) return;
      const actual = `${part.id}-pin-${number}`;
      const aliases = new Set([actual]);
      semanticIds.forEach((semanticId) => aliases.add(`${semanticId}-pin-${number}`));
      pinAliases.set(actual, aliases);
    });
  });
  const pinsByNetId = new Map();
  const actualPinsByNetId = new Map();
  logicalTraces.forEach((trace) => {
    const netId = cleanLabel(trace.netId);
    if (!netId) return;
    if (!pinsByNetId.has(netId)) pinsByNetId.set(netId, new Set());
    if (!actualPinsByNetId.has(netId)) actualPinsByNetId.set(netId, new Set());
    asArray(trace.points).forEach((point) => {
      const pinId = cleanLabel(point?.pinId);
      if (!pinId) return;
      actualPinsByNetId.get(netId).add(pinId);
      const aliases = pinAliases.get(pinId);
      if (aliases) aliases.forEach((alias) => pinsByNetId.get(netId).add(alias));
      else pinsByNetId.get(netId).add(pinId);
    });
  });

  const issues = [];
  const canonicalNetIds = new Set(asArray(plan?.nets).map((net) => cleanLabel(net?.id)).filter(Boolean));
  asArray(plan?.parts).forEach((semanticPart) => {
    const partId = cleanLabel(semanticPart?.id);
    if (partId && !partBySemanticId.has(partId)) {
      issues.push(semanticIssue(
        "SCHEMATIC.SEMANTIC_PART_MISSING",
        `Semantic part ${partId} is missing from the rendered schematic.`,
        partId,
        "component",
        { kind: "component", architectureInstanceId: partId },
      ));
    }
  });

  asArray(plan?.nets).forEach((net) => {
    const netId = cleanLabel(net?.id);
    if (!netId) return;
    const renderedPins = pinsByNetId.get(netId) || new Set();
    const expectedPhysicalPins = new Set();
    asArray(net?.endpoints).forEach((endpoint) => {
      const semanticPartId = cleanLabel(endpoint?.part_id);
      const renderedPart = partBySemanticId.get(semanticPartId);
      if (!renderedPart) return;
      const pinId = semanticEndpointPinId(renderedPart, endpoint);
      if (pinId) expectedPhysicalPins.add(pinId);
      if (!pinId) {
        issues.push(semanticIssue(
          "SCHEMATIC.SEMANTIC_ENDPOINT_UNRESOLVED",
          `Net ${netId} endpoint ${semanticPartId}:${cleanLabel(endpoint?.pin_number || endpoint?.pin)} could not be resolved to a rendered pin.`,
          `${netId}:${semanticPartId}`,
          "pin",
          { kind: "component", partId: renderedPart.id, netId },
        ));
      } else if (!renderedPins.has(pinId)) {
        issues.push(semanticIssue(
          "SCHEMATIC.SEMANTIC_ENDPOINT_NOT_RENDERED",
          `Net ${netId} does not include its required rendered endpoint ${pinId}.`,
          `${netId}:${pinId}`,
          "pin",
          { kind: "pin", pinId, partId: renderedPart.id, netId },
        ));
      }
    });

    // Rendering may route or label a canonical net, but it may not attach an
    // additional physical pin. Any extra terminal changes electrical topology
    // and must be rejected rather than normalized into the drawing.
    const actualRenderedPins = actualPinsByNetId.get(netId) || new Set();
    actualRenderedPins.forEach((pinId) => {
      if (!expectedPhysicalPins.has(pinId)) {
        issues.push(semanticIssue(
          "SCHEMATIC.EXTRA_RENDERED_CONNECTIVITY",
          `Rendered net ${netId} contains extra physical endpoint ${pinId} that is absent from the canonical SemanticNet.`,
          `${netId}:${pinId}`,
          "pin",
          { kind: "pin", pinId, netId },
        ));
      }
    });

    asArray(net?.render_segments).forEach((segment) => {
      const fromPart = partBySemanticId.get(cleanLabel(segment?.from_part_id));
      const toPart = partBySemanticId.get(cleanLabel(segment?.to_part_id));
      const fromPinId = semanticEndpointPinId(fromPart, {
        pin: segment?.from_pin,
        pin_number: segment?.from_pin_number,
      });
      const toPinId = semanticEndpointPinId(toPart, {
        pin: segment?.to_pin,
        pin_number: segment?.to_pin_number,
      });
      const matchingTrace = logicalTraces.find((trace) => {
        if (cleanLabel(trace.netId) !== netId || trace.renderAsNetLabel) return false;
        const endpoints = new Set(asArray(trace.points).map((point) => cleanLabel(point?.pinId)).filter(Boolean));
        return endpoints.has(fromPinId) && endpoints.has(toPinId);
      });
      if (!fromPinId || !toPinId || !matchingTrace) {
        issues.push(semanticIssue(
          "SCHEMATIC.LOCAL_SUPPORT_ROUTE_MISSING",
          `Local support route on ${netId} must remain an explicit visible wire between ${cleanLabel(segment?.from_part_id)} and ${cleanLabel(segment?.to_part_id)}.`,
          cleanLabel(segment?.id) || `${netId}:local_support`,
          "connection",
          { kind: "net", netId, partIds: [fromPart?.id, toPart?.id].filter(Boolean) },
          { fromPinId, toPinId },
        ));
      }
    });
  });

  asArray(plan?.parts).forEach((semanticPart) => {
    if (cleanLabel(semanticPart?.topology_role).toLowerCase() !== "local_parallel_support") return;
    const support = partBySemanticId.get(cleanLabel(semanticPart?.id));
    const target = partBySemanticId.get(cleanLabel(semanticPart?.target_part_id));
    if (!support || !target) {
      issues.push(semanticIssue(
        "SCHEMATIC.LOCAL_SUPPORT_TARGET_MISSING",
        `Local support part ${cleanLabel(semanticPart?.id)} has no rendered target ${cleanLabel(semanticPart?.target_part_id)}.`,
        cleanLabel(semanticPart?.id),
        "component",
      ));
      return;
    }
    const supportBounds = generatedPartRoutingBounds(support);
    const targetBounds = generatedPartRoutingBounds(target);
    const gapX = Math.max(0, targetBounds.left - supportBounds.right, supportBounds.left - targetBounds.right);
    const gapY = Math.max(0, targetBounds.top - supportBounds.bottom, supportBounds.top - targetBounds.bottom);
    const distanceGrid = Math.hypot(gapX, gapY) / GRID_SIZE;
    const maxDistance = Math.max(1, Number(semanticPart?.placement_constraints?.maximum_distance_grid || 10));
    if (distanceGrid > maxDistance) {
      issues.push(semanticIssue(
        "SCHEMATIC.PHYSICAL_AFFINITY_VIOLATED",
        `${cleanLabel(support.label || support.id)} is ${distanceGrid.toFixed(1)} grid units from its target ${cleanLabel(target.label || target.id)}; the maximum is ${maxDistance}.`,
        cleanLabel(semanticPart?.id),
        "component",
        { kind: "component", partId: support.id, targetPartId: target.id },
        { distance_grid: distanceGrid, maximum_distance_grid: maxDistance },
      ));
    }
  });

  logicalTraces.forEach((trace) => {
    const netId = cleanLabel(trace.netId);
    const sourceNetId = cleanLabel(trace.aiSourceNetId || trace.sourceNetId);
    if (sourceNetId && netId !== sourceNetId) {
      issues.push(semanticIssue(
        "SCHEMATIC.NET_ID_CHANGED_DURING_RENDER",
        `Canonical net ${sourceNetId} was rendered as ${netId}.`,
        sourceNetId,
        "net",
        { kind: "net", netId },
        { canonical_net_id: sourceNetId, rendered_net_id: netId },
      ));
    } else if (netId && canonicalNetIds.size && !canonicalNetIds.has(netId)) {
      issues.push(semanticIssue(
        "SCHEMATIC.UNKNOWN_RENDERED_NET",
        `Rendered AI net ${netId} is not present in the canonical semantic plan.`,
        netId,
        "net",
        { kind: "net", netId },
      ));
    }
  });

  const deduped = [];
  const seen = new Set();
  issues.forEach((issue) => {
    const key = `${issue.code}:${issue.subjectId}:${issue.message}`;
    if (seen.has(key)) return;
    seen.add(key);
    deduped.push(issue);
  });
  return {
    valid: deduped.length === 0,
    issues: deduped,
    canonicalNetCount: canonicalNetIds.size,
    renderedLogicalNetCount: pinsByNetId.size,
  };
}

/**
 * Render an AI-authored semantic schematic plan into Maverick's editable state.
 * The model owns parts, exact pin memberships, shared nets, and support networks.
 * This function only converts that validated semantic plan into symbols, layout,
 * and orthogonal routes; it does not infer circuit topology.
 */
export function aiSchematicPlanToState(plan = {}, architecture = {}, options = {}) {
  const safePlan = plan && typeof plan === "object" ? plan : {};
  const safeArchitecture = architecture && typeof architecture === "object" ? architecture : {};
  const architectureComponents = new Map(
    asArray(safeArchitecture.components)
      .filter((component) => component && component.id)
      .map((component) => [String(component.id), component]),
  );
  const architectureConnections = new Map(
    asArray(safeArchitecture.connections)
      .filter((connection) => connection && connection.id)
      .map((connection) => [String(connection.id), connection]),
  );

  const planParts = asArray(safePlan.parts).filter((part) => part && part.id);
  const planPartById = new Map(planParts.map((part) => [String(part.id), part]));
  const sourceIdsByPartId = new Map(planParts.map((part) => [
    String(part.id),
    new Set([
      ...asArray(part.source_component_ids).map(String),
      String(part.source_component_id || ""),
    ].filter(Boolean)),
  ]));
  const chainMetaByPartId = new Map();

  // A semantic net can also carry an auxiliary branch (for example a fuse
  // output feeding both the contactor main terminal and its low-current coil
  // circuit).  Use the compiler's per-connection side table rather than
  // requiring a two-endpoint net, otherwise the rendered layout loses the
  // physical order of the actual protected power chain.
  asArray(safePlan.nets)
    .flatMap((net) => asArray(net?.power_chain_segments))
    .filter((segment) => cleanLabel(segment?.power_chain_id) && Number.isFinite(Number(segment?.power_chain_index)))
    .sort((a, b) => Number(a.power_chain_index) - Number(b.power_chain_index))
    .forEach((segment) => {
      const chainId = cleanLabel(segment.power_chain_id);
      const index = Number(segment.power_chain_index);
      const fromId = String(segment.from_part_id || "");
      const toId = String(segment.to_part_id || "");
      if (fromId && !chainMetaByPartId.has(fromId)) chainMetaByPartId.set(fromId, { chainId, order: index });
      if (toId) chainMetaByPartId.set(toId, { chainId, order: index + 1 });
    });
  asArray(safePlan.nets)
    .filter((net) => cleanLabel(net?.power_chain_id) && Number.isFinite(Number(net?.power_chain_index)))
    .sort((a, b) => Number(a.power_chain_index) - Number(b.power_chain_index))
    .forEach((net) => {
      const endpoints = asArray(net?.endpoints).filter((endpoint) => endpoint?.part_id);
      if (endpoints.length !== 2) return;
      const chainId = cleanLabel(net.power_chain_id);
      const index = Number(net.power_chain_index);
      const fromId = String(endpoints[0].part_id);
      const toId = String(endpoints[1].part_id);
      if (!chainMetaByPartId.has(fromId)) chainMetaByPartId.set(fromId, { chainId, order: index });
      if (!chainMetaByPartId.has(toId)) chainMetaByPartId.set(toId, { chainId, order: index + 1 });
    });
  const endpointPinReference = (endpoint) => {
    const part = planPartById.get(String(endpoint?.part_id || ""));
    const requestedNumber = cleanLabel(endpoint?.pin_number);
    const requestedLabel = cleanLabel(endpoint?.pin);
    const partPins = asArray(part?.pins);
    const requestedLabelToken = normalizeSchematicToken(requestedLabel);

    const labelMatches = requestedLabelToken
      ? partPins.filter((pin) => [
          pin?.label,
          pin?.name,
          pin?.function,
          ...asArray(pin?.aliases),
          ...asArray(pin?.preferred_aliases),
        ].some((value) => normalizeSchematicToken(value) === requestedLabelToken))
      : [];
    const exactNumberPin = requestedNumber
      ? partPins.find((pin) => cleanLabel(pin?.number || pin?.pin_number || pin?.id) === requestedNumber)
      : null;

    // Prefer the human endpoint label when it identifies one terminal. Quantity
    // projection can temporarily retain both an original numeric pin and one
    // same-label architecture-extension pin; when exactly one duplicate uses
    // the label itself as its number, the label remains the stable identity and
    // the editor will collapse the duplicate safely.
    const labelIdentityMatches = requestedLabelToken
      ? labelMatches.filter((pin) => normalizeSchematicToken(pin?.number) === requestedLabelToken)
      : [];
    if (requestedLabel && (
      labelMatches.length === 1
      || (labelMatches.length > 1 && labelIdentityMatches.length === 1)
    )) return requestedLabel;

    // When a partial catalog exposes repeated labels (Raspberry Pi H1-2 and
    // H1-4 are both 5V), the compiler-selected physical number is the only
    // unambiguous identity. Use it whenever that exact terminal exists.
    if (exactNumberPin) return requestedNumber;

    // Complete catalogs may use a physical number whose label is absent from
    // the reduced symbol. Otherwise preserve the label-first generated-symbol
    // fallback used by legacy plans.
    return cleanLabel(
      part?.pin_catalog_complete
        ? (requestedNumber || requestedLabel)
        : (requestedLabel || requestedNumber),
    );
  };
  const nodes = planParts.map((part) => {
    const sourceId = asArray(part.source_component_ids)[0] || part.source_component_id || "";
    const source = architectureComponents.get(String(sourceId)) || {};
    // Semantic plans own physical terminal identity. Never fall back to
    // architecture-authored pin text when a canonical part has no resolved
    // PhysicalTerminal entries; the symbol may remain visibly incomplete.
    const pins = asArray(part.pins);
    return {
      ...source,
      id: String(part.id),
      label: cleanLabel(part.label || source.label || source.name || part.id),
      name: cleanLabel(part.label || source.name || source.label || part.id),
      type: cleanLabel(source.type || part.symbol_type || "Other"),
      layer: cleanLabel(source.layer || part.placement_group || "functional"),
      role: cleanLabel(part.role || source.role || source.description),
      voltage: cleanLabel(part.value || source.voltage),
      pins,
      quantity: 1,
      schematic_symbol_type: cleanLabel(part.symbol_type || "blank_ic").toLowerCase(),
      source_kind: cleanLabel(part.source_kind),
      support_kind: cleanLabel(part.support_kind),
      rationale: cleanLabel(part.rationale),
      evidence_basis: cleanLabel(part.evidence_basis),
      value: cleanLabel(part.value),
      sourceArchitectureNodeId: sourceId || String(part.id),
      source_component_id: cleanLabel(part.source_component_id || sourceId),
      source_component_ids: asArray(part.source_component_ids).map(String),
      source_instance_id: cleanLabel(part.source_instance_id),
      source_instance_index: Number(part.source_instance_index || 0),
      source_instance_count: Number(part.source_instance_count || 1),
      quantity_parent_id: cleanLabel(part.quantity_parent_id || sourceId),
      generated_by_ai: true,
      verification_status: cleanLabel(part.verification_status || source.verification_status),
      pin_catalog_id: cleanLabel(part.pin_catalog_id || source.pin_catalog_id),
      pin_catalog_source: cleanLabel(part.pin_catalog_source || source.pin_catalog_source),
      pin_catalog_complete: Boolean(part.pin_catalog_complete || source.pin_catalog_complete),
      pin_catalog_pin_count: Number(part.pin_catalog_pin_count || source.pin_catalog_pin_count || pins.length),
      flexible_gpio_matrix: Boolean(part.flexible_gpio_matrix || source.flexible_gpio_matrix),
      power_chain_id: cleanLabel(chainMetaByPartId.get(String(part.id))?.chainId),
      power_chain_order: Number(chainMetaByPartId.get(String(part.id))?.order ?? -1),
      topology_role: cleanLabel(part.topology_role),
      render_policy: cleanLabel(part.render_policy),
      target_part_id: cleanLabel(part.target_part_id),
      target_pin_ids: asArray(part.target_pin_ids).map(cleanLabel).filter(Boolean),
      support_pin_ids: asArray(part.support_pin_ids).map(cleanLabel).filter(Boolean),
      local_support_net_ids: asArray(part.local_support_net_ids).map(cleanLabel).filter(Boolean),
      placement_constraints: part.placement_constraints && typeof part.placement_constraints === "object"
        ? { ...part.placement_constraints }
        : source.placement_constraints && typeof source.placement_constraints === "object"
          ? { ...source.placement_constraints }
          : {},
      manufacturer: cleanLabel(part.manufacturer || source.manufacturer),
      mpn: cleanLabel(part.mpn || part.manufacturer_part_number || source.mpn || source.manufacturer_part_number),
      package: cleanLabel(part.package || part.package_name || source.package || source.package_name),
      schematic_symbol: part.schematic_symbol || source.schematic_symbol || {},
      symbol_verification_status: cleanLabel(part.symbol_verification_status || part.schematic_symbol_status || source.symbol_verification_status || source.schematic_symbol_status),
      footprint: part.footprint || part.footprint_name || source.footprint || source.footprint_name || {},
      footprint_verification_status: cleanLabel(part.footprint_verification_status || part.footprint_status || source.footprint_verification_status || source.footprint_status),
      pin_pad_map: part.pin_pad_map || part.pin_to_pad_mapping || source.pin_pad_map || source.pin_to_pad_mapping || {},
      pin_pad_mapping_status: cleanLabel(part.pin_pad_mapping_status || part.pin_mapping_status || source.pin_pad_mapping_status || source.pin_mapping_status),
      key_ratings: part.key_ratings || part.electrical_ratings || part.ratings || source.key_ratings || source.electrical_ratings || source.ratings || {},
      evidence: part.evidence || part.evidence_ids || source.evidence || source.evidence_ids || [],
      evidence_status: cleanLabel(part.evidence_status || source.evidence_status || part.verification_status || source.verification_status),
      datasheet_url: cleanLabel(part.datasheet_url || source.datasheet_url),
      datasheet_id: cleanLabel(part.datasheet_id || source.datasheet_id),
      mechanical_dimensions: part.mechanical_dimensions || part.package_dimensions || source.mechanical_dimensions || source.package_dimensions || {},
      lifecycle_status: cleanLabel(part.lifecycle_status || source.lifecycle_status),
      availability_status: cleanLabel(part.availability_status || source.availability_status),
      pcb_bound: typeof part.pcb_bound === "boolean" ? part.pcb_bound : source.pcb_bound,
      pcb_readiness: part.pcb_readiness || part.pcbReadiness || source.pcb_readiness || source.pcbReadiness || {},
    };
  });

  const connectionIdsForPair = (net, fromPartId, toPartId) => {
    const fromSources = sourceIdsByPartId.get(String(fromPartId)) || new Set();
    const toSources = sourceIdsByPartId.get(String(toPartId)) || new Set();
    return asArray(net?.source_connection_ids).map(String).filter((connectionId) => {
      const connection = architectureConnections.get(connectionId);
      if (!connection) return false;
      return (
        fromSources.has(String(connection.from || "")) && toSources.has(String(connection.to || ""))
      ) || (
        fromSources.has(String(connection.to || "")) && toSources.has(String(connection.from || ""))
      );
    });
  };

  const edges = [];
  asArray(safePlan.nets).forEach((net, netIndex) => {
    const endpoints = asArray(net?.endpoints).filter((endpoint) => endpoint?.part_id && (endpoint?.pin || endpoint?.pin_number));
    if (endpoints.length < 2) return;
    const endpointByPartId = new Map(endpoints.map((endpoint) => [String(endpoint.part_id), endpoint]));
    const chainSegments = asArray(net?.power_chain_segments).filter((segment) => (
      segment?.from_part_id && segment?.to_part_id && cleanLabel(segment?.power_chain_id)
    ));
    const connectionSegments = asArray(net?.connection_segments).filter((segment) => (
      segment?.from_part_id && segment?.to_part_id &&
      (segment?.from_pin || segment?.from_pin_number) &&
      (segment?.to_pin || segment?.to_pin_number)
    ));
    const localRenderSegments = asArray(net?.render_segments).filter((segment) => (
      segment?.from_part_id && segment?.to_part_id &&
      (segment?.from_pin || segment?.from_pin_number) &&
      (segment?.to_pin || segment?.to_pin_number)
    ));
    const overriddenSupportPartIds = new Set(
      localRenderSegments
        .map((segment) => cleanLabel(segment?.support_part_id || segment?.from_part_id))
        .filter(Boolean),
    );
    const presentationSegments = [
      ...localRenderSegments,
      ...connectionSegments.filter((segment) => !(
        overriddenSupportPartIds.has(cleanLabel(segment?.from_part_id)) ||
        overriddenSupportPartIds.has(cleanLabel(segment?.to_part_id))
      )),
    ];
    // Compiler nets can merge explicit architecture segments with deterministic
    // return-closure or fanout endpoints. Render every canonical endpoint, not
    // only the original connection segments; otherwise newly closed GND/VCC
    // branches exist in the semantic plan but disappear from the editable
    // drawing and the commit is rejected.
    if (presentationSegments.length) {
      const endpointKey = (partId, pin, pinNumber) => `${cleanLabel(partId)}:${cleanLabel(pinNumber || pin)}`;
      const covered = new Set();
      presentationSegments.forEach((segment) => {
        covered.add(endpointKey(segment?.from_part_id, segment?.from_pin, segment?.from_pin_number));
        covered.add(endpointKey(segment?.to_part_id, segment?.to_pin, segment?.to_pin_number));
      });
      const preferredHubId = cleanLabel(
        net?.preferred_hub_part_id
          || localRenderSegments[0]?.target_part_id
          || localRenderSegments[0]?.to_part_id
          || connectionSegments[0]?.to_part_id,
      );
      const hubEndpoint = endpoints.find((endpoint) => cleanLabel(endpoint?.part_id) === preferredHubId)
        || endpoints.find((endpoint) => !overriddenSupportPartIds.has(cleanLabel(endpoint?.part_id)))
        || endpoints[0];
      endpoints.forEach((endpoint, endpointIndex) => {
        const key = endpointKey(endpoint?.part_id, endpoint?.pin, endpoint?.pin_number);
        if (covered.has(key) || !hubEndpoint || endpoint === hubEndpoint) return;
        presentationSegments.push({
          id: `render_semantic_branch_${netIndex + 1}_${endpointIndex + 1}`,
          from_part_id: endpoint.part_id,
          from_pin: endpoint.pin,
          from_pin_number: endpoint.pin_number,
          to_part_id: hubEndpoint.part_id,
          to_pin: hubEndpoint.pin,
          to_pin_number: hubEndpoint.pin_number,
          render_policy: cleanLabel(net?.render_policy),
          topology_role: cleanLabel(net?.topology_role),
        });
        covered.add(key);
        covered.add(endpointKey(hubEndpoint?.part_id, hubEndpoint?.pin, hubEndpoint?.pin_number));
      });
    }

    // Merged nets retain their exact authoritative point-to-point segments.
    // Render those before falling back to a star bus so separate physical
    // terminals on one module (notably regulator IN-/OUT-) are never collapsed
    // into one visually connected pin.
    if (presentationSegments.length) {
      presentationSegments.forEach((segment, branchIndex) => {
        const sourceConnectionId = cleanLabel(segment.source_connection_id);
        const chainSegment = chainSegments.find((item) => (
          cleanLabel(item.source_connection_id) === sourceConnectionId
        ));
        const localExplicitRoute = cleanLabel(segment?.render_policy).toLowerCase() === "explicit_wire";
        const requiredRenderedRoute = Boolean(segment?.required_rendered_route || localExplicitRoute);
        const criticalRoute = Boolean(chainSegment || (net?.critical_route && presentationSegments.length === 1));
        const powerChainId = cleanLabel(chainSegment?.power_chain_id || (presentationSegments.length === 1 ? net?.power_chain_id : ""));
        const powerChainIndex = Number.isFinite(Number(chainSegment?.power_chain_index))
          ? Number(chainSegment.power_chain_index)
          : Number.isFinite(Number(net?.power_chain_index)) && presentationSegments.length === 1
            ? Number(net.power_chain_index)
            : -1;
        const fromEndpoint = {
          part_id: String(segment.from_part_id),
          pin: cleanLabel(segment.from_pin),
          pin_number: cleanLabel(segment.from_pin_number),
        };
        const toEndpoint = {
          part_id: String(segment.to_part_id),
          pin: cleanLabel(segment.to_pin),
          pin_number: cleanLabel(segment.to_pin_number),
        };
        edges.push({
          id: `ai_${normalizeSchematicToken(net.id || `net_${netIndex + 1}`)}_${branchIndex + 1}`,
          sourceNetId: cleanLabel(net.id || `net_${netIndex + 1}`),
          from: String(fromEndpoint.part_id),
          to: String(toEndpoint.part_id),
          from_pin: endpointPinReference(fromEndpoint),
          to_pin: endpointPinReference(toEndpoint),
          label: cleanLabel(net.label || net.id || `Net ${netIndex + 1}`),
          short_label: cleanLabel(net.label || net.id || `Net ${netIndex + 1}`),
          interface: cleanLabel(net.label || net.id),
          netClass: cleanLabel(net.net_class || "signal"),
          kind: cleanLabel(net.net_class || "signal").toLowerCase(),
          wire_kind: cleanLabel(net.net_class || "signal").toLowerCase(),
          description: cleanLabel(net.rationale),
          compatibility_status: net.verification_required ? "unverified" : "compatible",
          confidence: Number.isFinite(Number(net.confidence)) ? Number(net.confidence) : 0.75,
          source_connection_ids: sourceConnectionId
            ? [sourceConnectionId]
            : connectionIdsForPair(net, fromEndpoint.part_id, toEndpoint.part_id),
          generated_by_ai: true,
          routingHint: criticalRoute ? "series_inline" : cleanLabel(net.routing_hint),
          topologyRole: criticalRoute
            ? "series_power_segment"
            : cleanLabel(segment?.topology_role || net.topology_role),
          renderPolicy: cleanLabel(segment?.render_policy || net.render_policy),
          criticalRoute,
          requiredRenderedRoute,
          supportPartId: cleanLabel(segment?.support_part_id),
          targetPartId: cleanLabel(segment?.target_part_id),
          preserveEndpointContinuity: true,
          powerChainId,
          powerChainIndex,
          preferredHubPartId: cleanLabel(net?.preferred_hub_part_id),
        });
      });
      return;
    }
    const preferredHubId = cleanLabel(net?.preferred_hub_part_id);
    const preferredIndex = preferredHubId
      ? endpoints.findIndex((endpoint) => String(endpoint.part_id) === preferredHubId)
      : -1;
    const anchorIndex = preferredIndex >= 0 ? preferredIndex : 0;
    const anchor = endpoints[anchorIndex];
    endpoints.filter((_, index) => index !== anchorIndex).forEach((endpoint, branchIndex) => {
      // Shared buses are rendered leaf-to-hub.  The prior hub-to-leaf order was
      // later trimmed at the first same-net contact, leaving the real load pin
      // visually floating even though the semantic net remained valid.
      let fromEndpoint = preferredHubId && endpoints.length > 2 ? endpoint : anchor;
      let toEndpoint = preferredHubId && endpoints.length > 2 ? anchor : endpoint;

      const pairIds = new Set([String(anchor.part_id), String(endpoint.part_id)]);
      const chainSegment = chainSegments.find((segment) => (
        pairIds.has(String(segment.from_part_id)) &&
        pairIds.has(String(segment.to_part_id)) &&
        String(segment.from_part_id) !== String(segment.to_part_id)
      ));
      if (chainSegment) {
        fromEndpoint = endpointByPartId.get(String(chainSegment.from_part_id)) || fromEndpoint;
        toEndpoint = endpointByPartId.get(String(chainSegment.to_part_id)) || toEndpoint;
      }

      const pairConnectionIds = chainSegment?.source_connection_id
        ? [String(chainSegment.source_connection_id)]
        : connectionIdsForPair(net, fromEndpoint.part_id, toEndpoint.part_id);
      const criticalRoute = Boolean(chainSegment || (net?.critical_route && endpoints.length === 2));
      const powerChainId = cleanLabel(chainSegment?.power_chain_id || (endpoints.length === 2 ? net?.power_chain_id : ""));
      const powerChainIndex = Number.isFinite(Number(chainSegment?.power_chain_index))
        ? Number(chainSegment.power_chain_index)
        : Number.isFinite(Number(net?.power_chain_index)) && endpoints.length === 2
          ? Number(net.power_chain_index)
          : -1;

      edges.push({
        id: `ai_${normalizeSchematicToken(net.id || `net_${netIndex + 1}`)}_${branchIndex + 1}`,
        sourceNetId: cleanLabel(net.id || `net_${netIndex + 1}`),
        from: String(fromEndpoint.part_id),
        to: String(toEndpoint.part_id),
        from_pin: endpointPinReference(fromEndpoint),
        to_pin: endpointPinReference(toEndpoint),
        label: cleanLabel(net.label || net.id || `Net ${netIndex + 1}`),
        short_label: cleanLabel(net.label || net.id || `Net ${netIndex + 1}`),
        interface: cleanLabel(net.label || net.id),
        netClass: cleanLabel(net.net_class || "signal"),
        kind: cleanLabel(net.net_class || "signal").toLowerCase(),
        wire_kind: cleanLabel(net.net_class || "signal").toLowerCase(),
        description: cleanLabel(net.rationale),
        compatibility_status: net.verification_required ? "unverified" : "compatible",
        confidence: Number.isFinite(Number(net.confidence)) ? Number(net.confidence) : 0.75,
        source_connection_ids: pairConnectionIds.length ? pairConnectionIds : asArray(net.source_connection_ids).map(String),
        generated_by_ai: true,
        routingHint: criticalRoute ? "series_inline" : cleanLabel(net.routing_hint),
        topologyRole: criticalRoute ? "series_power_segment" : cleanLabel(net.topology_role),
        renderPolicy: cleanLabel(net.render_policy),
        criticalRoute,
        requiredRenderedRoute: Boolean(net.required_rendered_route),
        preserveEndpointContinuity: true,
        powerChainId,
        powerChainIndex,
        preferredHubPartId: preferredHubId,
      });
    });
  });

  const state = architectureGraphToSchematicState(nodes, edges, {
    title: safePlan.title || safeArchitecture.title || options.title || "Generated schematic",
    materials: asArray(safeArchitecture.materials),
    useVisualNetLabels: true,
    aiGenerated: true,
    preserveExplicitNetIds: true,
    preserveSemanticParts: true,
    zoom: options.zoom,
  });

  const sourceNetByEdgeId = new Map();
  edges.forEach((edge) => sourceNetByEdgeId.set(String(edge.id), edge));
  const traces = asArray(state.traces).map((trace) => {
    const source = sourceNetByEdgeId.get(String(trace.sourceArchitectureEdgeId));
    if (!source) return trace;
    return {
      ...trace,
      aiGenerated: true,
      aiSourceNetId: source.sourceNetId,
      sourceConnectionIds: source.source_connection_ids,
      label: source.label || trace.label,
      preserveEndpointContinuity: true,
      criticalRoute: Boolean(source.criticalRoute || trace.criticalRoute),
      requiredRenderedRoute: Boolean(source.requiredRenderedRoute || trace.requiredRenderedRoute),
      routingHint: source.routingHint || trace.routingHint,
      topologyRole: source.topologyRole || trace.topologyRole,
      renderPolicy: source.renderPolicy || trace.renderPolicy,
      supportPartId: source.supportPartId || trace.supportPartId,
      targetPartId: source.targetPartId || trace.targetPartId,
      powerChainId: source.powerChainId || trace.powerChainId,
      powerChainIndex: Number.isFinite(Number(source.powerChainIndex)) ? Number(source.powerChainIndex) : trace.powerChainIndex,
      netClass: canonicalNetClass({
        ...source,
        label: source.label,
        wire_kind: source.wire_kind,
        kind: source.kind,
      }),
    };
  });

  const renderedState = {
    ...state,
    schemaVersion: Math.max(Number(state.schemaVersion) || 0, 9),
    schematicGenerationMode: "ai_semantic_netlist",
    visualNetLabelMode: "auto",
    visualNetLabelVersion: 3,
    schematicGenerationPlanVersion: cleanLabel(safePlan.schema_version || "1.0"),
    schematicGenerationSummary: cleanLabel(safePlan.summary),
    schematicGenerationDiagnostics: safePlan.diagnostics || {},
    schematicSupportDecisions: asArray(safePlan.support_decisions),
    schematicUnresolvedQuestions: asArray(safePlan.unresolved_questions),
    generatedByAi: true,
    traces,
    canonicalArchitectureSource: JSON.parse(JSON.stringify(safeArchitecture || {})),
    connectionData: {
      ...(state.connectionData || {}),
      source: "ai_schematic_agent",
      generationMode: "ai_semantic_netlist",
      semanticNetCount: asArray(safePlan.nets).length,
      supportPartCount: planParts.filter((part) => part?.source_kind === "ai_support_network").length,
      unconnectedPartCount: asArray(safePlan?.diagnostics?.unconnected_parts).length,
    },
  };
  const topologyPreservingState = repairRenderedSemanticEndpointCoverage(renderedState, safePlan);
  const semanticEquivalence = validateRenderedSemanticEquivalence(topologyPreservingState, safePlan);
  return {
    ...topologyPreservingState,
    canonicalSemanticNetlist: asArray(safePlan.nets).map((net) => ({
      id: cleanLabel(net?.id),
      label: cleanLabel(net?.label),
      netClass: cleanLabel(net?.net_class),
      endpoints: asArray(net?.endpoints).map((endpoint) => ({
        partId: cleanLabel(endpoint?.part_id),
        pin: cleanLabel(endpoint?.pin),
        pinNumber: cleanLabel(endpoint?.pin_number),
      })),
      renderSegments: asArray(net?.render_segments).map((segment) => ({ ...segment })),
    })),
    renderedSemanticIssues: semanticEquivalence.issues,
    renderedSemanticEquivalence: {
      valid: semanticEquivalence.valid,
      canonicalNetCount: semanticEquivalence.canonicalNetCount,
      renderedLogicalNetCount: semanticEquivalence.renderedLogicalNetCount,
    },
  };
}
