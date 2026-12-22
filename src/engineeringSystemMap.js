const asArray = (value) => Array.isArray(value) ? value : [];
const asObject = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : {};
const text = (value) => String(value ?? "").replace(/\s+/g, " ").trim();
const token = (value, fallback = "") => text(value)
  .toLowerCase()
  .replace(/[^a-z0-9]+/g, "_")
  .replace(/^_+|_+$/g, "") || fallback;
const uniq = (values) => [...new Set(asArray(values).flatMap((value) => Array.isArray(value) ? value : [value]).map(text).filter(Boolean))];
const clampConfidence = (value, fallback = 0.65) => {
  const number = Number(value);
  return Number.isFinite(number) ? Math.max(0, Math.min(1, number)) : fallback;
};

export const ENGINEERING_ENTITY_TYPES = ["requirement", "function", "subsystem", "component", "software", "interface", "architecture_contract"];
export const ENGINEERING_VIEWS = ["system", "functions", "interfaces", "traceability"];

const PROGRAMMABLE_TERMS = ["controller", "microcontroller", "mcu", "processor", "computer", "flight controller", "esp32", "stm32", "arduino", "fpga", "soc", "plc"];
const SUBSYSTEM_RULES = [
  ["power", "Power system", "Store, protect, distribute, and regulate energy.", ["battery", "power", "regulator", "converter", "buck", "boost", "fuse", "pdb", "distribution", "charger"]],
  ["propulsion", "Propulsion and actuation", "Convert commands and energy into controlled physical output.", ["motor", "actuator", "servo", "esc", "driver", "pump", "valve", "solenoid", "propeller", "wheel"]],
  ["compute_control", "Compute and control", "Execute control logic and coordinate system behavior.", PROGRAMMABLE_TERMS],
  ["sensing", "Sensing", "Measure the system and operating environment.", ["sensor", "imu", "encoder", "camera", "lidar", "radar", "therm", "current monitor", "voltage monitor", "gps"]],
  ["communications", "Communications", "Exchange commands, telemetry, video, or data.", ["radio", "receiver", "transmitter", "communication", "wifi", "bluetooth", "can", "ethernet", "vtx", "telemetry", "modem"]],
  ["mechanical_structure", "Mechanical structure", "Support, locate, protect, and integrate physical elements.", ["frame", "chassis", "enclosure", "housing", "mount", "bracket", "structure", "airframe", "body", "plate"]],
  ["safety", "Safety system", "Detect hazards and put the product into a controlled safe state.", ["emergency stop", "e-stop", "estop", "interlock", "safety", "protection", "watchdog"]],
  ["user_interface", "User interface", "Present system state and accept human input.", ["display", "monitor", "button", "switch", "joystick", "indicator", "buzzer", "speaker"]],
];

function sourceState(item = {}) {
  const provenance = token(item.provenance || item.source || item.source_artifact, "model_inferred");
  if (["user", "user_specified", "human_approved"].includes(provenance)) return "user_specified";
  if (["derived", "derived_deterministically", "calculated", "deterministic"].includes(provenance)) return "derived_deterministically";
  if (["datasheet", "evidence", "selected_from_evidence", "test_verified"].includes(provenance)) return "evidence_backed";
  if (["conflicting", "conflict"].includes(provenance)) return "conflicting";
  if (["unconfirmed", "unknown"].includes(provenance)) return "unconfirmed";
  return "model_inferred";
}

function statusState(item = {}, fallback = "unconfirmed") {
  return token(item.status || item.state || item.verification_status || item.selection_status, fallback);
}

function normalizeRequirement(item, index) {
  const condition = asObject(item.condition);
  const specifications = asObject(item.specifications);
  const id = token(item.id, `req_${index + 1}`);
  const label = text(item.title || item.label || item.statement || item.description || id.replaceAll("_", " "));
  return {
    ...item,
    id,
    entityType: "requirement",
    domain: "requirements",
    label,
    title: text(item.title || label),
    description: text(item.description || item.statement || label),
    subject: token(item.subject || condition.subject || specifications.subject, "functional_capability"),
    operator: text(item.operator || condition.operator || specifications.operator || ""),
    value: item.value ?? condition.value ?? specifications.value ?? null,
    unit: text(item.unit || condition.unit || specifications.unit || ""),
    tolerance: item.tolerance ?? condition.tolerance ?? specifications.tolerance ?? null,
    priority: token(item.priority, "required"),
    source: token(item.source, "model"),
    sourceState: sourceState(item),
    acceptanceCriteria: item.acceptance_criteria || item.acceptanceCriteria || null,
    verificationMethod: text(item.verification_method || item.verificationMethod || ""),
    status: statusState(item, "unverified"),
    confidence: clampConfidence(item.confidence, item.source === "user" ? 1 : 0.65),
    revisionIntroduced: item.revision_introduced || item.revisionIntroduced || null,
    functionIds: uniq(item.function_ids || item.linked_function_ids || item.linked_functions),
    verificationIds: uniq(item.verification_obligation_ids || item.linked_verification_obligations),
    artifactIds: uniq(item.artifact_ids || item.linked_artifacts),
    evidenceIds: uniq(item.evidence_ids),
    revisionState: token(item.revision_state, "unchanged"),
  };
}

function normalizeFunction(item, index) {
  const id = token(item.id, `function_${index + 1}`);
  const label = text(item.name || item.label || item.description || id.replaceAll("_", " "));
  return {
    ...item,
    id,
    entityType: "function",
    domain: token(item.domain, "cross_domain"),
    label,
    description: text(item.description || item.purpose || label),
    inputs: uniq(item.inputs),
    outputs: uniq(item.outputs),
    constraints: asObject(item.performance_constraints || item.constraints),
    requirementIds: uniq(item.requirement_ids),
    subsystemIds: uniq(item.subsystem_ids || item.allocated_subsystems),
    verificationIds: uniq(item.verification_obligation_ids || item.verification_ids),
    status: statusState(item),
    confidence: clampConfidence(item.confidence),
    sourceState: sourceState(item),
    revisionState: token(item.revision_state, "unchanged"),
  };
}

function normalizeSubsystem(item, index) {
  const id = token(item.id, `subsystem_${index + 1}`);
  const label = text(item.name || item.label || id.replaceAll("_", " "));
  return {
    ...item,
    id,
    entityType: "subsystem",
    domain: token(item.domain, "cross_domain"),
    label,
    purpose: text(item.purpose || item.summary || item.description || "Purpose not defined"),
    functionIds: uniq(item.function_ids || item.allocated_functions),
    componentIds: uniq(item.component_ids || item.contained_components || item.related_component_ids),
    interfaceIds: uniq(item.external_interface_ids || item.interface_ids),
    requirementIds: uniq(item.requirement_ids),
    artifactIds: uniq(item.artifact_ids || item.linked_artifacts),
    parameters: asObject(item.critical_parameters || item.parameters || item.specifications),
    issueIds: uniq(item.issue_ids || item.issues),
    status: statusState(item),
    confidence: clampConfidence(item.confidence),
    sourceState: sourceState(item),
    revisionState: token(item.revision_state, "unchanged"),
  };
}

