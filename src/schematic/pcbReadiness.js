const PLACEHOLDER_RE = /^(?:tbd|unknown|unverified|unspecified|pending|n\/a|none|generic|custom|to be selected|requires? (?:review|verification))$/i;
const VERIFIED_RE = /(?:verified|approved|qualified|document[-_ ]supported|datasheet[-_ ]verified|library[-_ ]verified|released|production)/i;
const RELEASE_LIFECYCLE_RE = /(?:active|production|preferred|released|recommended|current)/i;
const AVAILABLE_RE = /(?:available|in[-_ ]?stock|stocked|orderable)/i;
const UNAVAILABLE_RE = /(?:unverified|unknown|pending|nrnd|not[-_ ]?recommended|eol|obsolete|discontinued|unavailable|limited)/i;
const STANDARD_SYMBOL_TYPES = new Set([
  "resistor", "capacitor", "inductor", "diode", "led", "pushbutton", "switch", "potentiometer",
]);

export const PCB_COMPONENT_REQUIREMENTS = Object.freeze([
  { id: "mpn", label: "Manufacturer part number" },
  { id: "symbol", label: "Verified schematic symbol" },
  { id: "footprint", label: "Verified footprint" },
  { id: "package", label: "Package" },
  { id: "pinPadMapping", label: "Pin-to-pad mapping" },
  { id: "ratings", label: "Electrical ratings" },
  { id: "evidence", label: "Source / evidence" },
  { id: "placement", label: "Placement constraints" },
  { id: "dimensions", label: "Mechanical dimensions" },
  { id: "lifecycle", label: "Lifecycle / availability" },
]);

const asArray = (value) => Array.isArray(value) ? value : value === undefined || value === null || value === "" ? [] : [value];
const asObject = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : {};
const clean = (value) => String(value ?? "").replace(/\s+/g, " ").trim();
const token = (value) => clean(value).toLowerCase().replace(/[^a-z0-9+.-]+/g, "_").replace(/^_+|_+$/g, "");

function firstValue(...values) {
  for (const value of values) {
    if (value === undefined || value === null) continue;
    if (typeof value === "string" && !clean(value)) continue;
    if (Array.isArray(value) && !value.length) continue;
    if (typeof value === "object" && !Array.isArray(value) && !Object.keys(value).length) continue;
    return value;
  }
  return undefined;
}

function validText(value) {
  const text = clean(value);
  return Boolean(text && !PLACEHOLDER_RE.test(text));
}

function objectHasValues(value) {
  if (Array.isArray(value)) return value.some((item) => objectHasValues(item) || validText(item));
  if (!value || typeof value !== "object") return validText(value);
  return Object.values(value).some((item) => objectHasValues(item) || validText(item));
}

function statusVerified(value) {
  return VERIFIED_RE.test(clean(value));
}

function sourceIdsForPart(part) {
  return [...new Set([
    ...asArray(part?.sourceComponentIds),
    ...asArray(part?.source_component_ids),
    part?.sourceComponentId,
    part?.source_component_id,
    part?.architectureNodeId,
    part?.sourceArchitectureNodeId,
    part?.physicalPartId,
    part?.physical_part_id,
  ].map(clean).filter(Boolean))];
}

function architectureCollections(architecture = {}) {
  const components = [
    ...asArray(architecture.components),
    ...asArray(architecture.canonical_components),
    ...asArray(architecture?.system_model?.components),
  ].filter((item) => item && typeof item === "object");
  const materials = [
    ...asArray(architecture.materials),
    ...asArray(architecture.bom_items),
    ...asArray(architecture?.system_model?.bom_items),
  ].filter((item) => item && typeof item === "object");
  const componentById = new Map();
  components.forEach((item) => {
    [item.id, item.component_id, item.part_id, item.bom_item_id, item.legacy_bom_item_id]
      .map(clean).filter(Boolean).forEach((id) => {
        if (!componentById.has(id)) componentById.set(id, item);
      });
  });
  const materialById = new Map();
  materials.forEach((item) => {
    [item.id, item.component_id, item.part_id, item.bom_item_id]
      .map(clean).filter(Boolean).forEach((id) => {
        if (!materialById.has(id)) materialById.set(id, item);
      });
  });
  return { components, materials, componentById, materialById };
}

