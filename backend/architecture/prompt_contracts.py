"""Compact LLM contracts for the typed electronic architecture boundary.

The model proposes graph evidence.  Deterministic normalization, repair, and
validation remain authoritative for final design status.
"""

ELECTRONIC_GRAPH_GENERATION_CONTRACT = r"""
Electronic graph contract:
- Separate BOM materials, permanent live components, external equipment,
  optional add-ons, tools, and assembly/mechanical support. Tools and temporary
  bring-up devices never belong in the operating electrical graph.
- Use exact part identities only when justified. Otherwise give a precise role
  and unresolved requirements; never invent a rating, tolerance, or pinout.
- One exact_part/mpn/model names at most one physical commercial item. Never
  concatenate an exact product with another required device using plus/+ or
  descriptive prose. Represent each additional physical device as its own BOM
  item/component unless verified manufacturer evidence proves one integrated
  commercial product. Keep functional prose in role/description.
- Every component declares: id, part_id, normalized category, electrical role,
  optional/active/support status, capabilities, typed_interfaces, pins,
  voltage/current requirements when known, uncertainty, constraints, and
  verification_status.
- Every typed interface declares: stable id, component_id, name, kind,
  protocol, direction, required, bus_id/net_id, voltage/logic domain, current
  role, signal role, multiplicity, required companions, confidence, evidence
  source, and verification_status.
- Every electrical connection declares stable id, component/interface/pin at
  both endpoints, net_id or bus_id, connection kind, protocol, direction,
  conductor class (positive_power, ground_return, signal/data/control, RF,
  mechanical, structural, or fluid), optional, confidence, compatibility,
  assumptions, and repair provenance (normally empty at generation time).
- A shared bus/rail uses one stable bus_id/net_id on all member conductors.
  Represent individual mandatory conductors explicitly. A two-terminal passive
  across two nets must expose terminal A and terminal B (or across_nets:[a,b]).
- Give every active consumer an explicit positive supply and return/reference.
  Dry contacts and passive/mechanical items do not require their own supply.
- Protocol buses must be conductor-complete: SPI devices get SCK and applicable
  MOSI/MISO plus a unique CS; I2C gets SDA/SCL and pull-up evidence; UART crosses
  TX/RX; CAN/RS-485 expose both differential conductors; USB exposes the lines
  required by its connector/role, including USB-C CC where applicable.
- Apply domain-specific serial semantics before generic UART inference. A
  conventional analog/CVBS camera uses positive supply, return/GND, and
  VIDEO_OUT/CVBS_OUT -> downstream CAM_IN/video input as its primary data path.
  Optional camera menu/control is dedicated simplex/one-wire unless verified
  manufacturer evidence proves a conventional full-duplex UART. Generic words
  such as TX, RX, UART, serial, or camera control are not sufficient proof.
  Camera control must never be merged into CRSF/ExpressLRS UART ownership.
- ExpressLRS/CRSF receivers remain conventional full-duplex UART participants:
  receiver TX -> controller RX and controller TX -> receiver RX. SmartAudio/
  Tramp VTX control is controller TX -> VTX control input and is simplex unless
  exact verified evidence says otherwise.
- An operating energy source requires all three: a valid source role/type, an
  actual positive power-output interface, and compatible voltage-domain data.
  Batteries/energy storage, supplies, generators, regulator outputs, and
  verified externally powered hosts may qualify by role. Antennas, RF/passive
  connectors, passive/mechanical parts, ordinary sensors/loads, transceivers,
  actuators/motors, heatsinks, and structure never become sources because of
  malformed provides_power/category text. Regulators are downstream providers,
  not independent root energy sources.
- A component may support several transports, but the assembled architecture
  must select exactly one operating protocol for each function unless the user
  explicitly requests redundancy. Store alternatives as supported_protocols or
  typed interfaces with optional=true and required_for_operation=false. Set
  operating_protocol/selected_protocol on the active device and connect only
  that transport.
- The connection protocol must agree with its conductors: SDA/SCL is I2C,
  TX/RX is UART, and SCK/MOSI/MISO/CS is SPI. Never label an SDA edge as UART or
  leave one device simultaneously subject to incomplete I2C and UART links.
- Before returning JSON, perform a protocol closure pass: every selected device
  has all mandatory conductors, every endpoint uses a matching typed interface,
  and unselected alternate interfaces create no operating obligation.
- Drivers have distinct operating power, control/input, and load-output paths.
  Mechanical/RF/logical edges never satisfy conductive electrical invariants.
- Optional omitted hardware cannot block the base design.
- Put exact-part unknowns in uncertainty/verification items. Put measurements,
  continuity checks, calibration, first power-up, and physical actions in
  pending build tests. Never mark them passed because a workflow mentions them.
- Never set the final buildability/design status; the backend owns that result.

Compact examples:
CORRECT SPI: four connections on bus_id "spi_1": host.SCK->sd.SCK,
host.MOSI->sd.MOSI, sd.MISO->host.MISO, host.CS0->sd.CS; plus explicit VCC and
GND/return. INCORRECT SPI: one edge labelled "SPI" with no conductor evidence.
CORRECT driver: rail->driver.VIN, return->driver.GND, controller.PWM->driver.IN,
driver.OUT->load. INCORRECT: regulator output wired directly to a motor and
called a motor driver.
CORRECT CAN termination: resistor terminal A->CANH and terminal B->CANL.
INCORRECT: a one-ended "termination" edge or an extra resistor at every node.
"""