function normalizeComponent(item, index) {
  const id = token(item.id, `component_${index + 1}`);
  const label = text(item.label || item.name || item.exact_part || id.replaceAll("_", " "));
  return {
    ...item,
    id,
    entityType: "component",
    domain: token(item.domain || item.discipline || item.layer, "electrical"),
    label,
    role: text(item.role || item.purpose || item.description || "Role not defined"),
    exactPart: text(item.exact_part || item.exactPart || ""),
    manufacturer: text(item.manufacturer || ""),
    partNumber: text(item.part_number || item.mpn || item.partNumber || ""),
    subsystemIds: uniq(item.subsystem_ids),
    functionIds: uniq(item.function_ids),
    requirementIds: uniq(item.requirement_ids),
    selectionStatus: token(item.selection_status || item.status, "unconfirmed"),
    selectionRationale: text(item.selection_rationale || item.rationale || item.why || item.role || ""),
    keyRatings: asObject(item.key_ratings || item.ratings || item.specifications),
    sourceState: sourceState(item),
    confidence: clampConfidence(item.confidence),
    bomItemId: text(item.bom_item_id || item.part_id || ""),
    schematicElementId: text(item.schematic_element_id || item.schematic_id || ""),
    firmwareModuleIds: uniq(item.firmware_module_ids || item.software_element_ids),
    physicalItemId: text(item.physical_item_id || item.prototype_part_id || ""),
    artifactIds: uniq([item.bom_item_id || item.part_id, item.schematic_element_id || item.schematic_id, item.physical_item_id || item.prototype_part_id, ...uniq(item.firmware_module_ids || item.software_element_ids)]),
    status: statusState(item, "unconfirmed"),
    revisionState: token(item.revision_state, "unchanged"),
  };
}

const ARCHITECTURE_EXTENSION_COLLECTIONS = [
  ["compute_nodes", "compute", "Compute node"],
  ["programmable_logic", "programmable_logic", "Programmable logic"],
  ["clock_domains", "timing", "Clock domain"],
  ["reset_domains", "timing", "Reset domain"],
  ["power_domains", "power", "Power domain"],
  ["isolation_boundaries", "power", "Isolation boundary"],
  ["control_loops", "control", "Control loop"],
  ["networks", "communications", "Network"],
  ["mechanical_constraints", "mechanical", "Mechanical constraint"],
  ["safety_functions", "safety", "Safety function"],
  ["redundancy_groups", "safety", "Redundancy group"],
  ["software_deployments", "software", "Software deployment"],
  ["real_time_constraints", "software", "Real-time constraint"],
  ["data_flows", "cross_domain", "Data flow"],
  ["thermal_zones", "mechanical", "Thermal zone"],
];

function normalizeArchitectureContract(item, index, collection, domain, typeLabel) {
  const id = token(item.id, `${collection}_${index + 1}`);
  const relatedIds = uniq([
    item.component_id, item.target_component_id, item.source_component_id, item.from_domain_id, item.to_domain_id,
    ...uniq(item.component_ids), ...uniq(item.owner_component_ids), ...uniq(item.consumer_ids),
    ...uniq(item.sensor_ids), ...uniq(item.controller_ids), ...uniq(item.actuator_ids),
    ...uniq(item.participant_ids), ...uniq(item.member_ids), ...uniq(item.software_element_ids),
    ...uniq(item.interface_ids), ...uniq(item.source_ids), ...uniq(item.destination_ids),
  ]);
  const label = text(item.name || item.label || `${typeLabel}: ${id.replaceAll("_", " ")}`);
  const responsibility = text(
    item.responsibility || item.description || item.purpose || item.role || item.execution_model ||
    item.control_strategy || item.protocol || item.constraint || item.safe_state || typeLabel
  );
  return {
    ...item,
    id,
    entityType: "architecture_contract",
    architectureCollection: collection,
    contractType: typeLabel,
    domain: token(item.domain || domain, domain),
    label,
    responsibility,
    relatedIds,
    requirementIds: uniq(item.requirement_ids),
    verificationIds: uniq(item.verification_obligation_ids || item.verification_ids),
    sourceState: sourceState(item),
    confidence: clampConfidence(item.confidence, 0.58),
    status: statusState(item, "unverified"),
    revisionState: token(item.revision_state, "unchanged"),
  };
}

function normalizeArchitectureContracts(source) {
  return ARCHITECTURE_EXTENSION_COLLECTIONS.flatMap(([collection, domain, label]) =>
    asArray(source[collection]).map((item, index) => normalizeArchitectureContract(item, index, collection, domain, label))
  );
}

function normalizeSoftware(item, index) {
  const id = token(item.id, `software_${index + 1}`);
  const label = text(item.name || item.label || id.replaceAll("_", " "));
  return {
    ...item,
    id,
    entityType: "software",
    domain: "software",
    label,
    responsibility: text(item.responsibility || item.description || item.purpose || "Responsibility not defined"),
    executionTarget: text(item.execution_target || item.execution_target_id || item.component_id || ""),
    inputs: uniq(item.inputs),
    outputs: uniq(item.outputs),
    hardwareDependencyIds: uniq(item.hardware_dependency_ids || item.hardware_dependencies),
    interfaceIds: uniq(item.interface_ids),
    timingConstraints: asObject(item.timing_constraints || item.timing),
    requirementIds: uniq(item.requirement_ids),
    functionIds: uniq(item.function_ids),
    subsystemIds: uniq(item.subsystem_ids),
    verificationIds: uniq(item.verification_obligation_ids || item.verification_ids),
    sourceArtifactId: text(item.source_artifact_id || item.linked_source_artifact || ""),
    sourceState: sourceState(item),
    confidence: clampConfidence(item.confidence),
    status: statusState(item),
    revisionState: token(item.revision_state, "unchanged"),
  };
}