function sourceForPart(part, collections) {
  const ids = sourceIdsForPart(part);
  const component = ids.map((id) => collections.componentById.get(id)).find(Boolean) || {};
  const material = [
    ...ids,
    clean(component.part_id),
    clean(component.bom_item_id),
    clean(component.legacy_bom_item_id),
  ].map((id) => collections.materialById.get(id)).find(Boolean) || {};
  return { component, material };
}

function mergedMetadata(part, component, material) {
  const nested = {
    ...asObject(material.pcb_readiness || material.pcbReadiness),
    ...asObject(component.pcb_readiness || component.pcbReadiness),
    ...asObject(part.pcb_readiness || part.pcbReadiness),
  };
  return { ...material, ...component, ...part, ...nested };
}

export function isPcbBoundPart(part, source = {}) {
  const explicit = firstValue(
    part?.pcbBound, part?.pcb_bound, part?.boardMounted, part?.board_mounted,
    source?.pcbBound, source?.pcb_bound, source?.boardMounted, source?.board_mounted,
  );
  if (typeof explicit === "boolean") return explicit;
  const type = clean(part?.type).toLowerCase();
  if (part?.visualOnly || ["vcc", "gnd", "net_label"].includes(type)) return false;
  const text = [
    part?.label, part?.name, part?.architectureType, part?.architectureLayer,
    source?.type, source?.category, source?.kind, source?.role, source?.function,
    source?.mounting, source?.form_factor,
  ].map(clean).join(" ").toLowerCase();
  if (/\b(?:external tool|service tool|off[- ]?board|cable assembly|wire harness|flying lead|battery pack|cell pack|motor|pump|solenoid|speaker|fan|antenna|mechanical|enclosure|chassis|frame|payload)\b/.test(text)) {
    return false;
  }
  if (STANDARD_SYMBOL_TYPES.has(type) || /(?:connector|blank_connector|datasheet_ic|blank_ic)/.test(type)) return true;
  return Boolean(part?.generatedFromArchitecture || part?.generatedByAi);
}

function footprintName(meta) {
  const footprint = firstValue(meta.footprint, meta.footprint_name, meta.footprintName, meta.land_pattern, meta.landPattern);
  if (typeof footprint === "string") return clean(footprint);
  return clean(footprint?.name || footprint?.id || footprint?.library_id || footprint?.libraryId);
}

function symbolName(meta) {
  const symbol = firstValue(meta.schematic_symbol, meta.schematicSymbol, meta.symbol, meta.symbol_name, meta.symbolName);
  if (typeof symbol === "string") return clean(symbol);
  return clean(symbol?.name || symbol?.id || symbol?.library_id || symbol?.libraryId);
}

function dimensionsComplete(value) {
  const dimensions = asObject(value);
  const numeric = Object.entries(dimensions)
    .filter(([key, item]) => /(?:width|length|height|diameter|x|y|z|body|size)/i.test(key) && Number.isFinite(Number(item)))
    .map(([, item]) => Number(item));
  if (numeric.length >= 2) return true;
  const text = clean(value);
  return /\d+(?:\.\d+)?\s*(?:mm|cm|in)(?:\s*[x×]\s*\d+(?:\.\d+)?\s*(?:mm|cm|in)?){1,2}/i.test(text);
}

function pinMappingComplete(meta, part) {
  const mapping = firstValue(meta.pin_pad_map, meta.pinPadMap, meta.pin_to_pad_mapping, meta.pinToPadMapping, meta.pad_map, meta.padMap);
  const verified = statusVerified(firstValue(
    meta.pin_pad_mapping_status, meta.pinPadMappingStatus,
    meta.pin_mapping_status, meta.pinMappingStatus,
    meta.pin_pad_mapping_verified === true ? "verified" : "",
  ));
  if (!mapping || !objectHasValues(mapping)) return false;
  const entries = Array.isArray(mapping) ? mapping : Object.entries(asObject(mapping));
  const requiredPins = asArray(part?.pins).filter((pin) => pin && pin.no_connect !== true && pin.noConnect !== true).length;
  return verified && entries.length >= Math.max(1, requiredPins);
}