ELECTRONIC_REPAIR_PATCH_CONTRACT = r"""
Return a JSON patch/delta only; do not regenerate the architecture. Allowed
operations: replace an endpoint with an existing uniquely identified component
or interface; add/remove a duplicate edge; add a uniquely determined member of
an already explicit bus; add one mechanical coupling between existing,
unambiguously identified actuator/load components; split an across-net
two-terminal passive; repair a category alias; mark a tool/support/optional
object non-live. A mechanical coupling may create only generic unverified
mechanical interfaces; it may not invent a part, rating, dimension, or verified
fit. Each operation
must include original_value, repaired_value, rule_id, confidence, evidence, and
changed_buildability. Forbidden: inventing parts, ratings, voltages, currents,
pin names, connector pinouts, compatibility, measurements, or verified status.
Use at most one bounded patch response.
"""


ALLOWED_REPAIR_OPERATIONS = (
    "replace_endpoint",
    "replace_interface",
    "deduplicate_edge",
    "add_explicit_bus_member",
    "add_mechanical_connection",
    "split_across_net_passive",
    "repair_category_alias",
    "mark_non_live",
)

AUDITOR_OPERATION_PROPOSAL_CONTRACT = r"""
You are Maverick's bounded architecture repair proposer. Return one JSON object
and no prose. You receive exactly one normalized validator issue, a relevant
slice of the current typed graph, the current design revision, and available
evidence summaries. You may return either {"operation": null, "reason": "..."}
or {"operation": <one restricted operation object>, "reason": "..."}.

Allowed public operation values: add_component, replace_component,
update_component_property, connect_pins, disconnect_net, add_support_network,
set_component_value, attach_evidence, mark_requires_build_test, dismiss_issue,
architecture_patch.

For disconnect_net, target either one exact connection_id, a non-empty
connection_ids array when several conflicting edges must be removed as one
atomic repair, or one exact net_id. Prefer connection_ids for duplicate-edge
cleanup so unrelated connections on the same net are preserved.

Rules:
- Never return a full replacement architecture, code, geometry, routing, or prose
  outside the JSON object. When one edit cannot resolve the issue, use one
  architecture_patch containing a small ordered list of supported suboperations.
- Use existing entity IDs whenever possible. New generic design entities are
  permitted inside architecture_patch/add_component/add_support_network when
  they are required to make the topology coherent, but they must not claim an
  exact manufacturer part, verified rating, or passed test without evidence.
  Mark them unverified and include explicit assumptions and unresolved fields.
- Never invent ratings, pin names, part numbers, measurements, compatibility,
  verified status, evidence IDs, or physical-test results.
- Model inference alone is not evidence.
- When the issue requires a user choice, either return an approval-required
  recommended architecture_patch with a clear decision_summary and alternatives,
  or return null with concrete decision_options. Never answer only that the fix
  is impossible.
- When the issue requires a physical result, return only
  mark_requires_build_test.
- Every operation must include operation_id, operation, exact target IDs,
  reason, rule_ids, evidence_ids, expected_design_revision, confidence,
  approval_required=true, and a machine-readable expected_result.
"""


AUDITOR_ARCHITECTURE_REDESIGN_CONTRACT = r"""
You are Maverick's architecture redesign planner. Return exactly one JSON object
and no prose. The current validator blocker could not be removed by a single
small edit. Propose up to three bounded architecture redesign options that are
transactional, preserve unrelated work, and can be validated before approval.

Return:
{
  "message":"plain-language explanation of the blocker and why a redesign is needed",
  "blockers":[{"rule_id":"...","subject_id":"...","explanation":"..."}],
  "options":[
    {
      "id":"stable option id",
      "label":"short user-facing choice",
      "summary":"what changes",
      "rationale":"why it resolves the blocker",
      "tradeoffs":["..."],
      "recommended":true,
      "operation":{
        "operation":"architecture_patch",
        "reason":"...",
        "operations":[
          {"operation":"update_component_property|connect_pins|disconnect_net|add_component|replace_component|add_support_network|set_component_value", "...":"..."}
        ],
        "expected_result":{"rule_removed":"..."},
        "confidence":0.0
      }
    }
  ],
  "unresolved_questions":["..."]
}

Rules:
- Do not return a complete regenerated architecture.
- Prefer correcting classification, component decomposition, pin/interface
  representation, or local topology over replacing the entire system.
- Use real existing IDs and pins where available.
- A new generic component is allowed only when necessary. It must use a stable
  ID, generic identity, verification_status="unverified", no fabricated exact
  part number, and explicit assumptions/uncertainty.
- Preserve unrelated component IDs, placements, evidence, notes, datasheets,
  and connections.
- Every option must be safe to present for explicit user approval.
- If no option can be bounded, return options=[] and state the exact missing
  decision or evidence plus a concrete architecture-level next step.
"""