function interfaceType(item = {}) {
  const raw = token(item.interface_type || item.kind || item.type || item.wire_kind, "unknown");
  const label = text(item.label || item.net_name || item.wire_label).toLowerCase();
  if (raw.includes("power") || ["power", "electrical_power", "rail"].includes(raw) || /vbat|vcc|vdd|gnd|battery|power/.test(label)) return "power";
  if (raw.includes("mechanical") || raw.includes("mount") || raw === "load") return "mechanical";
  if (raw.includes("thermal") || raw.includes("heat")) return "thermal";
  if (raw.includes("radio") || raw.includes("wireless") || raw.includes("rf")) return "wireless";
  if (raw.includes("software") || raw.includes("api")) return "software";
  if (raw.includes("analog")) return "analog";
  if (raw.includes("optical") || raw.includes("video")) return "optical";
  if (raw.includes("fluid")) return "fluid";
  if (raw.includes("human")) return "human";
  if (raw.includes("data") || raw.includes("bus") || raw.includes("digital") || raw.includes("signal")) return "data";
  return raw;
}

function normalizeInterface(item, index) {
  const from = text(item.from_component_id || item.from || item.source || item.source_component_id || "");
  const to = text(item.to_component_id || item.to || item.target || item.destination || item.destination_component_id || item.target_component_id || "");
  const id = token(item.id, `interface_${index + 1}`);
  return {
    ...item,
    id,
    entityType: "interface",
    domain: token(item.domain, "cross_domain"),
    label: text(item.label || item.net_name || item.wire_label || id.replaceAll("_", " ")),
    from,
    to,
    direction: token(item.direction, "bidirectional"),
    interfaceType: interfaceType(item),
    protocol: text(item.protocol || item.bus || item.interface || ""),
    railName: text(item.rail_name || item.net_name || item.wire_label || ""),
    nominalVoltage: item.nominal_voltage ?? item.voltage ?? null,
    voltageRange: item.voltage_range || item.input_range || null,
    current: item.current ?? item.current_a ?? null,
    peakCurrent: item.peak_current ?? item.peak_current_a ?? null,
    dataRate: item.data_rate ?? item.baud_rate ?? null,
    updateRate: item.update_rate ?? item.frequency ?? null,
    connector: text(item.connector || item.connector_type || ""),
    pinMapping: asObject(item.pin_mapping || { source_pin: item.from_pin, destination_pin: item.to_pin }),
    mechanicalConstraint: text(item.mechanical_constraint || item.mounting_constraint || ""),
    load: item.load ?? item.force ?? item.torque ?? null,
    thermalLimit: item.thermal_limit ?? item.temperature_limit ?? null,
    requirementIds: uniq(item.requirement_ids),
    verificationIds: uniq(item.verification_obligation_ids || item.verification_ids),
    evidenceIds: uniq(item.evidence_ids),
    status: statusState(item),
    sourceState: sourceState(item),
    confidence: clampConfidence(item.confidence),
    revisionState: token(item.revision_state, "unchanged"),
  };
}

function isProgrammable(component) {
  const haystack = `${component.label} ${component.role} ${component.kind || ""} ${component.exactPart}`.toLowerCase();
  return PROGRAMMABLE_TERMS.some((term) => haystack.includes(term));
}

function classifySubsystem(component) {
  const haystack = `${component.label} ${component.role} ${component.kind || ""} ${component.exactPart}`.toLowerCase();
  for (const [id, label, purpose, terms] of SUBSYSTEM_RULES) {
    if (terms.some((term) => haystack.includes(term))) return { id, label, purpose };
  }
  if (component.domain === "mechanical") return { id: "mechanical_structure", label: "Mechanical structure", purpose: "Support, locate, protect, and integrate physical elements." };
  return { id: "integration", label: "System integration", purpose: "Integrate remaining cross-domain components and interfaces." };
}


function matchingComponentIds(components, pattern) {
  return uniq(components.filter((component) => pattern.test(`${component.id} ${component.label} ${component.role} ${component.kind || ""} ${component.exactPart || ""} ${component.domain || ""}`)).map((component) => component.id));
}