function ratingsComplete(meta) {
  const ratings = firstValue(meta.key_ratings, meta.keyRatings, meta.electrical_ratings, meta.electricalRatings, meta.ratings);
  if (objectHasValues(ratings)) return true;
  return [
    meta.voltage_rating, meta.voltageRating, meta.max_voltage, meta.maxVoltage,
    meta.current_rating, meta.currentRating, meta.max_current, meta.maxCurrent,
    meta.power_rating, meta.powerRating, meta.temperature_range, meta.temperatureRange,
  ].some((value) => validText(value) || Number.isFinite(Number(value)));
}

function evidenceComplete(meta) {
  const evidence = firstValue(
    meta.evidence, meta.evidence_ids, meta.evidenceIds, meta.sources, meta.source_evidence,
    meta.datasheet_url, meta.datasheetUrl, meta.datasheet_id, meta.datasheetId,
    meta.source_url, meta.sourceUrl, meta.pinCatalogSource, meta.pin_catalog_source,
  );
  const evidenceStatus = clean(firstValue(meta.evidence_status, meta.evidenceStatus, meta.verification_status, meta.verificationStatus));
  return objectHasValues(evidence) && (!evidenceStatus || statusVerified(evidenceStatus));
}

function placementComplete(meta) {
  const constraints = firstValue(meta.placement_constraints, meta.placementConstraints, meta.pcb_placement_constraints, meta.pcbPlacementConstraints);
  return objectHasValues(constraints);
}

function lifecycleComplete(meta) {
  const lifecycle = clean(firstValue(meta.lifecycle_status, meta.lifecycleStatus, meta.lifecycle, meta.product_status, meta.productStatus));
  const availability = clean(firstValue(meta.availability_status, meta.availabilityStatus, meta.availability, meta.stock_status, meta.stockStatus));
  if (UNAVAILABLE_RE.test(`${lifecycle} ${availability}`)) return false;
  return Boolean(RELEASE_LIFECYCLE_RE.test(lifecycle) || AVAILABLE_RE.test(availability));
}

function componentCheckResults(part, meta) {
  const type = clean(part?.type).toLowerCase();
  const schematicSymbol = firstValue(meta.schematic_symbol, meta.schematicSymbol, meta.symbol);
  const footprint = firstValue(meta.footprint, meta.footprint_name, meta.footprintName, meta.land_pattern, meta.landPattern);
  const symbolStatus = firstValue(
    meta.symbol_verification_status, meta.symbolVerificationStatus,
    meta.schematic_symbol_status, meta.schematicSymbolStatus,
    meta.symbol_verified === true || schematicSymbol?.verified === true ? "verified" : "",
  );
  const footprintStatus = firstValue(
    meta.footprint_verification_status, meta.footprintVerificationStatus,
    meta.footprint_status, meta.footprintStatus,
    meta.footprint_verified === true || footprint?.verified === true ? "verified" : "",
  );
  const standardSymbolVerified = STANDARD_SYMBOL_TYPES.has(type) && asArray(part?.pins).length >= 2;
  const checks = {
    mpn: validText(firstValue(meta.mpn, meta.manufacturer_part_number, meta.manufacturerPartNumber)),
    symbol: Boolean((symbolName(meta) && statusVerified(symbolStatus)) || standardSymbolVerified),
    footprint: Boolean(footprintName(meta) && statusVerified(footprintStatus)),
    package: validText(firstValue(meta.package, meta.package_name, meta.packageName, meta.case_package, meta.casePackage)),
    pinPadMapping: pinMappingComplete(meta, part),
    ratings: ratingsComplete(meta),
    evidence: evidenceComplete(meta),
    placement: placementComplete(meta),
    dimensions: dimensionsComplete(firstValue(meta.mechanical_dimensions, meta.mechanicalDimensions, meta.package_dimensions, meta.packageDimensions, meta.dimensions)),
    lifecycle: lifecycleComplete(meta),
  };
  return checks;
}

function componentLabel(part) {
  return clean(part?.ref ? `${part.ref} · ${part.label || part.name || part.id}` : part?.label || part?.name || part?.id || "Component");
}

