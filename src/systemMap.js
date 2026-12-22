export const SYSTEM_MAP_LANES = [
  { id: "requirements", label: "Requirements" },
  { id: "mechanical", label: "Mechanical" },
  { id: "electrical", label: "Electrical" },
  { id: "software", label: "Software" },
];

export const SYSTEM_MAP_RELATIONSHIP_TYPES = new Set([
  "constrains",
  "implements",
  "requires",
  "selects",
  "powers",
  "controls",
  "senses",
  "configures",
  "interfaces_with",
  "mounts",
  "protects",
  "monitors",
  "safety_coupling",
  "depends_on",
]);

const DOMAIN_ALIASES = {
  requirement: "requirements",
  req: "requirements",
  mechanics: "mechanical",
  mechanic: "mechanical",
  electronics: "electrical",
  electronic: "electrical",
  firmware: "software",
  code: "software",
};

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function cleanId(value, fallback = "node") {
  const token = String(value || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return token || fallback;
}

function uniqueStrings(value) {
  return [...new Set(asArray(value).map((item) => String(item || "").trim()).filter(Boolean))];
}

function shortText(value, max = 140) {
  const text = String(value || "").replace(/\s+/g, " ").trim();
  return text.length <= max ? text : `${text.slice(0, max - 1).trim()}…`;
}

function normalizeDomain(value) {
  const token = cleanId(value, "electrical");
  return DOMAIN_ALIASES[token] || token;
}

function normalizeRelationshipType(value) {
  const token = cleanId(value, "depends_on");
  return SYSTEM_MAP_RELATIONSHIP_TYPES.has(token) ? token : "depends_on";
}

export function normalizeSystemMap(rawMap) {
  if (!rawMap || typeof rawMap !== "object") return null;
  const sourceNodes = asArray(rawMap.nodes);
  const sourceRelationships = asArray(rawMap.relationships);
  const nodes = [];
  const nodeIds = new Set();

  sourceNodes.slice(0, 24).forEach((item, index) => {
    if (!item || typeof item !== "object") return;
    const id = cleanId(item.id, `system_node_${index + 1}`);
    const label = shortText(item.label || item.name || item.summary, 90);
    if (!label || nodeIds.has(id)) return;
    nodeIds.add(id);
    nodes.push({
      ...item,
      id,
      domain: normalizeDomain(item.domain),
      kind: cleanId(item.kind, "system_item"),
      label,
      summary: shortText(item.summary || item.description, 140),
      specifications: item.specifications && typeof item.specifications === "object" && !Array.isArray(item.specifications)
        ? item.specifications
        : {},
      requirement_ids: uniqueStrings(item.requirement_ids),
      related_component_ids: uniqueStrings(item.related_component_ids),
      related_material_ids: uniqueStrings(item.related_material_ids),
      verification_status: cleanId(item.verification_status, "unverified"),
      unresolved_questions: uniqueStrings(item.unresolved_questions).slice(0, 6),
      source: cleanId(item.source, "model"),
      optional: Boolean(item.optional),
      render_in_map: item.render_in_map !== false,
    });
  });

  const relationships = [];
  const relationshipIds = new Set();
  const signatures = new Set();
  sourceRelationships.slice(0, 36).forEach((item, index) => {
    if (!item || typeof item !== "object") return;
    const from = cleanId(item.from || item.source, "");
    const to = cleanId(item.to || item.target, "");
    if (!from || !to || !nodeIds.has(from) || !nodeIds.has(to)) return;
    const type = normalizeRelationshipType(item.type || item.kind);
    const label = shortText(item.label || type.replaceAll("_", " "), 110);
    const signature = `${from}|${to}|${type}|${label.toLowerCase()}`;
    if (signatures.has(signature)) return;
    signatures.add(signature);
    let id = cleanId(item.id, `rel_${from}_to_${to}`);
    if (relationshipIds.has(id)) id = `${id}_${index + 1}`;
    relationshipIds.add(id);
    relationships.push({
      ...item,
      id,
      from,
      to,
      type,
      label,
      rationale: shortText(item.rationale || item.reason, 180),
      requirement_ids: uniqueStrings(item.requirement_ids),
      confidence: Number.isFinite(Number(item.confidence)) ? Number(item.confidence) : 0.75,
      source: cleanId(item.source, "model"),
    });
  });

  return nodes.length
    ? { version: Number(rawMap.version) || 1, nodes, relationships }
    : null;
}

export function hasUsefulSystemMap(rawMap) {
  const map = normalizeSystemMap(rawMap);
  if (!map) return false;
  const domains = new Set(map.nodes.filter((node) => node.render_in_map !== false).map((node) => node.domain));
  return map.nodes.length > 1 && (domains.size > 1 || domains.has("requirements"));
}

export function defaultArchitectureViewMode(rawMap, savedMode = "") {
  const hasMap = hasUsefulSystemMap(rawMap);
  if (savedMode === "electrical_detail") return "electrical_detail";
  if (savedMode === "system_map" && hasMap) return "system_map";
  return hasMap ? "system_map" : "electrical_detail";
}

function renderStructuredValue(value) {
  if (Array.isArray(value)) return value.map((item) => String(item || "").trim()).filter(Boolean).join(", ");
  if (value && typeof value === "object") {
    if ("value" in value && "unit" in value) return `${value.value} ${value.unit}`.trim();
    return Object.values(value).map((item) => String(item ?? "").trim()).filter(Boolean).join(" ");
  }
  return String(value ?? "").trim();
}

function detailLines(node) {
  const lines = Object.entries(node?.specifications || {})
    .filter(([, value]) => value !== undefined && value !== null && value !== "")
    .map(([key, value]) => {
      const label = key.replaceAll("_", " ").replace(/^./, (character) => character.toUpperCase());
      return `${label}: ${renderStructuredValue(value)}`;
    });

  const addList = (label, value) => {
    const rendered = renderStructuredValue(value);
    if (rendered) lines.push(`${label}: ${rendered}`);
  };
  addList("Inputs", node?.inputs);
  addList("Outputs", node?.outputs);
  addList("Hardware", node?.hardware_dependencies || node?.hardware_dependency);

  if (node?.domain === "requirements" && node?.source) {
    lines.push(`Source: ${node.source === "user" ? "User requirement" : humanizeToken(node.source)}`);
  }

  return lines.filter(Boolean).slice(0, 4);
}

function humanizeToken(value) {
  return String(value || "")
    .replaceAll("_", " ")
    .replace(/\b\w/g, (character) => character.toUpperCase());
}

export function systemMapNodeHeight(node) {
  const specCount = detailLines(node).length;
  const hasSummary = Boolean(node?.summary);
  const hasStatus = Boolean(node?.verification_status || asArray(node?.unresolved_questions).length);
  return 104 + specCount * 18 + (hasSummary ? 32 : 0) + (hasStatus ? 24 : 0);
}

export function layoutSystemMap(rawMap, options = {}) {
  const map = normalizeSystemMap(rawMap);
  if (!map) return { map: null, lanes: [], nodes: [], relationships: [], bounds: null };

  const laneWidth = Number(options.laneWidth) || 286;
  const laneGap = Number(options.laneGap) || 64;
  const cardWidth = Number(options.cardWidth) || 250;
  const cardGap = Number(options.cardGap) || 26;
  const headerHeight = 58;
  const lanePaddingBottom = 30;
  const visibleNodes = map.nodes.filter((node) => node.render_in_map !== false);
  const grouped = new Map(SYSTEM_MAP_LANES.map((lane) => [lane.id, []]));
  visibleNodes.forEach((node) => {
    if (!grouped.has(node.domain)) grouped.set(node.domain, []);
    grouped.get(node.domain).push(node);
  });

  const laneHeights = SYSTEM_MAP_LANES.map((lane) => {
    const items = grouped.get(lane.id) || [];
    const contentHeight = items.reduce((sum, node) => sum + systemMapNodeHeight(node), 0)
      + Math.max(0, items.length - 1) * cardGap;
    return Math.max(250, headerHeight + contentHeight + lanePaddingBottom);
  });
  const totalHeight = Math.max(...laneHeights, 250);
  const totalWidth = SYSTEM_MAP_LANES.length * laneWidth + (SYSTEM_MAP_LANES.length - 1) * laneGap;
  const left = -totalWidth / 2;
  const top = -totalHeight / 2;

  const lanes = SYSTEM_MAP_LANES.map((lane, laneIndex) => ({
    ...lane,
    x: left + laneIndex * (laneWidth + laneGap),
    y: top,
    width: laneWidth,
    height: totalHeight,
    index: laneIndex,
    count: (grouped.get(lane.id) || []).length,
  }));

  const positionedNodes = [];
  lanes.forEach((lane) => {
    let cursorY = lane.y + headerHeight;
    const items = grouped.get(lane.id) || [];
    items.forEach((node, nodeIndex) => {
      const height = systemMapNodeHeight(node);
      positionedNodes.push({
        ...node,
        laneIndex: lane.index,
        laneLabel: lane.label,
        x: lane.x + (lane.width - cardWidth) / 2,
        y: cursorY,
        width: cardWidth,
        height,
        orderInLane: nodeIndex,
        specificationLines: detailLines(node),
      });
      cursorY += height + cardGap;
    });
  });

  const nodeById = new Map(positionedNodes.map((node) => [node.id, node]));
  const relationships = map.relationships
    .filter((relationship) => nodeById.has(relationship.from) && nodeById.has(relationship.to))
    .map((relationship, index) => {
      const source = nodeById.get(relationship.from);
      const target = nodeById.get(relationship.to);
      const sourceCenter = { x: source.x + source.width / 2, y: source.y + source.height / 2 };
      const targetCenter = { x: target.x + target.width / 2, y: target.y + target.height / 2 };
      const forward = targetCenter.x >= sourceCenter.x;
      const start = {
        x: source.x + (forward ? source.width : 0),
        y: sourceCenter.y,
      };
      const end = {
        x: target.x + (forward ? 0 : target.width),
        y: targetCenter.y,
      };
      let path;
      let labelX;
      let labelY;
      if (source.laneIndex === target.laneIndex) {
        const sideX = source.x + source.width + 24 + (index % 3) * 14;
        path = `M ${start.x} ${start.y} L ${sideX} ${start.y} L ${sideX} ${end.y} L ${end.x} ${end.y}`;
        labelX = sideX + 5;
        labelY = (start.y + end.y) / 2;
      } else {
        const midX = (start.x + end.x) / 2;
        path = `M ${start.x} ${start.y} C ${midX} ${start.y}, ${midX} ${end.y}, ${end.x} ${end.y}`;
        labelX = midX;
        labelY = (start.y + end.y) / 2 - 8 - (index % 2) * 12;
      }
      return {
        ...relationship,
        path,
        start,
        end,
        labelX,
        labelY,
        sourceDomain: source.domain,
        targetDomain: target.domain,
      };
    });

  return {
    map,
    lanes,
    nodes: positionedNodes,
    relationships,
    bounds: { minX: left, minY: top, maxX: left + totalWidth, maxY: top + totalHeight, width: totalWidth, height: totalHeight },
  };
}

export function systemMapNodesForFit(layout) {
  return asArray(layout?.nodes).map((node) => ({
    id: node.id,
    x: node.x + node.width / 2,
    y: node.y + node.height / 2,
    width: node.width,
    height: node.height,
  }));
}

export function resolveCanonicalComponentId(systemMapNode, canonicalNodes = []) {
  const canonicalIds = new Set(asArray(canonicalNodes).map((node) => String(node?.id || "")));
  return uniqueStrings(systemMapNode?.related_component_ids).find((id) => canonicalIds.has(id)) || "";
}

export function systemMapNodesOverlap(a, b, padding = 0) {
  return !(
    a.x + a.width + padding <= b.x ||
    b.x + b.width + padding <= a.x ||
    a.y + a.height + padding <= b.y ||
    b.y + b.height + padding <= a.y
  );
}