function detailedDomainSubsystems(components) {
  const allText = components.map((component) => `${component.id} ${component.label} ${component.role} ${component.kind || ""} ${component.exactPart || ""}`).join(" ").toLowerCase();
  const details = [];
  const add = (record) => details.push(normalizeSubsystem({
    ...record,
    provenance: "derived_deterministically",
    source_artifact: "derived_domain_detail",
    confidence: 0.76,
  }, details.length));

  const hasMechanical = /chassis|frame|deck|payload|cargo|wheel|motor|battery|camera|lidar|tof|sensor|imu|mount|enclosure/.test(allText)
    || components.some((component) => component.domain === "mechanical");
  if (hasMechanical) {
    add({
      id: "mechanical_chassis_payload",
      label: "Chassis, payload deck, and stability",
      domain: "mechanical",
      purpose: "Carry the payload inside the vehicle envelope while keeping the battery and payload center of gravity stable during braking, turns, ramps, and floor transitions.",
      component_ids: matchingComponentIds(components, /chassis|frame|deck|payload|cargo|enclosure|battery/i),
      responsibilities: ["Define the load path into the wheel contact patches.", "Preserve clearance, stability, recovery access, and protected service points."],
    });
  }
  if (/motor|wheel|drivetrain|gearbox|encoder/.test(allText)) {
    add({
      id: "mechanical_drivetrain_mounting",
      label: "Drivetrain mounting and wheel geometry",
      domain: "mechanical",
      purpose: "Mount motors and wheels in aligned, symmetric stations with credible brackets, hubs, shaft retention, guarded clearances, and a common ground plane.",
      component_ids: matchingComponentIds(components, /motor|wheel|driver|chassis|frame/i),
      responsibilities: ["Keep wheel diameter and axle position consistent at every corner.", "Transfer traction and braking loads into the chassis without relying on visual-only joints."],
    });
  }
  if (/camera|lidar|tof|distance sensor|imu|fiducial/.test(allText)) {
    add({
      id: "mechanical_sensor_mounting",
      label: "Sensor mounting, protection, and field of view",
      domain: "mechanical",
      purpose: "Locate and protect the camera, IMU, and obstacle sensors so their axes, blind zones, fields of view, calibration datums, and service access match the control assumptions.",
      component_ids: matchingComponentIds(components, /camera|lidar|tof|distance|imu|sensor|chassis|frame/i),
      responsibilities: ["Prevent payload, wheels, vibration, or impacts from invalidating sensor coverage.", "Preserve cable routing, cleaning, replacement, and calibration access."],
    });
  }
  if (/battery/.test(allText)) {
    add({
      id: "mechanical_battery_service",
      label: "Battery retention and service access",
      domain: "mechanical",
      purpose: "Retain the battery low in the chassis, protect its connector and fuse path, and permit deliberate replacement without dismantling the product.",
      component_ids: matchingComponentIds(components, /battery|fuse|distribution|chassis|frame/i),
      responsibilities: ["Use positive hold-down, keyed connection, insulation, and strain relief.", "Keep battery service separate from moving parts and payload handling."],
    });
  }

  const programmable = components.filter(isProgrammable);
  if (programmable.length) {
    const realtime = matchingComponentIds(components, /stm32|microcontroller|mcu|real.?time|flight controller/i);
    const companion = matchingComponentIds(components, /raspberry|companion|computer|processor|linux|vision/i);
    if (/motor|encoder|driver|odometry|speed/.test(allText)) {
      add({
        id: "software_motion_control",
        label: "Real-time motion control and odometry",
        domain: "software",
        purpose: "Run deterministic wheel-speed control, encoder acquisition, odometry, acceleration limits, commanded braking, and command-versus-motion fault detection.",
        component_ids: uniq([...realtime, ...matchingComponentIds(components, /motor|encoder|driver|imu/i)]),
        responsibilities: ["Apply forward, reverse, ramp, threshold, and payload-dependent motion limits.", "Publish bounded odometry and motion-health state."],
      });
    }
    if (/camera|fiducial|marker|waypoint|route|localization|docking|imu/.test(allText)) {
      add({
        id: "software_route_localization",
        label: "Marker localization and route tracking",
        domain: "software",
        purpose: "Fuse encoder and IMU motion estimates with validated visual-marker observations, follow the predefined route, and stop when localization confidence or marker consistency is insufficient.",
        component_ids: uniq([...companion, ...matchingComponentIds(components, /camera|imu|encoder|controller/i)]),
        responsibilities: ["Validate marker identity, pose quality, route direction, and map version.", "Bound travel and uncertainty between corrections and latch route faults."],
      });
    }
    if (/obstacle|lidar|tof|watchdog|e.?stop|emergency|safety|relay|fault|driver/.test(allText)) {
      add({
        id: "software_safety_supervision",
        label: "Obstacle response and safety state machine",
        domain: "software",
        purpose: "Own stop-first behavior for obstacles, stale sensing, communications loss, controller-health loss, emergency stop, motor faults, and deliberate re-arm after a latched stop.",
        component_ids: uniq([...realtime, ...matchingComponentIds(components, /watchdog|emergency|relay|sensor|lidar|tof|driver/i)]),
        responsibilities: ["Use speed-dependent stopping zones and reject stale safety inputs.", "Verify deceleration and escalate to the independent hardware path when commanded braking fails."],
      });
    }
    if (/wifi|wi-fi|telemetry|command|usb|receiver|communication/.test(allText)) {
      add({
        id: "software_communications_service",
        label: "Command, telemetry, and service interfaces",
        domain: "software",
        purpose: "Validate supervisory commands, enforce moving heartbeat timeouts, publish bounded telemetry and fault context, and provide controlled configuration and firmware-update access.",
        component_ids: uniq([...companion, ...realtime, ...matchingComponentIds(components, /wifi|operator|command|usb|receiver|communication/i)]),
        responsibilities: ["Reject stale, malformed, out-of-sequence, or unauthorized motion commands.", "Separate safety heartbeat processing from noncritical status traffic."],
      });
    }
  }
  return details;
}

function legacyEntities(legacyMap) {
  const map = asObject(legacyMap);
  const nodes = asArray(map.nodes);
  const requirements = nodes.filter((node) => ["requirement", "requirements", "req"].includes(token(node.domain))).map(normalizeRequirement);
  const functions = nodes.filter((node) => token(node.domain) === "functions" || token(node.kind).includes("function")).map(normalizeFunction);
  const components = nodes.filter((node) => !["requirement", "requirements", "req", "functions"].includes(token(node.domain)) && asArray(node.related_component_ids).length)
    .map((node, index) => normalizeComponent({ ...node, id: node.related_component_ids[0] || node.id, label: node.label, role: node.summary, domain: node.domain, requirement_ids: node.requirement_ids }, index));
  const software = nodes.filter((node) => token(node.domain) === "software").map(normalizeSoftware);
  return { requirements, functions, components, software };
}

function deriveSubsystems(components, explicitSubsystems) {
  const explicit = explicitSubsystems.filter((subsystem) => subsystem.entityType === "subsystem");
  const byId = new Map(explicit.map((subsystem) => [subsystem.id, { ...subsystem }]));

  for (const component of components) {
    const knownAllocations = component.subsystemIds.filter((id) => byId.has(id));
    if (knownAllocations.length) {
      knownAllocations.forEach((id) => {
        const subsystem = byId.get(id);
        subsystem.componentIds = uniq([...subsystem.componentIds, component.id]);
      });
      component.subsystemIds = knownAllocations;
      continue;
    }
    const classification = classifySubsystem(component);
    if (!byId.has(classification.id)) {
      byId.set(classification.id, normalizeSubsystem({
        ...classification,
        domain: component.domain,
        provenance: "derived_deterministically",
        confidence: 0.7,
      }, byId.size));
    }
    const subsystem = byId.get(classification.id);
    subsystem.componentIds = uniq([...subsystem.componentIds, component.id]);
    subsystem.requirementIds = uniq([...subsystem.requirementIds, ...component.requirementIds]);
    component.subsystemIds = [subsystem.id];
  }

  const genericExplicit = explicit.some((item) =>
    (item.id === "software" && /^implement programmable behavior/i.test(item.purpose))
    || (item.id === "mechanical_structure" && /^support, locate, protect/i.test(item.purpose))
  );
  const details = (!explicit.length || genericExplicit) ? detailedDomainSubsystems(components) : [];
  const hasDetailedMechanical = details.some((item) => item.domain === "mechanical");
  const hasDetailedSoftware = details.some((item) => item.domain === "software");
  for (const detail of details) {
    const existing = byId.get(detail.id);
    if (existing) {
      existing.componentIds = uniq([...existing.componentIds, ...detail.componentIds]);
      existing.requirementIds = uniq([...existing.requirementIds, ...detail.requirementIds]);
      if (!existing.purpose || existing.purpose === "Purpose not defined") existing.purpose = detail.purpose;
    } else {
      byId.set(detail.id, detail);
    }
  }

  if (hasDetailedSoftware) {
    const generic = byId.get("software");
    if (generic && /^implement programmable behavior/i.test(generic.purpose)) byId.delete("software");
  } else if (!explicit.length && components.some(isProgrammable) && !byId.has("software")) {
    byId.set("software", normalizeSubsystem({
      id: "software",
      label: "Firmware and software",
      purpose: "Execute the allocated control, device-interface, configuration, communication, and fault-handling behavior with explicit states and verifiable outputs.",
      domain: "software",
      component_ids: components.filter(isProgrammable).map((component) => component.id),
      provenance: "derived_deterministically",
      confidence: 0.65,
    }, byId.size));
  }
  if (hasDetailedMechanical) {
    const generic = byId.get("mechanical_structure");
    if (generic && /^support, locate, protect/i.test(generic.purpose)) byId.delete("mechanical_structure");
  }

  return [...byId.values()];
}