function groupComponentSummaries(componentReports) {
  return PCB_COMPONENT_REQUIREMENTS.map((requirement) => {
    const affected = componentReports.filter((report) => !report.checks[requirement.id]);
    if (!affected.length) return null;
    const noun = requirement.id === "footprint" ? "verified footprints"
      : requirement.id === "symbol" ? "verified schematic symbols"
      : requirement.id === "pinPadMapping" ? "verified pin-to-pad mappings"
      : requirement.id === "mpn" ? "manufacturer part numbers"
      : requirement.id === "ratings" ? "electrical ratings"
      : requirement.id === "evidence" ? "source evidence"
      : requirement.id === "placement" ? "placement constraints"
      : requirement.id === "dimensions" ? "mechanical dimensions"
      : requirement.id === "lifecycle" ? "lifecycle or availability status"
      : "package definitions";
    return {
      id: `components:${requirement.id}`,
      kind: "component_requirement",
      requirementId: requirement.id,
      severity: "blocker",
      count: affected.length,
      message: `${affected.length} component${affected.length === 1 ? "" : "s"} lack ${noun}`,
      partIds: affected.map((report) => report.partId),
    };
  }).filter(Boolean);
}

function powerNetRecords(state, architecture) {
  const traces = asArray(state?.traces).filter((trace) => trace && !trace.visualOnly);
  const grouped = new Map();
  traces.forEach((trace) => {
    const netClass = clean(trace.netClass || trace.net_class).toUpperCase();
    if (netClass === "GND" || !/(?:POWER|BATTERY|REGULATED|VBAT|VBUS|VCC|VDD|VIN|VOUT|\b\d+(?:\.\d+)?V\b)/.test(`${netClass} ${trace.netId || ""} ${trace.label || ""}`.toUpperCase())) return;
    const id = clean(trace.netId || trace.aiSourceNetId || trace.label || `power_net_${grouped.size + 1}`);
    if (!grouped.has(id)) grouped.set(id, []);
    grouped.get(id).push(trace);
  });
  const rails = asArray(architecture?.power_rails);
  const readinessNets = asArray(state?.pcbReadiness?.powerNets || state?.pcb_readiness?.power_nets);
  return [...grouped.entries()].map(([id, netTraces]) => {
    const aliases = new Set([token(id), ...netTraces.flatMap((trace) => [trace.label, trace.netClass, trace.aiSourceNetId]).map(token).filter(Boolean)]);
    const rail = [...rails, ...readinessNets].find((candidate) => {
      const values = [candidate?.id, candidate?.net, candidate?.name, candidate?.label, candidate?.rail_id].map(token).filter(Boolean);
      return values.some((value) => aliases.has(value));
    }) || {};
    const current = firstValue(
      rail.current_requirement_a, rail.currentRequirementA, rail.continuous_load_A, rail.continuous_load_a,
      rail.peak_load_A, rail.peak_load_a, rail.current_rating_A, rail.current_rating_a,
      ...netTraces.flatMap((trace) => [trace.currentRequirementA, trace.current_requirement_a, trace.currentA, trace.current_a]),
    );
    return { id, label: clean(netTraces[0]?.label || id), hasCurrentRequirement: Number.isFinite(Number(current)) && Number(current) > 0 };
  });
}

function connectorRecords(componentReports) {
  return componentReports.filter((report) => {
    const text = `${report.part?.type || ""} ${report.part?.label || ""} ${report.meta?.type || ""} ${report.meta?.category || ""}`.toLowerCase();
    return /(?:connector|header|jack|socket|terminal block|usb[- ]?[abc]? receptacle)/.test(text);
  }).map((report) => {
    const constraints = asObject(firstValue(report.meta.placement_constraints, report.meta.placementConstraints, report.meta.pcb_placement_constraints, report.meta.pcbPlacementConstraints));
    const orientation = firstValue(
      report.meta.connector_orientation, report.meta.connectorOrientation,
      constraints.orientation, constraints.mating_direction, constraints.matingDirection,
      constraints.edge, constraints.board_edge,
    );
    return { ...report, orientationResolved: validText(orientation) };
  });
}