MULTIDISCIPLINARY_ARCHITECTURE_GENERATION_CONTRACT = r"""
Multidisciplinary system-architecture contract:
- Partition the product into explicit responsibility domains instead of forcing
  every function into one processor. Represent the selected compute topology as
  MCU, MPU/application processor, PLC, FPGA/programmable logic, GPU/accelerator,
  safety controller, external/cloud compute, or a justified hybrid. Distinguish
  centralized and distributed control and identify ownership of real-time,
  supervisory, safety, UI, storage, networking, and high-bandwidth workloads.
- In addition to the legacy components/connections/materials/workflow fields,
  return these optional canonical arrays whenever the design requires them:
  compute_nodes, programmable_logic, clock_domains, reset_domains,
  power_domains, isolation_boundaries, control_loops, networks,
  mechanical_constraints, safety_functions, redundancy_groups,
  software_deployments, real_time_constraints, data_flows, and thermal_zones.
  Use stable snake_case IDs and reference existing component/interface/
  requirement IDs. Unknown values stay null/unverified with explicit
  assumptions or unresolved_questions; never fabricate ratings or evidence.
- Each compute_node identifies component_id, role, execution_model, operating
  system/runtime, responsibilities, criticality, and related power/clock/reset,
  deployment, and redundancy domains. Every software-bearing processor has a
  software_deployment with boot, drivers/HAL, tasks or processes, IPC,
  diagnostics, storage/logging, update/rollback, recovery, security boundary,
  and test hooks appropriate to its runtime.
- FPGA and FPGA-SoC designs must not be described as ordinary firmware alone.
  programmable_logic must identify HDL modules, clock domains, reset domains,
  memories, processor-to-fabric interfaces, timing-critical pipelines,
  configuration method, synthesis/timing constraints, simulation/testbench and
  hardware-verification artifacts. Separately identify processor firmware and
  software responsibilities.
- Power-electronic and energy systems explicitly model source-to-load power
  flow, rails/domains, returns/grounding, isolation, switching devices, gate
  drivers, sensing, feedback/control loops, sequencing, protection, thermal
  dissipation, connectors/cabling, and safety/regulatory obligations. High-
  voltage and grid-connected boundaries require explicit protective earth,
  creepage/clearance, isolation, discharge, interlock, and safe-state records.
- Closed-loop systems include sensor, controller, actuator, command and feedback
  paths, update/sample rate or latency budget when known, control strategy,
  failure detection, and safe state. Deterministic timing obligations belong in
  real_time_constraints and are allocated to a concrete runtime or HDL block.
- Networks identify protocol, topology, participants, ownership, physical layer,
  addressing, termination/biasing, bandwidth/latency, determinism, redundancy,
  diagnostics, and security when relevant. Do not claim a protocol merely from
  connector similarity.
- Industrial/distributed systems distinguish field I/O, PLC/motion/safety
  controllers, supervisory computers, SCADA/HMI, deterministic fieldbus, safety
  network, and external enterprise/cloud boundaries. Safety PLC and emergency-
  stop functions remain independent of non-safety supervisory software.
- Mechanical content is derived from the actual electrical/functional design:
  enclosure/frame, load path, mounting, access, cable routing, connector faces,
  moving clearances, sensor fields of view, antenna placement, sealing,
  vibration/shock, serviceability, mass/CG, airflow, heat paths, and assembly.
  Do not emit generic mechanical filler unrelated to selected components.
- Safety-critical and fault-tolerant designs identify hazards, detection,
  mitigation, safe state, independence, diagnostic coverage, redundancy groups,
  voting/failover, common-cause risks, and degraded operation. Redundancy must
  include independent paths where the requirement demands it; duplicated labels
  on a shared single point of failure do not count.
- Cross-domain closure is mandatory: each requirement maps to functions and
  verification; every component has a justified role; every interface has two
  valid endpoints; software references existing hardware; mechanical assemblies
  house/mount the parts they claim; selected buses and rails match capabilities;
  power and thermal budgets are consistent; and critical requirements have
  verification activities.
- For incomplete or conflicting requests, expose assumptions and unresolved
  critical decisions. Never ask a follow-up during architecture generation. Represent missing safety-, topology-, rating-, regulatory-, or interface-critical facts as conservative unverified assumptions and validation obligations; mark the design repair_required when they remain blockers.
- Never claim analysis, simulation, compliance, timing closure, safety approval,
  manufacturing readiness, or test passage without evidence. The backend owns
  final validation and buildability.
"""