function deriveFunctions(subsystems, explicitFunctions) {
  if (explicitFunctions.length) return explicitFunctions;
  return subsystems.map((subsystem, index) => normalizeFunction({
    id: `fn_${subsystem.id}`,
    label: subsystem.purpose.replace(/\.$/, ""),
    description: subsystem.purpose,
    subsystem_ids: [subsystem.id],
    requirement_ids: subsystem.requirementIds,
    domain: subsystem.domain,
    status: "unconfirmed",
    provenance: "derived_deterministically",
    confidence: 0.6,
  }, index));
}

function deriveSoftware(components, subsystems, functions, explicitSoftware) {
  const richExplicit = explicitSoftware.filter((item) => item.responsibility && item.responsibility !== "Responsibility not defined");
  const detailedSubsystems = subsystems.filter((item) => item.domain === "software");
  const genericExplicit = richExplicit.length === 1 && /^execute control, device-interface|^execute the project control/i.test(richExplicit[0].responsibility);
  if (richExplicit.length && !(genericExplicit && detailedSubsystems.length > 1)) return richExplicit;

  const targets = components.filter(isProgrammable);
  if (!targets.length && !detailedSubsystems.length) return [];
  const realtimeTargets = targets.filter((item) => /stm32|microcontroller|mcu|real.?time|flight controller/i.test(`${item.id} ${item.label} ${item.role}`));
  const companionTargets = targets.filter((item) => /raspberry|companion|computer|processor|linux|vision/i.test(`${item.id} ${item.label} ${item.role}`));

  const chooseTarget = (subsystem) => {
    const allocated = subsystem.componentIds.map((id) => components.find((component) => component.id === id)).filter((item) => item && isProgrammable(item));
    const semantic = `${subsystem.id} ${subsystem.label} ${subsystem.purpose}`;
    const preferred = /route|localization|fiducial|vision|camera|telemetry|wi.?fi|service|configuration/i.test(semantic) ? companionTargets : realtimeTargets;
    return allocated[0] || preferred[0] || targets[0] || null;
  };

  if (detailedSubsystems.length) {
    return detailedSubsystems.map((subsystem, index) => {
      const target = chooseTarget(subsystem);
      const linkedFunctions = functions.filter((item) => item.subsystemIds.includes(subsystem.id) || (!item.subsystemIds.length && item.domain === "software"));
      const responsibilities = uniq(subsystem.responsibilities);
      return normalizeSoftware({
        id: `sw_${subsystem.id}`,
        label: subsystem.label,
        responsibility: [subsystem.purpose, ...responsibilities.slice(0, 3)].filter(Boolean).join(" "),
        execution_target: target?.id || "",
        hardware_dependency_ids: uniq([...subsystem.componentIds, target?.id]),
        requirement_ids: subsystem.requirementIds,
        subsystem_ids: [subsystem.id],
        function_ids: linkedFunctions.map((item) => item.id),
        provenance: "derived_deterministically",
        confidence: Math.max(0.55, subsystem.confidence || 0.55),
      }, index);
    });
  }

  return [normalizeSoftware({
    id: "software_application",
    label: "Firmware application",
    responsibility: "Execute the allocated control, device-interface, configuration, telemetry, and fault-handling behavior with explicit states and verifiable outputs.",
    execution_target: targets[0]?.id || "",
    hardware_dependency_ids: targets.map((item) => item.id),
    provenance: "derived_deterministically",
    confidence: 0.55,
  }, 0)];
}

function enrichAllocations(model) {
  const subsystemById = new Map(model.subsystems.map((item) => [item.id, item]));
  const functionById = new Map(model.functions.map((item) => [item.id, item]));
  for (const component of model.components) {
    for (const subsystemId of component.subsystemIds) {
      const subsystem = subsystemById.get(subsystemId);
      if (subsystem) subsystem.componentIds = uniq([...subsystem.componentIds, component.id]);
    }
  }
  for (const fn of model.functions) {
    for (const subsystemId of fn.subsystemIds) {
      const subsystem = subsystemById.get(subsystemId);
      if (subsystem) subsystem.functionIds = uniq([...subsystem.functionIds, fn.id]);
    }
  }
  for (const requirement of model.requirements) {
    for (const functionId of requirement.functionIds) {
      const fn = functionById.get(functionId);
      if (fn) fn.requirementIds = uniq([...fn.requirementIds, requirement.id]);
    }
  }
}