function differentialPairRecords(state, architecture) {
  const traces = asArray(state?.traces).filter((trace) => trace && !trace.visualOnly);
  const usbTraces = traces.filter((trace) => /(?:\bUSB\b|USB[_ -]?(?:D[+-]|DP|DM)|\bD[+-]\b)/i.test(`${trace.netId || ""} ${trace.label || ""} ${trace.kind || ""}`));
  if (!usbTraces.length) return [];
  const candidates = [
    ...asArray(state?.pcbReadiness?.differentialPairs || state?.pcb_readiness?.differential_pairs),
    ...asArray(architecture?.differential_pairs),
    ...asArray(architecture?.interfaces).filter((item) => /usb/i.test(`${item?.protocol || ""} ${item?.name || ""} ${item?.id || ""}`)),
  ];
  const record = candidates.find((item) => /usb/i.test(`${item?.protocol || ""} ${item?.name || ""} ${item?.id || ""} ${item?.pair || ""}`)) || {};
  const impedance = firstValue(record.target_impedance_ohms, record.targetImpedanceOhms, record.impedance_ohms, record.impedanceOhms, record.differential_impedance_ohms);
  const skew = firstValue(record.max_skew_mm, record.maxSkewMm, record.length_tolerance_mm, record.lengthToleranceMm, record.max_skew_ps, record.maxSkewPs);
  const geometry = firstValue(record.routing_layer, record.routingLayer, record.stackup_id, record.stackupId, record.trace_width_mm, record.traceWidthMm, record.pair_spacing_mm, record.pairSpacingMm);
  const missing = [];
  if (!(Number.isFinite(Number(impedance)) && Number(impedance) > 0)) missing.push("target impedance");
  if (!(Number.isFinite(Number(skew)) && Number(skew) >= 0)) missing.push("length/skew limit");
  if (!validText(geometry) && !Number.isFinite(Number(geometry))) missing.push("stackup or trace geometry");
  return [{ id: clean(record.id || "usb_diff_pair"), label: clean(record.name || "USB differential pair"), complete: missing.length === 0, missing }];
}

function boardOutlineRecord(state, architecture) {
  const mechanical = asArray(architecture?.mechanical_elements).find((item) => /(?:pcb|board outline|circuit board)/i.test(`${item?.type || ""} ${item?.name || ""} ${item?.label || ""}`)) || {};
  const outline = firstValue(
    state?.pcbReadiness?.boardOutline,
    state?.pcb_readiness?.board_outline,
    state?.boardOutline,
    architecture?.pcb?.board_outline,
    architecture?.pcb?.boardOutline,
    architecture?.board_outline,
    architecture?.boardOutline,
    mechanical,
  ) || {};
  const dimensions = firstValue(outline.dimensions, outline.mechanical_dimensions, outline.mechanicalDimensions, outline);
  const detected = dimensionsComplete(dimensions) || validText(outline.profile || outline.shape || outline.dxf || outline.source_file);
  const approved = outline.approved === true || statusVerified(firstValue(outline.status, outline.approval_status, outline.approvalStatus));
  return { detected, approved, outline };
}

function designChecks(state, architecture, componentReports) {
  const outline = boardOutlineRecord(state, architecture);
  const powerNets = powerNetRecords(state, architecture);
  const missingPowerNets = powerNets.filter((item) => !item.hasCurrentRequirement);
  const connectors = connectorRecords(componentReports);
  const unresolvedConnectors = connectors.filter((item) => !item.orientationResolved);
  const differentialPairs = differentialPairRecords(state, architecture);
  const incompletePairs = differentialPairs.filter((item) => !item.complete);
  const checks = [
    { id: "board_outline_defined", label: "Board outline defined", passed: outline.detected, applicable: true },
    { id: "board_outline_approved", label: "Board outline approved", passed: outline.detected && outline.approved, applicable: true },
    { id: "power_net_currents", label: "Power-net current requirements", passed: missingPowerNets.length === 0, applicable: powerNets.length > 0 },
    { id: "connector_orientation", label: "Connector orientation", passed: unresolvedConnectors.length === 0, applicable: connectors.length > 0 },
    { id: "differential_pair_constraints", label: "Differential-pair constraints", passed: incompletePairs.length === 0, applicable: differentialPairs.length > 0 },
  ].filter((item) => item.applicable);
  const issues = [];
  if (!outline.detected) issues.push({ id: "design:board_outline_missing", kind: "design", severity: "blocker", count: 1, message: "Board outline has not been defined" });
  else if (!outline.approved) issues.push({ id: "design:board_outline_unapproved", kind: "design", severity: "blocker", count: 1, message: "Board outline has not been approved" });
  if (missingPowerNets.length) issues.push({
    id: "design:power_net_currents", kind: "design", severity: "blocker", count: missingPowerNets.length,
    message: `${missingPowerNets.length} power net${missingPowerNets.length === 1 ? " lacks" : "s lack"} current requirements`,
    netIds: missingPowerNets.map((item) => item.id),
  });
  if (unresolvedConnectors.length) issues.push({
    id: "design:connector_orientation", kind: "design", severity: "blocker", count: unresolvedConnectors.length,
    message: `${unresolvedConnectors.length} connector orientation${unresolvedConnectors.length === 1 ? " is" : "s are"} unresolved`,
    partIds: unresolvedConnectors.map((item) => item.partId),
  });
  incompletePairs.forEach((pair) => issues.push({
    id: `design:diff_pair:${pair.id}`, kind: "design", severity: "blocker", count: 1,
    message: `${pair.label} constraints are incomplete`, details: pair.missing,
  }));
  return { checks, issues, outline, powerNets, connectors, differentialPairs };
}