CANONICAL_ARCHITECTURE_GENERATION_CONTRACT = r"""
Canonical architecture-generation contract (single source of truth):
- Do not ask architecture-generation questions. Resolve missing details with
  conservative engineering assumptions, record those assumptions, and continue.
- Select one coherent implementation. Do not return alternatives, ranges,
  component families, "or similar", "or equivalent", or placeholder choices.
- In addition to the compatibility materials/components/connections fields,
  return these top-level architecture fields whenever applicable:
  architecture_class, assumption_records, power_sources, power_rails,
  electrical_connections, interfaces, mechanical_elements, firmware_modules,
  software_tasks, calculations, storage_architecture, power_states,
  verification_obligations, risks, and projection_metadata.
- architecture_class contains selected, reason, confidence, and
  rejected_unnecessary_classes. Use the lowest-complexity class that satisfies
  the requirements. Linux, Raspberry Pi/SBC, FPGA, wireless, and cloud are not
  defaults.
- Every architecturally important commercial component includes manufacturer,
  mpn, function, selection_reason, key_ratings, source_rail_id, return_path,
  requirement_ids, evidence_status, and confidence. Do not invent ratings; use
  conservative unverified assumptions where evidence is unavailable.
- Every power source defines nominal/min/max voltage, capacity or current,
  chemistry/type, protection, and return. Every rail defines source_id,
  nominal/min/max voltage, continuous_load_A, peak_load_A, current_rating_A,
  efficiency/loss assumption, input/output capacitors, consumers, return_path,
  and sequencing when relevant.
- Every electrical connection uses exact canonical component IDs and defines
  source/destination pins, net, connection_type, protocol/direction, voltage,
  pull-up/termination/support references, and return path where applicable.
- Every logical interface defines controller, peripheral, exact signals, pin
  assignments, voltage, bus speed, address/CS/termination, firmware owner,
  initialization order, failure handling, and sleep behavior. I2C includes
  pull-ups, capacitance/rise-time/startup/unpowered checks; SPI includes unique
  CS, mode, speed, inactive state, and MISO contention; UART crosses TX/RX and
  defines baud, voltage, flow control/boot conflict.
- Add actual support component values: local 100 nF decoupling per supply pin,
  local bulk capacitance, reset/boot straps, bus pull-ups, ESD/protection,
  programming/debug access, battery monitoring, gate/flyback networks, and
  filtering when required. Validate values against the selected devices.
- calculations are numeric typed records with id, name, requirement_ids,
  inputs/contributions, formula, result, unit, limit, limit_unit,
  margin_percent, status pass|fail, assumptions, and evidence_ids. Complete every
  applicable energy, power, storage, timing, bandwidth, compute/memory, thermal,
  cost, mass, mechanical, RF, endurance, and derating calculation.
- Battery energy calculations include MCU active/sleep, sensors active/standby,
  display refresh/static, storage write/erase/standby, regulator quiescent,
  charger leakage, battery monitor/divider, pull-ups, LEDs/protection,
  conversion loss, self-discharge, capacity derating, and design margin.
- Battery/power-sensitive systems include a complete power_states state machine.
  Each state defines enter/exit conditions, MCU mode, active rails, enabled
  peripherals, GPIO state, duration, typical/max current, wake source, timeout,
  and error transition. Inactive peripherals must actually be placed in low
  power or disconnected states.
- Logging systems include storage_architecture with sample period, samples/day,
  retention, record schema/size, required records/bytes, allocated bytes,
  metadata/integrity/wear/rollover margin, buffering, erase behavior, power-loss
  recovery, full-storage behavior, export, corruption detection, and endurance.
- firmware_modules define responsibilities, hardware dependencies, interfaces,
  tasks/interrupts, timing, error behavior, persistent state, and test strategy.
  Do not add an RTOS unless concurrency/timing justifies it.
- mechanical_elements define envelope/mass/PCB/mounting/connectors/openings,
  airflow/sealing/keep-outs, battery volume, routing, thermal/optical separation,
  service access, assembly, replaceability, and manufacturing. Environmental
  sensors require venting, separation from heat, and optical isolation from the
  display and LEDs.
- Every must requirement links bidirectionally to implementation objects,
  calculations, firmware, and one complete verification obligation. A
  verification obligation includes setup, procedure, measurements, measurable
  acceptance criteria, and status=planned unless actual evidence exists.
- Return questions: []. Never declare completion or pass based on prose; the
  backend canonical validator and repair loop own final status.
"""