export function deriveEngineeringHealth(model) {
  const findings = [];
  const add = (code, severity, entityType, entityId, message) => findings.push({ id: `${code.toLowerCase()}_${entityId}`, code, severity, entityType, entityId, message });
  const functionsByRequirement = new Map();
  model.functions.forEach((fn) => fn.requirementIds.forEach((id) => functionsByRequirement.set(id, [...(functionsByRequirement.get(id) || []), fn.id])));
  model.requirements.forEach((req) => {
    if (!(functionsByRequirement.get(req.id) || []).length) add("ARCH.REQUIREMENT_WITHOUT_FUNCTION", "needs_definition", "requirement", req.id, "Requirement has no allocated function.");
    if (!req.verificationMethod) add("ARCH.REQUIREMENT_WITHOUT_VERIFICATION", "needs_definition", "requirement", req.id, "Requirement has no verification method.");
  });
  model.functions.forEach((fn) => { if (!fn.subsystemIds.length) add("ARCH.FUNCTION_UNALLOCATED", "needs_review", "function", fn.id, "Function is not allocated to a subsystem."); });
  model.subsystems.forEach((subsystem) => { if (!subsystem.purpose || subsystem.purpose === "Purpose not defined") add("ARCH.SUBSYSTEM_PURPOSE_MISSING", "needs_definition", "subsystem", subsystem.id, "Subsystem has no clear purpose."); });
  model.components.forEach((component) => {
    if (!component.subsystemIds.length) add("ARCH.COMPONENT_WITHOUT_SUBSYSTEM", "needs_review", "component", component.id, "Component is not allocated to a subsystem.");
    if (!component.selectionRationale) add("ARCH.COMPONENT_WITHOUT_RATIONALE", "needs_definition", "component", component.id, "Component has no selection rationale.");
    if (isProgrammable(component) && !model.software.some((item) => item.executionTarget === component.id || item.hardwareDependencyIds.includes(component.id))) add("ARCH.PROGRAMMABLE_COMPONENT_WITHOUT_SOFTWARE", "needs_review", "component", component.id, "Programmable component has no software responsibility.");
  });
  model.interfaces.forEach((iface) => {
    if (!iface.from || !iface.to) add("ARCH.INTERFACE_ENDPOINT_MISSING", "blocking", "interface", iface.id, "Interface is missing a source or destination.");
    if (iface.interfaceType === "power" && iface.nominalVoltage == null && !iface.voltageRange) add("ARCH.POWER_INTERFACE_VOLTAGE_MISSING", "needs_definition", "interface", iface.id, "Power interface has no voltage constraint.");
    const highCurrent = iface.peakCurrent != null || iface.current != null || /battery|motor|esc|high current/i.test(iface.label);
    if (highCurrent && !iface.connector) add("ARCH.HIGH_CURRENT_CONNECTOR_MISSING", "needs_review", "interface", iface.id, "High-current interface has no connector information.");
    if (["data", "software"].includes(iface.interfaceType) && !iface.protocol) add("ARCH.DIGITAL_INTERFACE_PROTOCOL_MISSING", "needs_definition", "interface", iface.id, "Digital interface has no protocol.");
    if (iface.interfaceType === "mechanical" && !iface.mechanicalConstraint && iface.load == null) add("ARCH.MECHANICAL_INTERFACE_CONSTRAINT_MISSING", "needs_definition", "interface", iface.id, "Mechanical interface has no mounting or load constraint.");
  });
  model.verification.forEach((obligation) => {
    if (!uniq(obligation.evidence_ids).length) add("ARCH.VERIFICATION_WITHOUT_EVIDENCE", "information", "verification", token(obligation.id, "verification"), "Verification obligation has no current evidence.");
  });
  const order = { blocking: 0, needs_review: 1, needs_definition: 2, information: 3 };
  findings.sort((a, b) => (order[a.severity] ?? 9) - (order[b.severity] ?? 9) || a.code.localeCompare(b.code));
  return {
    findings,
    counts: Object.fromEntries(["blocking", "needs_review", "needs_definition", "information"].map((severity) => [severity, findings.filter((item) => item.severity === severity).length])),
  };
}

export function normalizeEngineeringSystemModel(systemModel, legacyMap = null, architecture = null) {
  const source = asObject(systemModel);
  const projection = asObject(legacyMap);
  const legacy = legacyEntities(projection);
  const architectureSource = asObject(architecture);
  const requirements = (asArray(source.requirements).length ? asArray(source.requirements) : legacy.requirements).map(normalizeRequirement);
  const components = (asArray(source.components).length ? asArray(source.components) : asArray(architectureSource.components).length ? asArray(architectureSource.components) : legacy.components).map(normalizeComponent);
  const explicitSubsystems = asArray(source.subsystems)
    .filter((item) => !["component", "software_element", "software", "function", "requirement", "typed_requirement"].includes(token(item?.kind || item?.entity_type || item?.entityType)))
    .map(normalizeSubsystem);
  const subsystems = deriveSubsystems(components, explicitSubsystems);
  const explicitFunctions = (asArray(source.functions).length ? asArray(source.functions) : legacy.functions).map(normalizeFunction);
  const functions = deriveFunctions(subsystems, explicitFunctions);
  const explicitSoftware = (asArray(source.software_elements).length ? asArray(source.software_elements) : legacy.software).map(normalizeSoftware);
  const software = deriveSoftware(components, subsystems, functions, explicitSoftware);
  const interfaces = (asArray(source.interfaces).length ? asArray(source.interfaces) : asArray(architectureSource.connections)).map(normalizeInterface);
  const architectureContracts = normalizeArchitectureContracts(source);
  const model = {
    schemaVersion: Number(source.schema_version || projection.version || 1),
    projectId: text(source.project_id || architectureSource.project_id),
    revision: Number(source.revision || projection.system_revision || architectureSource.architecture_revision || 1),
    updatedAt: text(source.updated_at || architectureSource.updated_at),
    requirements,
    functions,
    subsystems,
    components,
    software,
    interfaces,
    architectureContracts,
    parameters: asArray(source.parameters),
    decisions: asArray(source.decisions),
    evidence: asArray(source.evidence),
    verification: asArray(source.verification_items),
    artifactManifests: asObject(source.artifact_manifests),
    revisionHistory: asArray(source.revision_history),
    relationships: asArray(source.relationships || projection.relationships),
  };
  enrichAllocations(model);
  const health = asObject(source.architecture_health);
  model.health = asArray(health.findings).length ? health : deriveEngineeringHealth(model);
  model.entityById = new Map([
    ...requirements,
    ...functions,
    ...subsystems,
    ...components,
    ...software,
    ...interfaces,
    ...architectureContracts,
  ].map((item) => [item.id, item]));
  return model;
}

function relationship(id, from, to, type, label, extra = {}) {
  return { id: token(id, `rel_${from}_${to}`), from: token(from), to: token(to), type: token(type, "depends_on"), label: text(label || type), ...extra };
}

export function engineeringRelationships(model) {
  const rels = [];
  model.functions.forEach((fn) => {
    fn.requirementIds.forEach((reqId) => rels.push(relationship(`req_fn_${reqId}_${fn.id}`, reqId, fn.id, "satisfied_by", "Satisfied by function", { inferred: fn.sourceState !== "user_specified" })));
    fn.subsystemIds.forEach((subsystemId) => rels.push(relationship(`fn_sub_${fn.id}_${subsystemId}`, fn.id, subsystemId, "allocated_to", "Allocated to subsystem", { inferred: fn.sourceState !== "user_specified" })));
  });
  model.subsystems.forEach((subsystem) => subsystem.componentIds.forEach((componentId) => rels.push(relationship(`sub_component_${subsystem.id}_${componentId}`, subsystem.id, componentId, "contains", "Contains"))));
  model.components.forEach((component) => component.functionIds.forEach((fnId) => rels.push(relationship(`fn_component_${fnId}_${component.id}`, fnId, component.id, "implemented_by", "Implemented by"))));
  model.software.forEach((software) => {
    software.functionIds.forEach((fnId) => rels.push(relationship(`fn_software_${fnId}_${software.id}`, fnId, software.id, "implemented_by", "Implemented by software")));
    if (software.executionTarget) rels.push(relationship(`software_target_${software.id}_${software.executionTarget}`, software.id, software.executionTarget, "executes_on", "Executes on"));
    software.subsystemIds.forEach((subsystemId) => rels.push(relationship(`sub_software_${subsystemId}_${software.id}`, subsystemId, software.id, "contains", "Contains software")));
  });
  model.interfaces.forEach((iface) => {
    if (!iface.from || !iface.to) return;
    const relationType = iface.relationshipType || iface.relationship_type || iface.connectionType || iface.connection_type || iface.interfaceType || "interface";
    rels.push(relationship(iface.id, iface.from, iface.to, relationType, iface.label, {
      interfaceId: iface.id,
      interfaceType: iface.interfaceType,
      relationshipType: relationType,
    }));
  });
  asArray(model.architectureContracts).forEach((contract) => {
    contract.relatedIds.forEach((relatedId) => {
      if (relatedId && relatedId !== contract.id) rels.push(relationship(`contract_${contract.id}_${relatedId}`, contract.id, relatedId, "constrains", contract.contractType));
    });
    contract.requirementIds.forEach((requirementId) => rels.push(relationship(`req_contract_${requirementId}_${contract.id}`, requirementId, contract.id, "constrains", contract.contractType)));
  });
  asArray(model.relationships).forEach((item, index) => {
    const from = item.from || item.source;
    const to = item.to || item.target;
    if (from && to) {
      const relationType = item.relationship_type || item.relationshipType || item.type || item.kind;
      rels.push(relationship(item.id || `canonical_${index}`, from, to, relationType, item.label || relationType, item));
    }
  });
  const seen = new Set();
  return rels.filter((item) => {
    const signature = `${item.from}|${item.to}|${item.type}|${item.label}`;
    if (seen.has(signature) || !model.entityById.has(item.from) || !model.entityById.has(item.to)) return false;
    seen.add(signature);
    return true;
  });
}