export function buildPcbReadinessReport(state = {}, architectureOverride = null) {
  const architecture = architectureOverride && typeof architectureOverride === "object"
    ? architectureOverride
    : asObject(state?.canonicalArchitectureSource);
  const collections = architectureCollections(architecture);
  const parts = asArray(state?.schematicParts).filter((part) => part && !part.visualOnly);
  const componentReports = parts.map((part) => {
    const { component, material } = sourceForPart(part, collections);
    const meta = mergedMetadata(part, component, material);
    if (!isPcbBoundPart(part, meta)) return null;
    const checks = componentCheckResults(part, meta);
    const passedCount = Object.values(checks).filter(Boolean).length;
    return {
      partId: clean(part.id),
      label: componentLabel(part),
      reference: clean(part.ref),
      part,
      meta,
      checks,
      passedCount,
      totalCount: PCB_COMPONENT_REQUIREMENTS.length,
      percent: Math.round((passedCount / PCB_COMPONENT_REQUIREMENTS.length) * 100),
      missing: PCB_COMPONENT_REQUIREMENTS.filter((requirement) => !checks[requirement.id]).map((requirement) => requirement.id),
    };
  }).filter(Boolean);

  const componentSummaries = groupComponentSummaries(componentReports);
  const design = designChecks(state, architecture, componentReports);
  const componentPassed = componentReports.reduce((sum, item) => sum + item.passedCount, 0);
  const componentTotal = componentReports.length * PCB_COMPONENT_REQUIREMENTS.length;
  const designPassed = design.checks.filter((item) => item.passed).length;
  const designTotal = design.checks.length;
  const passed = componentPassed + designPassed;
  const total = componentTotal + designTotal;
  const percent = total ? Math.round((passed / total) * 100) : 0;
  const issues = [...componentSummaries, ...design.issues];
  return {
    percent,
    ready: total > 0 && passed === total,
    status: total > 0 && passed === total ? "ready" : "blocked",
    passed,
    total,
    pcbBoundComponentCount: componentReports.length,
    componentReports,
    componentSummaries,
    design,
    issues,
    blockingIssueCount: issues.length,
    generatedAt: Date.now(),
  };
}

export function pcbReadinessIssuePrompt(issue, report) {
  if (!issue) return "Review PCB readiness for the current schematic and propose the smallest evidence-backed changes required before layout.";
  const affected = asArray(issue.partIds)
    .map((id) => report?.componentReports?.find((item) => item.partId === id)?.label || id)
    .filter(Boolean);
  return [
    `Resolve this PCB-readiness blocker: ${issue.message}.`,
    affected.length ? `Affected components: ${affected.join(", ")}.` : "",
    asArray(issue.netIds).length ? `Affected nets: ${issue.netIds.join(", ")}.` : "",
    asArray(issue.details).length ? `Missing constraints: ${issue.details.join(", ")}.` : "",
    "Do not route the board. Identify the exact missing part, symbol, footprint, mapping, rating, evidence, placement, mechanical, lifecycle, outline, current, orientation, or differential-pair data; propose typed metadata changes; validate them; and request approval before committing.",
  ].filter(Boolean).join(" ");
}