const ENTITY_WIDTH = 258;
const ENTITY_HEIGHT = 132;
const COLUMN_GAP = 92;
const ROW_GAP = 22;

function entitySummary(entity) {
  if (entity.entityType === "requirement") {
    const constraint = entity.value != null ? `${entity.operator || ""} ${entity.value} ${entity.unit || ""}`.trim() : "Constraint not defined";
    return [constraint, entity.verificationMethod ? `Verify: ${entity.verificationMethod.replaceAll("_", " ")}` : "No verification method"];
  }
  if (entity.entityType === "function") return [entity.description, entity.subsystemIds.length ? `${entity.subsystemIds.length} allocation${entity.subsystemIds.length === 1 ? "" : "s"}` : "Unallocated"];
  if (entity.entityType === "subsystem") return [entity.purpose, `${entity.functionIds.length} function${entity.functionIds.length === 1 ? "" : "s"} · ${entity.componentIds.length} component${entity.componentIds.length === 1 ? "" : "s"}`];
  if (entity.entityType === "component") return [entity.role, entity.exactPart || entity.selectionRationale || "Selection not confirmed"];
  if (entity.entityType === "software") return [entity.responsibility, entity.executionTarget ? `Runs on ${entity.executionTarget}` : "Execution target not defined"];
  if (entity.entityType === "architecture_contract") return [entity.responsibility, entity.contractType];
  return [entity.label];
}

function filterEntities(entities, options) {
  const query = text(options.search).toLowerCase();
  const status = token(options.statusFilter, "all");
  const domain = token(options.domainFilter, "all");
  return entities.filter((entity) => {
    if (query && !`${entity.label} ${entity.description || ""} ${entity.purpose || ""} ${entity.role || ""} ${entity.id}`.toLowerCase().includes(query)) return false;
    if (status !== "all" && token(entity.status) !== status && token(entity.selectionStatus) !== status) return false;
    if (domain !== "all" && token(entity.domain) !== domain) return false;
    return true;
  });
}

function graphColumns(model, options) {
  if (options.view === "functions") return [
    { id: "requirements", label: "Requirements", entities: model.requirements, maxColumns: model.requirements.length > 6 ? 2 : 1 },
    { id: "functions", label: "Functions", entities: model.functions, maxColumns: model.functions.length > 8 ? 3 : model.functions.length > 4 ? 2 : 1 },
    { id: "subsystems", label: "Allocated subsystems", entities: model.subsystems, maxColumns: model.subsystems.length > 8 ? 3 : model.subsystems.length > 4 ? 2 : 1 },
  ];
  const implementation = options.level === "component"
    ? [...model.components, ...model.software, ...asArray(model.architectureContracts)]
    : [];
  return [
    { id: "requirements", label: "Requirements", entities: model.requirements, maxColumns: model.requirements.length > 6 ? 2 : 1 },
    { id: "subsystems", label: "Subsystems", entities: model.subsystems, maxColumns: model.subsystems.length > 8 ? 3 : model.subsystems.length > 4 ? 2 : 1 },
    ...(implementation.length ? [{ id: "implementation", label: "Components and software", entities: implementation, maxColumns: implementation.length > 18 ? 4 : implementation.length > 8 ? 3 : 2 }] : []),
  ];
}

function routeEdge(source, target, offsetIndex = 0) {
  const start = { x: source.x + source.width, y: source.y + source.height / 2 };
  const end = { x: target.x, y: target.y + target.height / 2 };
  if (target.x > source.x) {
    // Route through the whitespace above each grouped bank. This prevents links
    // to a second or third bank column from cutting through the cards before it.
    const exitX = start.x + 12;
    const entryX = end.x - 12;
    const busY = 42 + (offsetIndex % 4) * 4;
    return {
      start,
      end,
      path: `M ${start.x} ${start.y} L ${exitX} ${start.y} L ${exitX} ${busY} L ${entryX} ${busY} L ${entryX} ${end.y} L ${end.x} ${end.y}`,
      labelX: Math.round((exitX + entryX) / 2),
      labelY: busY,
    };
  }
  const outsideX = Math.max(start.x, end.x) + 44 + (offsetIndex % 4) * 12;
  return { start, end, path: `M ${start.x} ${start.y} L ${outsideX} ${start.y} L ${outsideX} ${end.y} L ${end.x} ${end.y}`, labelX: outsideX, labelY: Math.round((start.y + end.y) / 2) };
}

function systemOverviewRelationships(model, includeImplementation = false) {
  const result = [];
  const functionById = new Map(model.functions.map((item) => [item.id, item]));
  const subsystemById = new Map(model.subsystems.map((item) => [item.id, item]));
  model.requirements.forEach((requirement) => {
    const functions = model.functions.filter((fn) => requirement.functionIds.includes(fn.id) || fn.requirementIds.includes(requirement.id));
    const allocations = new Map();
    functions.forEach((fn) => fn.subsystemIds.forEach((subsystemId) => {
      if (!subsystemById.has(subsystemId)) return;
      if (!allocations.has(subsystemId)) allocations.set(subsystemId, []);
      allocations.get(subsystemId).push(fn.id);
    }));
    allocations.forEach((functionIds, subsystemId) => {
      result.push(relationship(
        `overview_${requirement.id}_${subsystemId}`,
        requirement.id,
        subsystemId,
        "satisfied_by",
        functionIds.length === 1 ? "Satisfied by 1 function" : `Satisfied by ${functionIds.length} functions`,
        { inferred: functionIds.some((id) => functionById.get(id)?.sourceState !== "user_specified"), viaFunctionIds: functionIds },
      ));
    });
  });
  if (includeImplementation) {
    engineeringRelationships(model)
      .filter((item) => ["contains", "implements"].includes(item.type))
      .forEach((item) => result.push(item));
  }
  return result;
}

function placeEntityGroup(group, startX) {
  const entities = group.entities;
  const columnCount = Math.max(1, Math.min(Number(group.maxColumns) || 1, entities.length || 1));
  const rowCount = Math.max(1, Math.ceil(entities.length / columnCount));
  const nodes = [];
  entities.forEach((entity, index) => {
    const columnIndex = Math.floor(index / rowCount);
    const rowIndex = index % rowCount;
    nodes.push({
      ...entity,
      x: startX + columnIndex * (ENTITY_WIDTH + 24),
      y: 62 + rowIndex * (ENTITY_HEIGHT + ROW_GAP),
      width: ENTITY_WIDTH,
      height: ENTITY_HEIGHT,
      columnId: group.id,
      groupColumnIndex: columnIndex,
      groupRowIndex: rowIndex,
      summaryLines: entitySummary(entity).filter(Boolean).slice(0, 2),
    });
  });
  const width = columnCount * ENTITY_WIDTH + Math.max(0, columnCount - 1) * 24;
  const height = 88 + rowCount * (ENTITY_HEIGHT + ROW_GAP);
  return {
    nodes,
    header: { id: group.id, label: group.label, x: startX, y: 18, width, count: entities.length },
    width,
    height,
  };
}

export function buildEngineeringGraph(model, options = {}) {
  const settings = { view: "system", level: "subsystem", search: "", statusFilter: "all", domainFilter: "all", expandedSubsystemIds: [], ...options };
  const groups = graphColumns(model, settings)
    .map((column) => ({ ...column, entities: filterEntities(column.entities, settings) }))
    .filter((column) => column.entities.length);
  const nodes = [];
  const columnHeaders = [];
  let cursorX = 36;
  let maxHeight = 420;
  groups.forEach((group) => {
    const placed = placeEntityGroup(group, cursorX);
    nodes.push(...placed.nodes);
    columnHeaders.push(placed.header);
    maxHeight = Math.max(maxHeight, placed.height);
    cursorX += placed.width + COLUMN_GAP;
  });
  const nodeById = new Map(nodes.map((node) => [node.id, node]));
  let rawRelationships;
  if (settings.view === "functions") {
    rawRelationships = engineeringRelationships(model).filter((rel) => ["satisfied_by", "allocated_to"].includes(rel.type));
  } else {
    rawRelationships = systemOverviewRelationships(model, settings.level === "component");
  }
  const relationships = rawRelationships
    .filter((rel) => nodeById.has(rel.from) && nodeById.has(rel.to))
    .map((rel, index) => ({ ...rel, ...routeEdge(nodeById.get(rel.from), nodeById.get(rel.to), index) }));
  const width = Math.max(620, cursorX - COLUMN_GAP + 32);
  return { nodes, relationships, columns: columnHeaders, bounds: { x: 0, y: 0, width, height: maxHeight }, nodeById };
}

export function tracePath(model, selectedId) {
  if (!selectedId) return { nodeIds: new Set(), relationshipIds: new Set() };
  const relationships = engineeringRelationships(model);
  const nodeIds = new Set([selectedId]);
  const relationshipIds = new Set();
  let changed = true;
  while (changed) {
    changed = false;
    relationships.forEach((rel) => {
      if (nodeIds.has(rel.from) || nodeIds.has(rel.to)) {
        if (!nodeIds.has(rel.from)) { nodeIds.add(rel.from); changed = true; }
        if (!nodeIds.has(rel.to)) { nodeIds.add(rel.to); changed = true; }
        relationshipIds.add(rel.id);
      }
    });
  }
  return { nodeIds, relationshipIds };
}

export function traceabilityRows(model) {
  const functionsByRequirement = new Map();
  model.functions.forEach((fn) => fn.requirementIds.forEach((id) => functionsByRequirement.set(id, [...(functionsByRequirement.get(id) || []), fn])));
  return model.requirements.map((requirement) => {
    const functions = functionsByRequirement.get(requirement.id) || [];
    const subsystemIds = uniq(functions.flatMap((fn) => fn.subsystemIds));
    const subsystems = subsystemIds.map((id) => model.subsystems.find((item) => item.id === id)).filter(Boolean);
    const componentIds = uniq(subsystems.flatMap((item) => item.componentIds));
    const components = componentIds.map((id) => model.components.find((item) => item.id === id)).filter(Boolean);
    const software = model.software.filter((item) => item.functionIds.some((id) => functions.some((fn) => fn.id === id)) || item.requirementIds.includes(requirement.id));
    const verification = model.verification.filter((item) => uniq(item.requirement_ids).includes(requirement.id) || requirement.verificationIds.includes(text(item.id)));
    const evidence = model.evidence.filter((item) => verification.some((obligation) => uniq(obligation.evidence_ids).includes(text(item.id))) || requirement.evidenceIds.includes(text(item.id)));
    const artifacts = uniq([...requirement.artifactIds, ...components.flatMap((item) => item.artifactIds), ...software.map((item) => item.sourceArtifactId)]);
    return { requirement, functions, subsystems, components, software, verification, evidence, artifacts, covered: functions.length > 0 && subsystems.length > 0, verified: evidence.length > 0 };
  });
}

export function interfaceFilterOptions(model) {
  return [...new Set(model.interfaces.map((item) => item.interfaceType).filter(Boolean))].sort();
}

export function engineeringHeaderMetrics(model) {
  const allocatedFunctions = model.functions.filter((fn) => fn.subsystemIds.length).length;
  const coveredRequirements = traceabilityRows(model).filter((row) => row.covered).length;
  const confirmedInterfaces = model.interfaces.filter((item) => ["confirmed", "current", "verified", "compatible"].includes(item.status)).length;
  return {
    requirements: model.requirements.length ? `${coveredRequirements} of ${model.requirements.length}` : "Not defined",
    functions: model.functions.length ? `${allocatedFunctions} of ${model.functions.length}` : "Not defined",
    interfaces: model.interfaces.length ? `${confirmedInterfaces} of ${model.interfaces.length}` : "Not evaluated",
    issues: model.health.findings.length ? String(model.health.findings.length) : "None",
  };
}
