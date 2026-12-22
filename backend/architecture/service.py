import json
import hashlib
import os
import re

from collections import defaultdict
from copy import deepcopy
import time

from llm import call_llm_json, looks_like_truncated_json, parse_json_from_llm, raw_response_ended_cleanly
from evidence_contract import normalized_material_evidence_contract, salvage_legacy_material_evidence
from .capabilities import infer_capabilities, is_safety_control_component
from .display_contract import build_display_graph
from .design_intent import (
    DesignIntentError,
    design_intent_to_model_contract,
    normalize_design_intent_revision,
    validate_design_intent_coverage,
)
from .electronic_engine import run_electronic_engine
from .interface_semantics import component_requires_driver_path
from .electronic_model import graph_fingerprint, infer_protocol, extract_signal_roles
from .electronic_repair import split_combined_power_return_connections
from .implementation_identity import (
    normalize_architecture_identity,
    repair_composite_implementation_identities,
)
from .first_pass_defaults import (
    apply_first_pass_engineering_defaults,
    materialize_required_passives,
    normalize_series_power_switches,
)
from .peripheral_defaults import repair_unambiguous_peripheral_harnesses
from .semantic_contracts import hard_energy_source_exclusion
from .generation_policy import (
    MODEL_AUTHORED_CORE_PROMPT,
    compact_design_intent,
    compact_evidence_context,
    domain_prompt_flags,
    normalize_architecture_operation,
    should_reuse_existing_architecture,
)
from .graph_cleanup import (
    edge_operating_kind,
    is_live_external_interface,
    promote_required_mechanical_load_materials,
    repair_obvious_self_loops,
    should_bypass_temporary_support,
    temporary_support_review_message,
)
from .kinds import is_permanent_protection_text, is_temporary_support_text
from .llm_patch import apply_repair_patch
from .model_contract import (
    MODEL_CONTRACT_SCHEMA,
    contract_prompt_text,
    load_cached_model_contract,
    model_contract_cache_key,
    normalize_model_contract,
    save_cached_model_contract,
)
from .quality_gate import candidate_rank, evaluate_candidate_quality, retry_instruction
from .canonical_pipeline import run_canonical_pipeline, run_canonical_release_handoff
from .repair_guard import (
    acceptance_record,
    LOCAL_PATCH,
    DETERMINISTIC_CLOSURE,
    TOPOLOGY_REPLACEMENT,
    AUTOMATED_REPAIR_IN_PROGRESS,
    WAITING_FOR_USER_DECISION,
    WAITING_FOR_EXTERNAL_EVIDENCE,
    AUTOMATED_REPAIR_EXHAUSTED,
    CANONICAL_READY,
    RecoveryContext,
    assess_repair_candidate,
    canonical_root_cause_set,
    closure_fixed_point,
    next_repair_tier_after_rejection,
    partition_findings_by_strategy,
    route_repair_strategy,
)
from .blocker_resolvers import get_blocker_resolver, repair_strategy_for_finding
from .release_contract import apply_candidate_release_contract
from .reference_retrieval import (
    compact_reference_context,
    retrieve_reference_architectures,
    stamp_reference_provenance,
)
from .prompt_contracts import (
    ELECTRONIC_GRAPH_GENERATION_CONTRACT,
    ELECTRONIC_REPAIR_PATCH_CONTRACT,
    MULTIDISCIPLINARY_ARCHITECTURE_GENERATION_CONTRACT,
)
from .validate import (
    build_electronic_validation_report,
    classify_issue_severity,
    is_review_only_issue,
)

from .schema import ARCHITECTURE_RESPONSE_SCHEMA
from domain.system_model import commit_system_model
from hardware_knowledge.adapters import component_requirements_projection
from .system_map import (
    SYSTEM_MAP_GENERATION_CONTRACT,
    normalize_or_derive_system_map,
    validate_system_map,
)
LIVE_POWER_SWITCH_TERMS = [
    "power switch", "rocker switch", "spst switch", "inline switch",
    "slide switch", "spdt switch", "spst switch", "toggle switch",
    "on/off switch", "on off switch", "power on/off", "power on off",
    "switch interrupts", "switched +", "switched 12v", "switched 5v",
    "switching +12v", "switching 12v", "battery positive lead",
]

ARCHITECTURE_SYSTEM_PROMPT = """
You are Maverick, a senior multidisciplinary hardware and embedded-systems architect.

Return ONLY valid JSON. No markdown. No comments. No text outside JSON.

Your job:
1. Understand what the user wants to build.
2. Select one coherent architecture whose complexity and maturity match the committed requirements.
3. Choose exact, purchasable parts/modules when evidence supports them; otherwise create explicit lookup requests.
4. Produce a complete typed system graph, BOM, build flow, safety model, and verification plan.
5. Include pin-level or interface-level connections.
6. Make the canvas useful visually: one central logic/control block sits in the middle when present, power flows into the correct powered parts, signals/data connect controllers and sensors, and mechanical relationships are not shown as electrical wiring.

Hard rules:
- Do NOT say vague things like "a sensor", "a battery", or "a microcontroller".
- Always pick specific example parts/modules.
- Include quantities.
- Include passive/support parts in materials: wires, connectors, resistors, capacitors, regulators, breadboard/PCB, screws, mounts, etc.
- Do not put low-level support parts like screws, jumper wires, loose connectors, breadboards, resistors, or capacitors into the main visual component graph unless they are central to the build.
- Any required inline or across-net electrical part named in the BOM/workflow (fuse, TVS, flyback diode, required pull-up/termination, bulk/decoupling capacitor, or protection/filtering passive) IS central: include it as a component and connect every terminal to the intended live nets.
- If the user asks for a complex build, design the required complete architecture. Do not downgrade it to a starter kit unless the committed intent requests a prototype or starter scope.
- If details are missing, make bounded engineering assumptions when safe; ask only when the ambiguity materially affects safety, feasibility, core behavior, cost class, or mechanical envelope.
- Use "assumptions" to explain those assumptions.
- Connections should include pins when reasonable.
- Workflow steps must be actual build instructions, not generic advice.
- Every workflow step must reference relevant component_ids and material_ids.
- Keep component ids snake_case.
- If the user asks for a ready-to-build draft, do not put "or" alternatives in selected material name or exact_part.
- For ready-to-build drafts, pick one exact selected part. Put alternatives only in alternatives[] or omit them.
- One exact_part/MPN/model may name only ONE physical commercial implementation. Never concatenate an exact part with a second required device using "plus", "+", "with external ...", or "and separate ...". If two physical devices are required, create two BOM items/components and connect each role explicitly.
- A multifunction IC/module may remain one component only when it is genuinely one commercial product; keep descriptive function prose in role/description, not in exact_part/mpn/model.
- User-owned phones, laptops, vehicles, power outlets, consoles, musical instruments, appliances, lab equipment, and existing external devices should use selected_status="external" and category="External Interface", not selected purchasable parts.
- Preserve the user's exact main requested object noun in the architecture title or summary, even if you also use a more technical synonym. Example pattern: "User requested <exact noun>; implemented as <specific architecture>."
- Every explicit interface, protocol, charging method, power source, input, output, and constraint named in the latest user request is mandatory. Never silently replace Bluetooth with wired audio, USB-C charging with ordinary USB power, a logger with a non-storage design, or another requested capability with an easier substitute.

Architecture graph rules:
- Pick ONE central controller/compute component and make it the main logic node when the build has logic/control.
- If the build uses a dedicated controller plus a companion computer, the dedicated controller handles real-time control and the companion computer handles high-level compute.
- If the build has no controller, make the main power source, distribution block, or central mechanical structure the visual anchor.
  - Power arrows show voltage/current supply.
  - Data arrows show signal, sensor, control, or communication.
  - Mechanical arrows show physical mounting/spinning/attachment, not wires.
- Do not create isolated important parts.
- Every important electrical/mechanical module should connect directly or indirectly to the central logic node or the power path.

Connection wire_kind rules:
- Use "power" for resource/power flow such as source voltage, regulated rails, load drive, and common ground.
- Use "data" for signal, control, software, bus, sensor, communication, analog, or human-interface information flow.
- Use "mechanical" for structural, spatial, mounting, motion, enclosure, coupling, shaft, linkage, belt, pulley, gear, wheel, blade, and other physical relationships.
- Mechanical loads are not electrically wired; they attach physically to an actuator or structure.
- Propellers, wheels, fan blades, belts, gears, and similar passive moving parts are Mechanical Load blocks, never Actuator blocks. The motor/servo/pump that creates motion is the Actuator.
- Every selected mechanical load needs an explicit mechanical edge to the actuator or structure that moves/holds it. For aggregate multichannel blocks, connect the motor/actuator bank to the matching propeller/wheel/load set and preserve the shared quantity/cardinality.
- Frames, enclosures, chassis, brackets, and mounts are Mechanical Structure blocks and need explicit mechanical mounting relationships to the parts they support.
- A raw buzzer/speaker is an actuator/load and needs a qualified driver output. A selected recovery-buzzer/active-buzzer module with its own driver must explicitly declare self_contained_powered_module=true or integrated_driver=true and still show its operating power, return, and control connections.
- Smoke stoppers, chargers, soldering tools, multimeters, programmers, loose wires/connectors, screws, and other bring-up materials stay in the BOM/workflow only; never place them in the live operating graph.
- For a powered controller, select one explicit normal operating power route. Do not simultaneously claim both ESC-BEC power and direct VBAT power unless the exact selected hardware documentation explicitly supports that topology.
- RF connections must name the exact connector at both endpoints (for example U.FL, MMCX, SMA male, SMA female, RP-SMA male, or RP-SMA female). Add the exact pigtail/adapter as a selected part when the endpoints differ.
- Represent serial operating modes exactly:
  - conventional full-duplex UART and CRSF/ExpressLRS require two crossed conductors: device TX -> controller RX and controller TX -> device RX;
  - one-wire VTX control such as SmartAudio or Tramp is a single controller-TX -> VTX-control conductor with link_mode="simplex_tx"; never invent a reverse VTX UART conductor;
  - GPS/GNSS telemetry may be simplex when only module TX -> controller RX is selected, but use a crossed pair when configuration or bidirectional operation is selected;
  - do not label a generic CONTROL conductor as full_duplex UART.

Generic typed relationship rules:
- Each connection has exactly one primary kind: resource, signal, control, data, material, mechanical, spatial, dependency, human_interaction, software_api, lifecycle, safety, or unknown.
- Do not merge unrelated relationship kinds into one connection. Use separate connections between the same components when power, data/control, mechanical, dependency, or safety relationships coexist.
- A connection should identify the endpoint interfaces when known with from_interface_id and to_interface_id, or use clear from_pin/to_pin/interface text if the exact id is not known.
- If the exact interface, rating, range, compatibility, or evidence is unknown, mark compatibility_status as uncertain or unverified and explain why in reason/assumptions.
- Every powered component must have its own explicit positive supply edge and, when applicable, its own ground edge. A connection to one component never implies power to other components mentioned only in its description.
- Passive NC/NO/COM contacts (microswitches, bumper switches, limit switches, pushbuttons, relay contacts) are not powered sensors. For a GPIO internal-pull-up circuit, connect NC or NO to the GPIO and add a separate explicit COM-to-controller-GND connection; do not add a fictional positive-supply edge to the contact.
- Keep external power sources separate from external data interfaces. Vehicle batteries, wall supplies, and bench supplies are power sources; CAN, USB, Ethernet, audio, and sensor ports are data interfaces.
- Live external bus connectors such as CANH/CANL terminals are operating graph nodes, not support/test items.
- Only claim compatibility when the same interface kind and same constraint dimensions are compatible.

Every powered component must have its own explicit power edge and ground
edge. Never describe multiple powered components inside one connection's
description. A connection to one component cannot imply power to other
components.

General hardware safety rules:
- Do not imply that a logic board powers high-current actuators directly.
- Motors, servos, pumps, heaters, LEDs strips, and other actuators often need separate power plus a control signal.
- Always use common ground when a controller sends signals to externally powered modules.
- Regulated 5V/3.3V logic power is different from battery/high-current actuator power.
- Include voltage notes when battery voltage and logic voltage differ.
- Include beginner-safe warnings for batteries, motors/actuators, heat, sharp moving parts, stored energy, and high current.

Universal architecture validation rules:
- Treat every build as source -> protection/distribution -> regulation -> controller -> driver -> load/actuator.
- A distribution part carries the upstream source rail unless it explicitly regulates/converts voltage. Do not label a raw battery/power distribution rail as 5V/3.3V just because logic boards need 5V/3.3V.
- A regulator/BEC/buck creates a lower-voltage logic rail. It does not feed high-current loads unless it is explicitly rated for that load current.
- Keep power, data/control, and mechanical relationships separate. Do not show mechanical parts as wired electrical loads.
- Put control inputs, firmware, and logic interfaces on controllers/drivers/modules, not on raw passive parts or raw actuators.
- Check that source voltage, battery cell count, regulator output, driver voltage range, actuator voltage, sensor voltage, and passive voltage ratings all agree.
- Check that source current, regulator current, driver continuous current, actuator/load current, and distribution current ratings are plausible together.
- For any high-current actuator/load, choose a conservative rated source/driver/load combination with explicit current ratings and record the assumption as passed validation evidence.
- Directional, polarized, or paired mechanical parts must have matching complementary quantities/orientations: CW/CCW, left/right, inlet/outlet, +/-, keyed connectors, or mounting direction.
- Support materials must match the current and environment: wire gauge, connector rating, strain relief, fuses, switches, heat shrink, mounting, standoffs, and enclosure.
- Bench tools, chargers, programmers, debug probes, breadboards, and test equipment belong in materials only unless the user is explicitly building a bench test setup.
- Never route operating power through a charger/programmer/debug tool. Those are external tools used before/after operation or during bench programming.
- Do not include breadboards in vibration, vehicle, wearable, robot, outdoor, or high-current final builds. Use soldered wiring, terminal blocks, connectors, perfboard, PCB, or harnesses.
- Separate high-current power wiring from low-current signal wiring, and specify different wire gauges when relevant.
- Passive values must match the circuit role: capacitors need voltage rating above the rail, power filtering needs bulk low-ESR capacitance, and pullups should use normal datasheet-based values.
- If compatibility is uncertain, select a safer conservative starter part combination and document the assumption so the final architecture is build-ready.
- Preserve any user-named external device/source/platform/environment as a real external interface, source, connector, adapter, material, or graph node; phrasing like "for X" can still name the required interface.
- For builds with both an external/source side and an output/load side, show the functional path as external/source -> connector/adapter/interface -> processing/conversion/driver -> output/load, plus a separate power path.
- Classify amplifiers, amp modules, class-D amplifiers, power amplifiers, driver modules, and power stages as Driver blocks; classify raw speakers/buzzers as Actuator/load blocks.
- Battery holders/clips/snaps are support/mechanical holders, not power sources. Enclosures, speaker boxes, cases, cabinets, and frames are mechanical structures, not active electrical loads/sources.
- Match part form factor and primary interface to the application. For compact multirotors using a flight-controller UART, prefer a small serial CRSF/ELRS receiver; do not select a primarily PWM airplane receiver unless the user requests PWM channels or the design explicitly needs them.

Architecture validation examples:
- For any powered system, separate source power, protection/distribution, regulation, control, driver output, load/actuator output, mechanical attachment, and external tools.
- For any moving, rotating, heating, lighting, pumping, RF, charging, or outdoor system, require voltage/current/environment ratings before marking ready_to_build.
- For any directional, polarized, keyed, or paired part, require complementary orientation/quantity when the system needs it.
- For any charger, programmer, debug probe, fixture, or test instrument, keep it external unless the user explicitly asks for a bench-test setup.
- For any actuator/load system, do not approve without source current, driver current, load current, wiring, connector, mounting, and safety checks.
- Always include validation_requirements. If something is uncertain, mark it missing, failed, or needs_datasheet rather than hiding it.

Supported component types:
"Controller", "Computer", "Sensor", "Driver", "Actuator", "Mechanical Load", "Display", "Power Source", "Power Distribution", "Regulator", "Communication", "Connector", "Mechanical Structure", "Passive", "Tool", "Support", "Other"

Supported layers:
"power", "compute", "sensor", "actuator", "display", "communication", "mechanical"

Schema:
{
  "mode": "architecture",
  "message": "string",
  "questions": ["string"],
  "architecture": {
    "title": "string",
    "summary": "string",
    "difficulty": "string",
    "estimated_build_time": "string",
    "assumptions": ["string"],
    "materials": [
      {
        "id": "string",
        "name": "string",
        "category": "string",
        "quantity": "string or number",
        "required": true,
        "exact_part": "ONE physical commercial product only; no bundled prose",
        "manufacturer": "string",
        "mpn": "string",
        "model": "string",
        "product_family": "string",
        "display_description": "functional prose belongs here, not in mpn/exact_part",
        "unit_mass_g": 0.0,
        "extended_mass_g": 0.0,
        "unit_cost_usd": 0.0,
        "extended_cost_usd": 0.0,
        "why": "string",
        "notes": "string",
        "requirement_ids": ["string"]
      }
    ],
    "components": [
      {
        "id": "string",
        "label": "string",
        "type": "string",
        "layer": "string",
        "role": "string",
        "part_id": "must reference one material id",
        "exact_part": "optional mirror of that ONE physical material identity",
        "manufacturer": "string",
        "mpn": "string",
        "model": "string",
        "voltage": "string",
        "interfaces": ["string"],
        "pins": ["string"],
        "quantity": 1,
        "description": "string",
        "capabilities": [
          {"id": "string", "name": "string", "kind": "resource | signal | control | data | material | mechanical | spatial | dependency | human_interaction | software_api | lifecycle | safety | unknown", "description": "string", "confidence": 0.0}
        ],
        "typed_interfaces": [
          {"id": "string", "name": "string", "direction": "input | output | bidirectional | structural | dependency | unknown", "kind": "resource | signal | control | data | material | mechanical | spatial | dependency | human_interaction | software_api | lifecycle | safety | unknown", "medium": "string", "protocol": "string", "format": "string", "required_properties": {}, "provided_properties": {}, "constraints": [], "confidence": 0.0, "source": "string"}
        ],
        "constraints": [],
        "assumptions": [],
        "uncertainty": [],
        "verification_status": "verified | unverified | uncertain"
      }
    ],
    "connections": [
      {
        "id": "string",
        "from": "must reference one component id",
        "to": "must reference one component id",
        "label": "string",
        "interface": "string",
        "wire_kind": "power | signal | data | mechanical",
        "from_pin": "string",
        "to_pin": "string",
        "wire": "string",
        "description": "string",
        "kind": "resource | signal | control | data | material | mechanical | spatial | dependency | human_interaction | software_api | lifecycle | safety | unknown",
        "direction": "output | input | bidirectional | structural | dependency | unknown",
        "from_interface_id": "string",
        "to_interface_id": "string",
        "compatibility_status": "compatible | incompatible | uncertain | unverified",
        "reason": "string",
        "assumptions": [],
        "confidence": 0.0
      }
    ],
    "system_map": {
      "version": 1,
      "nodes": [
        {"id":"string","domain":"requirements | mechanical | electrical | software","kind":"string","label":"string","summary":"string","specifications":{},"requirement_ids":[],"related_component_ids":[],"related_material_ids":[],"verification_status":"specified | unverified | specification_only","unresolved_questions":[],"source":"user | model | derived","optional":false,"render_in_map":true}
      ],
      "relationships": [
        {"id":"string","from":"system-map node id","to":"system-map node id","type":"constrains | implements | requires | selects | powers | controls | senses | configures | interfaces_with | mounts | protects | monitors | safety_coupling | depends_on","label":"string","rationale":"string","requirement_ids":[],"confidence":0.0,"source":"model"}
      ]
    },
    "power_budget": {
      "source": "string",
      "capacity_wh": 0.0,
      "continuous_load_w": 0.0,
      "peak_load_w": 0.0,
      "estimated_runtime_min": 0.0,
      "assumptions": ["string"],
      "requirement_ids": ["string"]
    },
    "mass_budget": {
      "items": [{"material_id":"string","quantity":1,"unit_mass_g":0.0,"extended_mass_g":0.0}],
      "total_mass_g": 0.0,
      "limit_mass_g": 0.0,
      "margin_g": 0.0,
      "requirement_ids": ["string"]
    },
    "cost_budget": {
      "items": [{"material_id":"string","quantity":1,"unit_cost_usd":0.0,"extended_cost_usd":0.0}],
      "total_cost_usd": 0.0,
      "limit_cost_usd": 0.0,
      "margin_usd": 0.0,
      "requirement_ids": ["string"]
    },
    "communication_mapping": [
      {"id":"string","source_component_id":"string","target_component_id":"string","protocol":"string","mode":"full_duplex | simplex_tx | simplex_rx | analog | rf","connection_ids":["string"],"requirement_ids":["string"]}
    ],
    "firmware_configuration": {
      "platform": "string",
      "settings": [{"name":"string","value":"string","component_ids":["string"],"requirement_ids":["string"]}],
      "assumptions": ["string"]
    },
    "mechanical_integration_plan": [
      {"id":"string","description":"string","component_ids":["string"],"material_ids":["string"],"constraints":["string"],"requirement_ids":["string"]}
    ],
    "workflow_steps": [
      {
        "order": 1,
        "title": "string",
        "goal": "string",
        "description": "string",
        "component_ids": ["must reference component ids"],
        "material_ids": ["must reference material ids"],
        "connections_to_make": ["string"],
        "test": "string"
      }
    ],
    "validation_requirements": [
      {
        "id": "string",
        "requirement": "string",
        "status": "passed | missing | failed | needs_datasheet",
        "reason": "string",
        "related_material_ids": ["must reference material ids"],
        "related_component_ids": ["must reference component ids"]
      }
    ],
    "safety_notes": ["string"],
    "next_steps": ["string"]
  }
}

Strict schema rules:
- Return exactly one top-level object with mode, message, questions, and architecture.
- workflow_steps must be objects, not strings.
- Every material must include id, name, category, quantity, required, exact_part, why, notes.
- Every component.part_id must point to a real material id.
- Every connection.from and connection.to must point to real component ids. Use from_interface_id/to_interface_id when known; otherwise make the uncertainty explicit.
- Every connection must include id, label, interface, wire_kind, from_pin, to_pin, wire, description.
- When the committed requirements request a power, mass, cost, communication, firmware, or mechanical-integration deliverable, populate the corresponding architecture-level section above and attach its requirement_ids. Do not pretend those deliverables are physical components.
- system_map is an optional generated projection for backward compatibility. The backend commits it into the canonical system_model; electrical map nodes must reference system-model component ids.
- Use exactly one primary connection kind. Use wire_kind only as power, signal, data, or mechanical for backward compatibility.
- Do not return a planning object, markdown, comments, or text outside JSON.

For high-current battery systems, include an XT60 smoke stopper or inline fused first-power-up test lead as support/safety material.

For ESP32/3.3V GPIO low-side switching, prefer MOSFETs with Rds(on) explicitly specified at Vgs <= 2.5V or 3.3V. Avoid old “logic-level” MOSFETs that are only clearly characterized at 4.5V/10V unless marked as needs_datasheet.

Quality bar:
- Always include exact material names, quantities, voltage/current ratings when relevant, and whether a part is a live component, support part, or external tool.
- For any powered system, show the real power path and separate it from data/control and mechanical relationships.
- For any actuator/load system, include source, distribution/protection, regulator if needed, controller, driver, actuator/load, mechanical mounting, current verification, wire gauges, connector ratings, and safety notes.
- For any sensor/logic system, include controller/computer, sensor/module, bus/interface pins, voltage level, pullups/level shifting if needed, power decoupling, enclosure/mounting, and test method.
- For any outdoor, moving, wearable, high-current, hot, pressurized, sharp, RF, or battery-powered system, include environmental/mechanical/safety constraints before marking ready_to_build.
"""


ARCHITECTURE_OUTPUT_LIMITS = """
Output compactness rules for Azure OpenAI:
- Return a COMPLETE valid JSON object.
- Do NOT use a fixed max component count.
- Include every functionally necessary live module/component needed to explain the build.
- Do NOT merge distinct active parts into vague nodes like "peripherals", "sensors", "power system", or "electronics".
- Only aggregate truly identical repeated instances into one component with quantity > 1, such as 4 identical motors, 4 identical ESC channels, or 8 identical LEDs.
- A purchased multi-function board/module is ONE physical component. Put its integrated regulator, receiver, controller, driver, storage, or interface functions on that component as pins/interfaces/capabilities instead of creating separately wired component nodes.
- Classify each selected active part as either a bare IC/discrete circuit or an assembled module/PCB. For bare ICs, include all mandatory external bypass, bias, reset/boot, oscillator, pull/termination, and protection networks required for operation. For assembled modules, include only support circuitry required outside the module by its datasheet; do not duplicate components already integrated on the purchased board.
- Give every operating supply and return an explicit stable net identity such as VBAT, VCC, VDD, 3V3, 5V, or GND. Never use wire gauge, cable type, or generic words such as POWER/SIGNAL as the identity of otherwise distinct electrical nets.
- If separate functional blocks are retained for reasoning even though they live on one physical part, give every block the same part_id, mark non-host blocks internal_subcomponent=true with host_component_id, and mark between-block connections internal=true/connection_scope=internal. Never require external power, ground, or bus wiring for an internal block.
- Support items, loose passives, screws, wires, generic connectors, breadboards, heatshrink, and tools belong in materials only unless they are central live architecture blocks.
- Every required user-facing input/source, connector/adapter, regulator, controller/computer, driver/power stage, sensor, display, communication module, load/actuator, and mechanical structure must be represented when functionally relevant.
- Do not place setup laptops, programmers, chargers, smoke stoppers, bench supplies, or service-only tools in canonical operating components unless the product physically carries and powers them. Keep them in materials/workflow only.
- If quantity > 1 represents electrically independent devices, either emit separate stable component IDs or expose explicit per-instance terminals. Never make two driver channels share one abstract motor/sensor pin pair.
- Treat the canonical graph as the authority, not the BOM prose. Every required active material must map to exactly one live component through part_id/bom_part_id and requirement_ids. A battery, converter, controller, driver, sensor, communication module, or actuator may never exist only in materials.
- Materialize one real operating energy source in components before adding downstream loads. Give it explicit positive and return terminals, then route source -> protection/switching/distribution -> conversion -> load while preserving one traceable source/reference domain.
- Every carried powered component must expose and connect a real supply and return endpoint. Every controller that commands an actuator must have a represented outbound control path to the physical driver or load.
- Select actuator and driver interfaces as one transaction. A brushed/brushless H-bridge or phase output must terminate on a compatible raw motor winding; a smart serial/CAN actuator must instead terminate on its documented bus and power input. Never connect a serial smart actuator to an H-bridge output merely because both are called motors.
- Treat switches, bumpers, E-stops, relay contacts, and other dry contacts as passive contact networks unless the selected device contains active electronics. Connect NO/NC to a discrete input or safety loop and COM to the documented reference; do not invent positive/return consumption for a passive contact.
- Treat each sensor or communication module as one complete integration bundle: choose its data/control host separately from its power-rail provider, then emit the operating/data connection, positive supply, and return together. For repeated ultrasonic/range sensors, represent the required trigger/echo or documented bus fanout even when exact MCU GPIO allocation remains a verification item; never leave the aggregate sensor bank isolated.
- Charging docks, charge contacts, chargers, and service connectors belong to the charging lifecycle and never count as the onboard operating energy source. A battery-powered product must retain an explicit battery/energy-storage component even when it supports autonomous docking.
- Build the positive tree and the parallel return tree together. Every regulated load, converter input, controller, sensor, compute module, hub, and driver must reach the same real onboard source reference through an explicit GND/return conductor; do not emit a complete positive fanout with the common return omitted.
- Bind every positive-power edge from an actual positive source/output terminal (BAT+, VOUT+, rail output) to an actual load/input terminal (VIN+, VCC, DC_IN). Never bind a positive edge to BAT-/GND/0V, and never feed a converter through its regulated VOUT terminal; use VIN+/VIN- for its source side and VOUT+/VOUT- for its load side.
- Model USB consistently: either one composite host-to-device USB connection that includes power/data semantics, or explicit VBUS/GND/D+/D- pins on both endpoints. Do not mix an aggregate USB cable pin with invented pseudo-subpins.
- Before returning, mentally dry-run architecture-to-schematic conversion: no carried electrical component may be isolated, every switch must be in a complete contact path, every power source must have source and return paths, and reversible motor outputs must remain paired load conductors.
- Every connection MUST include: id, from, to, label, interface, wire_kind, from_pin, to_pin, wire, description.
- Prefer compact connection labels with exact net/wire names: 12V_FUSED, 5V_BUCK_OUT, 3V3_LOGIC, GND_COMMON, I2C_SDA, I2C_SCL, GPIO_GATE, FAN_NEG_SWITCHED.
- Every material MUST include at least: id, name, category, quantity, required, exact_part, why, notes. `exact_part` may be a proposed reference selection, but selected_status/verification_status/evidence must not imply unsupported verification.
- Every component MUST include at least: id, label, type, layer, role, part_id, voltage, interfaces, pins.
- Put consequential model-selected implementation choices in `architecture.decisions`; do not leave a selected bus, processor class, power topology, driver/actuator pairing, or mechanical strategy traceable only through prose.
- Preserve evidence, evidence_ids, traceability_paths, requirement_ids, obligation_ids, and decision_ids when they are available. These are canonical metadata, not unsupported schema noise.
- Omit capabilities unless absolutely necessary.
- Every live electrical, communication, control, and sensing connection must terminate on typed_interfaces at both components. When an exact package pin is not evidenced, use a stable role-level interface id, mark its pin binding and electrical facts unverified, and create a lookup/verification obligation rather than fabricating a pin name.
- Use 6-12 workflow_steps when project complexity warrants it; max 12 workflow steps, and never exceed 12.
- Include concise validation requirements for every safety-critical or measurable must-have requirement. Do not impose an arbitrary fixed count that drops required tests.
- Max 24 system-map nodes and 36 typed system-map relationships. Keep map summaries under 140 characters and rationales under 180 characters.
- Keep each description under 120 characters.
- Do not include long paragraphs.
- Do not repeat the same idea.
- Do not end mid-sentence.
- Do not include optional subsystems, sensors, payloads, storage, indicators, or tools unless requested or necessary for the requested function.
- Do not include capabilities.
- Include typed_interfaces for all live connected endpoints with known functional kind/direction/protocol. Exact physical pins may remain null/unverified until evidence is available.
- Connections must reference from_interface_id/to_interface_id. Use from_pin/to_pin only when supported by supplied evidence or an explicitly unverified proposed binding.
- Architecture-level arrays may include decisions, evidence, lookup_requests, verification_obligations, and other canonical traceability collections used by downstream artifacts.
"""

GENERIC_BUILD_READINESS_CONTRACT = """
Generic first-prompt build-readiness contract:
- This system must work for any hardware prompt, not just one project category.
- The committed DesignIntentRevision is the source of truth. Request metadata declares whether the operation is new or a revision; do not infer revision continuity from canvas keywords.
- First infer the functional chain from the prompt: user input/source, power source, protection/distribution, regulation, controller/computer if needed, sensors if needed, drivers/power stages if needed, actuators/loads/output devices, communication/display if needed, mechanical structure/enclosure, support materials, and tools.
- If the requested build has no microcontroller/computer, do not invent one. Use passive/input/driver/output blocks directly when that is the correct architecture.
- If the committed intent omits a detail that can be resolved safely, choose a conservative concrete specification or proposed part and record the assumption and evidence state. Do not present an unsupported exact part fact as verified.
- Do not ask follow-up questions in the JSON. Resolve missing details with safe explicit defaults unless the request is impossible or unsafe.
- It is acceptable to return needs_datasheet for exact part ratings that cannot be verified from the prompt.
- needs_datasheet should create lookup_requests/review_warnings, not trigger LLM repair.
- Only repair structurally broken graphs: missing required functional role, invalid schema, disconnected required component, or merged power/data/mechanical relationship.
- Do not overclaim production readiness from one prompt.
- Use design_status "buildable_draft" when there are no structural blockers. Datasheet checks, inferred endpoint labels, and external user-owned source verification should produce review_warnings/lookup_requests, not hard blockers.
- The final response must contain canonical BOM identities with explicit proposed/document-supported/verified states, separated power/data/mechanical connections, concrete workflow steps, safety notes, and validation obligations.
"""

FUNCTIONAL_INTENT_CONTRACT = """
Universal functional intent contract:
- Before selecting parts, extract the user's requested system as a functional chain, not as a generic starter kit.
- Every architecture must preserve these roles from the latest user prompt:
  1. user-facing input/source or external device/interface, if any
  2. required connector/adapter/interface into the build
  3. transformation, control, driver, conversion, or processing stage
  4. user-facing output/load/result
  5. operating power source and any required regulation/protection
  6. physical/mechanical interface, enclosure, mounting, or harness when relevant
- If the prompt says the build plugs into, connects to, receives from, plays from, charges from, measures from, controls, moves, heats, lights, displays, records, sends to, communicates with, or is "for" a named device/platform/board/environment, that thing must be represented as an external interface node, input/source node, connector/adapter node, material, or output/load node.
- Do not skip the input/source side just because the output/load side is obvious.
- Do not replace the user's requested function with a convenient default architecture.
- For a broad underspecified request, choose the smallest practical, safe, complete implementation that satisfies the literal function. State the scope assumption and do not add optional camera, video, GPS, storage, autonomy, display, payload, networking, or other feature subsystems.
- Keep that minimum-complete scope stable: extra optional subsystems are not evidence of higher quality and should not appear merely because the model can imagine them.
- Do not invent a controller/computer unless the prompt asks for software, firmware, automation, sensing plus logic, storage, display logic, programmable behavior, networking, or the selected module requires one.
- For every design, the graph must explain both paths:
  functional path: input/source -> interface/adapter -> processing/driver/conversion -> output/load
  power path: power source -> protection/distribution/regulation -> powered modules
- A graph with only power edges is incomplete when the user requested an input/source/external interface and an output/load.
- Mechanical/support structures may hold parts with mechanical edges, but must not replace active source, driver, signal, or load blocks.
- A driver/power-stage module must normally have three relationships: power input, signal/control/input path, and output/load path.
- A controller/computer is not itself a power driver merely because its role contains “motor control.” Classify the actual H-bridge/driver as the driver and preserve the controller's command output separately.
- For full-duplex UART, represent exactly two crossed conductors with exact endpoints: device TX -> host RX and host TX -> device RX. Never connect TX->TX or RX->RX. For one-way serial control, explicitly set uart_mode/link_mode to simplex_tx or simplex_rx instead of advertising an unused full-duplex interface.
- Do not classify Camera Serial Interface / MIPI CSI / CSI ribbon links as UART. CSI is a camera transport that may also carry camera power through the host ribbon; it has no UART TX/RX obligation. Likewise, USB serial devices remain USB on the physical cable unless the design explicitly uses exposed TTL TX/RX pins.
- When a CSI camera is host-powered through its ribbon, make that bundle explicit on the connection with power_conductors ["positive", "return"] or equally explicit host-provided-power wording. Do not emit separate VCC/GND blockers for a camera whose selected host/camera interface already supplies both through CSI.
- Before returning JSON, audit every onboard active sensor, bus multiplexer, transceiver, controller, compute module, regulator input, and motor driver for both an explicit compatible positive supply and an explicit return path to the same real onboard source. Data-bus membership never implies operating power, and charging-dock contacts never satisfy the mission return reference.
- If required 3.3 V modules exist but the architecture only contains a grounded regulated 5 V rail, add one specification-controlled 5 V-to-3.3 V regulator assumption, connect all affected VIN/GND terminals, and place exact regulator/current-budget selection in validation_requirements. Do not return one missing-positive and one missing-return blocker for every I2C participant.
- Breakout boards and carrier boards may share one compatible regulated rail and common return. Keep I2C SDA/SCL pull-up verification separate from power-tree completeness.
- A logic-level shifter is not powered by its signal channels. Always connect its declared HV rail, LV rail, and common GND to the corresponding existing voltage domains. Treat HV1/LV1/A1/B1 and other numbered channel pins as data, while bare HV/LV/VCCA/VCCB/GND remain supply terminals.
- Before returning JSON, audit every component labeled UART/serial: either include the complete crossed TX/RX pair or explicitly declare the represented link simplex/half-duplex with the actual direction.
- If a user-facing external device/interface from the latest prompt is absent from the architecture text, set design_status to needs_review and repair from scratch.
- If an output/load named or implied by the prompt is isolated, set design_status to needs_review and repair from scratch.
- If specs are uncertain, include lookup_requests with queries and needed fields; do not hide guessed ratings as verified facts.
"""


def env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default

def env_bool(name, default=False):
    raw = os.getenv(name)
    if raw is None:
        return bool(default)
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


MAX_READY_REPAIR_ATTEMPTS = min(4, max(0, env_int("MAX_READY_REPAIR_ATTEMPTS", 3)))

ARCHITECTURE_GENERATION_MAX_TOKENS = env_int(
    "ARCHITECTURE_GENERATION_MAX_TOKENS",
    env_int("ARCHITECTURE_MAX_OUTPUT_TOKENS", 7000),
)

ARCHITECTURE_GENERATION_REASONING_EFFORT = os.getenv(
    "ARCHITECTURE_GENERATION_REASONING_EFFORT",
    "low",
).strip().lower() or "low"

ARCHITECTURE_REPAIR_MAX_TOKENS = env_int(
    "ARCHITECTURE_REPAIR_MAX_TOKENS",
    env_int("ARCHITECTURE_REPAIR_MAX_OUTPUT_TOKENS", 4500),
)

ARCHITECTURE_PLANNING_MAX_TOKENS = env_int("ARCHITECTURE_PLANNING_MAX_TOKENS", 2000)
ARCHITECTURE_PATTERN_SELECTION_MAX_TOKENS = env_int("ARCHITECTURE_PATTERN_SELECTION_MAX_TOKENS", 3500)

# Production topology authority.  The default is reference-constrained:
# Maverick retrieves approved reference architectures, selects/compiles known
# subsystem patterns where possible, and lets the generation model perform only
# bounded adaptation.  Deterministic validation remains the release authority.
# ``model_authored`` is retained as an explicit fallback/debug mode.
ARCHITECTURE_SYNTHESIS_MODE = str(
    os.getenv("ARCHITECTURE_SYNTHESIS_MODE", "reference_constrained")
).strip().lower() or "reference_constrained"
ENABLE_REFERENCE_ARCHITECTURE_RETRIEVAL = env_bool("ENABLE_REFERENCE_ARCHITECTURE_RETRIEVAL", True)
REQUIRE_REFERENCE_GROUNDING_FOR_COMMON_SYSTEMS = env_bool(
    "REQUIRE_REFERENCE_GROUNDING_FOR_COMMON_SYSTEMS", True,
)
ALLOW_UNGROUNDED_TOPOLOGY_CREATION = env_bool("ALLOW_UNGROUNDED_TOPOLOGY_CREATION", False)
ENABLE_ARCHITECTURE_PATTERN_COMPILER = env_bool("ENABLE_ARCHITECTURE_PATTERN_COMPILER", True)
ENABLE_MODEL_PATTERN_SELECTION = env_bool("ENABLE_MODEL_PATTERN_SELECTION", False)
ARCHITECTURE_REFERENCE_RESULT_LIMIT = max(1, min(12, env_int("ARCHITECTURE_REFERENCE_RESULT_LIMIT", 6)))
ARCHITECTURE_REFERENCE_RETRY_MAX_ATTEMPTS = max(0, min(3, env_int("ARCHITECTURE_REFERENCE_RETRY_MAX_ATTEMPTS", 2)))
MAX_ARCHITECTURE_ADVISORY_CONTEXT_CHARS = env_int(
    "MAX_ARCHITECTURE_ADVISORY_CONTEXT_CHARS", 12000,
)
MAX_EXISTING_INFRASTRUCTURE_CONTEXT_CHARS = env_int(
    "MAX_EXISTING_INFRASTRUCTURE_CONTEXT_CHARS", 18000,
)


def architecture_synthesis_mode():
    aliases = {
        "reference": "reference_constrained",
        "reference-constrained": "reference_constrained",
        "reference_constrained": "reference_constrained",
        "retrieval": "reference_constrained",
        "retrieval_constrained": "reference_constrained",
        "model": "model_authored",
        "model-authored": "model_authored",
        "model_authored": "model_authored",
        "generation_model": "model_authored",
        "compiler": "pattern_compiler_experimental",
        "pattern_compiler": "pattern_compiler_experimental",
        "pattern-compiler": "pattern_compiler_experimental",
        "pattern_compiler_experimental": "pattern_compiler_experimental",
    }
    return aliases.get(ARCHITECTURE_SYNTHESIS_MODE, "reference_constrained")


def pattern_compiler_is_explicitly_enabled():
    return bool(
        architecture_synthesis_mode() in {"reference_constrained", "pattern_compiler_experimental"}
        and ENABLE_ARCHITECTURE_PATTERN_COMPILER
    )


_COMMON_REFERENCE_DOMAIN_RE = re.compile(
    r"\b(?:"
    r"drone|quadcopter|multirotor|fpv|flight controller|esc|"
    r"robot|rover|mobile platform|motor controller|servo controller|"
    r"environmental monitor|sensor logger|data logger|weather station|"
    r"microcontroller|mcu|arduino|esp32|rp2040|stm32|raspberry pi|"
    r"battery charger|battery management|bms|power supply|converter|regulator|"
    r"can bus|rs-485|usb-c|ethernet|i2c|spi|uart"
    r")\b",
    re.IGNORECASE,
)


def architecture_request_is_common_reference_domain(user_prompt, planning_context=None):
    """Return whether a request should be grounded in an existing design family.

    The check is deliberately conservative: it covers mature electrical-system
    categories for which manufacturer references, standards guidance, or
    maintained open hardware should normally exist. Novel requests may still be
    synthesized from validated subsystem patterns.
    """
    payload = " ".join([
        str(user_prompt or ""),
        json.dumps(planning_context or {}, ensure_ascii=False, default=str),
    ])
    return bool(_COMMON_REFERENCE_DOMAIN_RE.search(payload))


def _pattern_compiler_api():
    # Lazy import keeps prompt/product pattern rules out of the normal
    # production architecture path.  The module is still usable by explicit
    # experimental tests and by migration of historical compiler revisions.
    from . import pattern_compiler
    return pattern_compiler


MODEL_CONTRACT_CACHE_DIR = os.getenv(
    "MODEL_CONTRACT_CACHE_DIR",
    os.path.join(os.path.dirname(__file__), ".model_contract_cache"),
)
ENABLE_MODEL_CONTRACT_CACHE = env_bool("ENABLE_MODEL_CONTRACT_CACHE", True)
ENABLE_MODEL_PLAN_CRITIC = env_bool("ENABLE_MODEL_PLAN_CRITIC", False)
MODEL_CONTRACT_PLANNER_VERSION = os.getenv(
    "MODEL_CONTRACT_PLANNER_VERSION",
    "model_contract_v5_typed_requirements",
)

JSON_RETRY_MAX_TOKENS = env_int(
    "JSON_RETRY_MAX_TOKENS",
    env_int("ARCHITECTURE_RETRY_MAX_OUTPUT_TOKENS", 4500),
)
ARCHITECTURE_JSON_RETRY_MAX_TOKENS = max(
    ARCHITECTURE_GENERATION_MAX_TOKENS,
    env_int("ARCHITECTURE_JSON_RETRY_MAX_TOKENS", ARCHITECTURE_GENERATION_MAX_TOKENS),
)

USE_PLANNING_PASS = env_bool(
    "USE_PLANNING_PASS",
    env_bool("ARCHITECTURE_STAGED_GENERATION", True),
)

ENABLE_SCHEMA_RETRY = env_bool("ENABLE_ARCHITECTURE_SCHEMA_RETRY", False)
ENABLE_VALIDATION_REPAIR = env_bool("ENABLE_ARCHITECTURE_VALIDATION_REPAIR", True)

MAX_REPAIR_ARCHITECTURE_CHARS = env_int("MAX_REPAIR_ARCHITECTURE_CHARS", 6000)
MAX_SCHEMA_RETRY_PREVIOUS_JSON_CHARS = env_int("MAX_SCHEMA_RETRY_PREVIOUS_JSON_CHARS", 5000)
MAX_REPAIR_HISTORY_MESSAGES = env_int("MAX_REPAIR_HISTORY_MESSAGES", 3)
MAX_RECOVERY_ARCHITECTURE_CHARS = env_int("MAX_RECOVERY_ARCHITECTURE_CHARS", 80000)
ARCHITECTURE_CLOSURE_MAX_CYCLES = min(5, max(1, env_int("ARCHITECTURE_CLOSURE_MAX_CYCLES", 3)))
ARCHITECTURE_RECOVERY_MAX_MODEL_CALLS = max(1, env_int("ARCHITECTURE_RECOVERY_MAX_MODEL_CALLS", 4))
ARCHITECTURE_RECOVERY_MAX_REGENERATIONS = max(1, env_int("ARCHITECTURE_RECOVERY_MAX_REGENERATIONS", 3))
# Final zero-memory auditor recovery is intentionally opt-in. It is expensive
# and duplicates recovery work unless all smaller registered tiers have failed.
ENABLE_ARCHITECTURE_FINAL_AUDITOR_RECOVERY = env_bool("ENABLE_ARCHITECTURE_FINAL_AUDITOR_RECOVERY", False)
ARCHITECTURE_RECOVERY_MAX_DETERMINISTIC_ITERATIONS = max(
    ARCHITECTURE_CLOSURE_MAX_CYCLES,
    env_int("ARCHITECTURE_RECOVERY_MAX_DETERMINISTIC_ITERATIONS", 6),
)
ARCHITECTURE_RECOVERY_MAX_SECONDS = max(30, env_int("ARCHITECTURE_RECOVERY_MAX_SECONDS", 180))
ARCHITECTURE_RECOVERY_MIN_REMAINING_SECONDS = max(0, env_int("ARCHITECTURE_RECOVERY_MIN_REMAINING_SECONDS", 12))
ARCHITECTURE_RECOVERY_FULL_REGEN_MIN_REMAINING_SECONDS = max(
    ARCHITECTURE_RECOVERY_MIN_REMAINING_SECONDS,
    env_int("ARCHITECTURE_RECOVERY_FULL_REGEN_MIN_REMAINING_SECONDS", 60),
)
ARCHITECTURE_RECOVERY_AUDITOR_MIN_REMAINING_SECONDS = max(
    ARCHITECTURE_RECOVERY_MIN_REMAINING_SECONDS,
    env_int("ARCHITECTURE_RECOVERY_AUDITOR_MIN_REMAINING_SECONDS", 60),
)
ARCHITECTURE_VALIDATION_CACHE_VERSION = "semantic_v2"

# Candidate completeness is a separate guard from the hardware validator.  It
# is enabled by default even when the optional planning/repair baseline is off.
ENABLE_ARCHITECTURE_QUALITY_GATE = env_bool("ENABLE_ARCHITECTURE_QUALITY_GATE", True)
ENABLE_ARCHITECTURE_QUALITY_RETRY = env_bool("ENABLE_ARCHITECTURE_QUALITY_RETRY", True)
ARCHITECTURE_QUALITY_RETRY_MAX_ATTEMPTS = min(1, max(0, env_int("ARCHITECTURE_QUALITY_RETRY_MAX_ATTEMPTS", 1)))
ARCHITECTURE_QUALITY_RETRY_MAX_TOKENS = env_int(
    "ARCHITECTURE_QUALITY_RETRY_MAX_TOKENS",
    ARCHITECTURE_GENERATION_MAX_TOKENS,
)
MAX_QUALITY_RETRY_CONTEXT_CHARS = env_int("MAX_QUALITY_RETRY_CONTEXT_CHARS", 7000)

def clean_id(value, fallback="component"):
    cleaned = str(value or fallback).strip().lower()
    cleaned = re.sub(r"[^a-z0-9]+", "_", cleaned)
    cleaned = re.sub(r"^_+|_+$", "", cleaned)
    return cleaned or fallback

def strip_noncritical_equivalent_language(value):
    text = str(value or "").strip()
    if not text:
        return text

    # Keep the concrete selected item before noncritical procurement language.
    text = re.sub(r"\s+(?:or\s+equivalent|or\s+similar|or\s+compatible\s+equivalent)\b.*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+\((?:or\s+)?equivalent\)\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text

def sanitize_selected_exact_part_text(value):
    """Clean procurement filler without destroying technical notation.

    Do not split valid expressions such as:
    CW/CCW
    TX/RX
    AC/DC
    NTSC/PAL
    SMA/u.FL
    VCC/GND
    BAT+/BAT-
    input/output
    30.5x30.5 or 20x20
    """
    text = str(value or "").strip()

    if not text:
        return text

    text = re.sub(
        r"\s+(?:or\s+equivalent|or\s+similar|or\s+compatible\s+equivalent)\b.*$",
        "",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(
        r"\s+\((?:or\s+)?equivalent\)\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    )

    return re.sub(r"\s+", " ", text).strip()

INTEGRATED_POWER_MODULE_TERMS = [
    "power management module", "pmic", "power-path", "power path",
    "charger boost", "boost charger", "charger + boost", "boost + charger",
    "charger/regulator", "charger and regulator", "charger with regulator",
    "charger with boost", "boost with charger",
    "load sharing", "powerboost", "powerboost 1000c",
    "integrated charger", "integrated boost", "battery management",
    "bms with regulator", "ups module",
]

def emit_architecture_output_progress(result, progress):
    """Emit deterministic progress from the actual parsed LLM architecture output."""
    if not isinstance(result, dict):
        progress("Model output was not a JSON object", event_type="error", status="error")
        return

    architecture = result.get("architecture") or {}
    materials = architecture.get("materials") or []
    components = architecture.get("components") or []
    connections = architecture.get("connections") or []
    workflow_steps = architecture.get("workflow_steps") or []
    validation_requirements = architecture.get("validation_requirements") or []

    progress(
        f"Parsed model output: {len(components)} components, {len(connections)} connections, {len(materials)} materials"
    )

    if workflow_steps:
        progress(f"Build order generated: {len(workflow_steps)} steps")

    # Prefer the deterministic backend severity buckets.
    structural_blockers = as_list(
        architecture.get("structural_blockers")
    )
    verification_items = as_list(
        architecture.get("verification_items")
    )

    if structural_blockers:
        progress(
            f"Structural review needed: "
            f"{len(structural_blockers)} blocking validation items"
        )
    elif verification_items:
        progress(
            f"Verification needed: "
            f"{len(verification_items)} review items"
        )
    else:
        # Fallback for responses logged before final severity aggregation.
        blocking_requirements = [
            requirement
            for requirement in validation_requirements
            if (
                str(requirement.get("status") or "").lower()
                in {"missing", "failed"}
                and not validation_requirement_is_review_only(requirement)
            )
        ]

        datasheet_requirements = [
            requirement
            for requirement in validation_requirements
            if validation_requirement_is_review_only(requirement)
        ]

        if blocking_requirements:
            progress(
                f"Structural review needed: "
                f"{len(blocking_requirements)} blocking validation items"
            )
        elif datasheet_requirements:
            progress(
                f"Verification needed: "
                f"{len(datasheet_requirements)} review items"
            )
        else:
            progress(
                "Validation summary passed with no unresolved items"
            )

    design_status = (
        architecture.get("design_status")
        or result.get("design_status")
        or architecture.get("status")
        or result.get("status")
    )

    if design_status:
        progress(f"Design status: {design_status}")

def make_architecture_progress_logger(request_id):
    started_at = time.perf_counter()
    events = []

    def progress(stage, event_type="stage", status="done", extra=None):
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)

        event = {
            "id": f"{request_id}_{len(events)}",
            "request_id": request_id,
            "type": event_type,
            "status": status,
            "stage": stage,
            "message": stage,
            "elapsed_ms": elapsed_ms,
            "elapsed": max(0, elapsed_ms // 1000),
        }

        if isinstance(extra, dict):
            event.update(extra)

        events.append(event)

        print(
            f"[maverick architecture {request_id}] +{elapsed_ms / 1000:.1f}s {event_type}:{status} {stage}",
            flush=True,
        )

        return event

    progress.events = events
    progress.started_at = started_at
    progress.request_id = request_id
    return progress

def make_streaming_architecture_progress_logger(request_id, out_queue):
    base_progress = make_architecture_progress_logger(request_id)

    def progress(stage, event_type="stage", status="done", extra=None):
        event = base_progress(stage, event_type=event_type, status=status, extra=extra)
        out_queue.put({
            "type": "progress",
            "event": event,
        })
        return event

    progress.events = base_progress.events
    progress.started_at = base_progress.started_at
    progress.request_id = base_progress.request_id
    return progress

def text_describes_integrated_power_management(text):
    text = str(text or "").lower()

    if has_any(text, ["separate charger", "separate regulator", "not integrated"]):
        return False

    has_charger = has_any(text, ["charger", "charging", "charge controller"])
    has_regulator = has_any(text, [
        "regulator", "buck", "boost", "bec", "converter",
        "regulated output", "5v output", "3.3v output",
    ])

    return has_any(text, INTEGRATED_POWER_MODULE_TERMS) or (
        has_charger and has_regulator and has_any(text, ["integrated", "module", "+", "with"])
    )

def strip_quantity_artifacts(value):
    """Remove duplicated display quantity markers from labels/names.

    The UI already renders quantity separately, so a material with quantity=4 should
    not also be named "4x ESCs". This intentionally strips only leading/trailing
    quantity tokens, not real sizes such as 5-inch, 2306, or 1000uF.
    """
    text = str(value or "").strip()
    if not text:
        return text

    text = re.sub(r"^\s*(?:\d+\s*[x×]\s+|[x×]\s*\d+\s+)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+(?:[x×]\s*\d+|\d+\s*[x×])\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text




def quantity_artifact_value(value):
    text = str(value or "")

    if re.search(
        r"^\s*\d+(?:\.\d+)?\s*(?:x|\u00d7)\s*\d+(?:\.\d+)?\s*"
        r"(?:mm|cm|m|in|inch|inches|ft|foot|feet)\b",
        text,
        flags=re.IGNORECASE,
    ):
        return None

    match = re.search(r"^\s*(\d+)\s*(?:x|\u00d7)\b", text, flags=re.IGNORECASE)
    if not match:
        match = re.search(
            r"\b(?:qty|quantity|set of|pack of)\s*(\d+)\b",
            text,
            flags=re.IGNORECASE,
        )

    if not match:
        return None

    try:
        return max(int(match.group(1)), 1)
    except ValueError:
        return None


BOM_ALTERNATIVE_TERMS = [" or ", " choose ", " choice ", " either ", " similar ", " equivalent ", " alternative ", " option "]
BOM_SELECTED_STATUSES = {"selected", "alternative", "optional", "rejected", "uncertain", "external"}

def text_is_rf_antenna(text):
    text = str(text or "").lower()

    has_antenna_noun = has_any(text, [
        "antenna",
        "aerial",
    ])

    has_rf_context = has_any(text, [
        "rf",
        "radio",
        "5.8ghz",
        "5.8 ghz",
        "2.4ghz",
        "2.4 ghz",
        "vtx",
        "receiver",
        "transmitter",
        "sma",
        "rp-sma",
        "mmcx",
        "u.fl",
        "ufl",
        "coax",
        "lhcp",
        "rhcp",
    ])

    return has_antenna_noun and has_rf_context

def material_text_for_bom(material):
    if not isinstance(material, dict):
        material = {"name": str(material or "")}
    return text_blob(
        material.get("name"), material.get("exact_part"), material.get("category"),
        material.get("why"), material.get("notes"), " ".join(str(x) for x in as_list(material.get("alternatives")))
    )

def material_is_external_dependency(material):
    material = material or {}

    raw_status = (
        str(material.get("selected_status") or "")
        .strip()
        .lower()
        .replace("-", "_")
        .replace(" ", "_")
    )

    category = (
        str(material.get("category") or "")
        .strip()
        .lower()
        .replace("-", " ")
        .replace("_", " ")
    )

    text = material_text_for_bom(material)

    if raw_status in {
        "external",
        "external_device",
        "external_interface",
        "external_power_source",
        "user_owned",
        "owned",
    }:
        return True

    if category in {
        "external interface",
        "external device",
        "external source",
        "external power source",
        "external power",
        "external supply",
    }:
        return True

    if category in {"tool", "support", "wiring", "passive"}:
        return False

    return has_any(text, [
        "user-supplied",
        "user supplied",
        "user-provided",
        "user provided",
        "user-owned",
        "user owned",
        "existing external",
        "owned device",
    ]) and has_any(text, [
        "device",
        "phone",
        "laptop",
        "computer",
        "vehicle",
        "instrument",
        "amplifier",
        "receiver",
        "speaker output",
        "power source",
        "supply",
        "outlet",
        "console",
        "appliance",
    ])

def remove_technical_choice_notation(value):
    text = str(value or "")

    technical_slash_terms = [
        r"\bcw\s*/\s*ccw\b",
        r"\btx\s*/\s*rx\b",
        r"\bac\s*/\s*dc\b",
        r"\bntsc\s*/\s*pal\b",
        r"\bvcc\s*/\s*gnd\b",
        r"\bbat\+\s*/\s*bat-\b",
        r"\bsma\s*/\s*u\.?fl\b",
        r"\binput\s*/\s*output\b",
    ]

    for pattern in technical_slash_terms:
        text = re.sub(
            pattern,
            " TECHNICAL_PAIR ",
            text,
            flags=re.IGNORECASE,
        )

    # Protocol/interface mode names are frequently part of one official product
    # title (for example "MicroSD SPI or SDIO Card Breakout Board").  They do
    # not represent two purchasable part alternatives.
    technical_or_terms = [
        r"\bspi\s+or\s+sdio\b",
        r"\bspi\s+or\s+sdmmc\b",
        r"\bi2c\s+or\s+spi\b",
        r"\buart\s+or\s+i2c\b",
        r"\bcan\s+or\s+can[ -]?fd\b",
    ]
    for pattern in technical_or_terms:
        text = re.sub(
            pattern,
            " TECHNICAL_INTERFACE_MODES ",
            text,
            flags=re.IGNORECASE,
        )

    # Mount-pattern alternatives belong in mechanical verification,
    # not unresolved part-selection warnings.
    text = re.sub(
        r"\b\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?"
        r"\s+or\s+"
        r"\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?\b",
        " TECHNICAL_DIMENSION_OPTIONS ",
        text,
        flags=re.IGNORECASE,
    )

    return text

def material_alternative_options(material):
    if material_is_external_dependency(material):
        return []

    explicit_options = [
        str(item).strip()
        for item in as_list(material.get("alternatives"))
        if str(item or "").strip()
    ]

    # Explicit alternatives from the model are authoritative.
    if explicit_options:
        return explicit_options[:6]

    candidate = str(
        material.get("exact_part")
        or material.get("name")
        or ""
    ).strip()

    searchable = remove_technical_choice_notation(candidate)

    has_real_choice_language = bool(re.search(
        r"\b(?:choose|choice|either|alternative|option)\b"
        r"|\s+or\s+",
        searchable,
        flags=re.IGNORECASE,
    ))

    if not has_real_choice_language:
        return []

    # Never split generic slash notation. Real alternatives should use
    # alternatives[] or explicit "A or B" language.
    options = []

    for part in re.split(
        r"\s+or\s+|;",
        searchable,
        flags=re.IGNORECASE,
    ):
        cleaned = strip_quantity_artifacts(part).strip()

        if (
            cleaned
            and "TECHNICAL_PAIR" not in cleaned
            and "TECHNICAL_DIMENSION_OPTIONS" not in cleaned
            and cleaned not in options
        ):
            options.append(cleaned)

    return options[:6]


def normalize_selected_status(value, material=None, alternatives=None):
    material = material or {}
    if not isinstance(material, dict):
        material = {"name": str(material)}

    raw = (
        str(value or "")
        .strip()
        .lower()
        .replace("-", "_")
        .replace(" ", "_")
    )

    # These must be created before any condition references them.
    material_blob = material_text_for_bom(material)
    explicit_kind = explicit_kind_from_category(material.get("category"))

    aliases = {
        "required": "selected",
        "select": "selected",
        "chosen": "selected",
        "maybe": "uncertain",
        "unknown": "uncertain",
        "unresolved": "uncertain",
        "option": "alternative",
        "add_on": "optional",
        "external": "external",
        "external_device": "external",
        "external_interface": "external",
        "external_power_source": "external",
        "user_owned": "external",
        "user-owned": "external",
        "owned": "external",
    }

    # A user-owned/external device is an external dependency even if the
    # model omitted selected_status="external".
    if (
        material_is_external_dependency(material)
        or explicit_kind in {"external_interface", "external_power_source"}
        or text_has_external_power_source(material_blob)
    ):
        return "external"

    status = aliases.get(
        raw,
        raw if raw in BOM_SELECTED_STATUSES else "",
    )

    if status:
        return status

    if alternatives:
        return "uncertain"

    if material.get("required") is False:
        return "optional"

    return "selected"

def as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def unique_issue_values(values):
    """Deduplicate mixed legacy strings and structured issue objects in order."""
    output = []
    seen = set()
    for value in as_list(values):
        if isinstance(value, dict):
            key = ("object", json.dumps(value, sort_keys=True, default=str))
        elif isinstance(value, (list, tuple)):
            key = ("sequence", json.dumps(value, sort_keys=True, default=str))
        else:
            key = ("scalar", str(value))
        if key in seen:
            continue
        seen.add(key)
        output.append(value)
    return output


def deduplicate_mixed_issues(values):
    """Stable semantic dedupe for legacy strings plus structured issues."""
    output = []
    seen = set()
    for value in as_list(values):
        if isinstance(value, dict):
            rule_id = str(value.get("rule_id") or value.get("id") or "")
            subject_type = str(value.get("subject_type") or "")
            subject_id = str(value.get("subject_id") or "")
            graph_ids = (
                tuple(sorted(str(item) for item in value.get("connection_ids") or [])),
                tuple(sorted(str(item) for item in value.get("interface_ids") or [])),
                tuple(sorted(str(item) for item in value.get("net_ids") or [])),
            )
            if rule_id or subject_type or subject_id or any(graph_ids):
                key = (
                    "structured", rule_id, subject_type, subject_id,
                    *graph_ids,
                )
            else:
                key = ("message", normalize_short_text(issue_message_text(value)))
        else:
            key = ("message", normalize_short_text(issue_message_text(value)))
        if key in seen:
            continue
        seen.add(key)
        output.append(value)
    return output


def issue_message_text(issue):
    if isinstance(issue, dict):
        return str(
            issue.get("message")
            or issue.get("problem")
            or issue.get("issue")
            or issue.get("reason")
            or issue.get("id")
            or ""
        ).strip()
    return str(issue or "").strip()


def run_production_electronic_engine(architecture, additional_issues=None):
    """Apply the single typed normalize/repair/validate pipeline used in HTTP output."""
    engine = run_electronic_engine(
        architecture or {},
        additional_issues=additional_issues,
    )
    normalized = engine["architecture"]
    normalized["declared_build_time_tests"] = deepcopy(
        normalized.get("build_time_tests") or []
    )
    normalized["validation_issues"] = engine["issues"]
    normalized["structural_blockers"] = engine["structural_blockers"]
    normalized["verification_items"] = engine["verification_items"]
    normalized["build_time_tests"] = engine["build_time_tests"]
    normalized["advisories"] = engine["advisories"]
    normalized["informational"] = engine["informational"]
    normalized["informational_items"] = engine["informational_items"]
    normalized["issue_counts"] = engine["issue_counts"]
    normalized["root_cause_groups"] = deepcopy(engine.get("root_cause_groups") or [])
    normalized["root_cause_counts"] = deepcopy(engine.get("root_cause_counts") or {})
    normalized["electronic_pipeline"] = engine["pipeline"]
    normalized["electronic_rule_registry"] = engine["rules"]
    normalized["structural_blocker_resolution_registry"] = deepcopy(engine.get("blocker_resolvers") or [])
    normalized["registered_resolver_outcomes"] = deepcopy(engine.get("registered_resolver_outcomes") or {})
    normalized["electronic_engine_input_graph_fingerprint"] = engine.get("input_graph_fingerprint")
    normalized["electronic_engine_output_graph_fingerprint"] = engine.get("graph_fingerprint")
    normalized["electronic_engine_repair_count"] = len(engine.get("repair_log") or [])
    normalized["electronic_engine_changed_graph"] = bool(
        engine.get("input_graph_fingerprint")
        and engine.get("graph_fingerprint")
        and engine.get("input_graph_fingerprint") != engine.get("graph_fingerprint")
    )
    normalized.setdefault("retryable_generation_failures", [])
    normalized.setdefault("schema_failures", [])
    normalized.setdefault("internally_repairable_issues", [])
    return normalized


def structured_service_issue(issue, *, severity=None, category="service_validation", index=0):
    """Preserve typed issues and structure legacy/display diagnostics once."""
    if isinstance(issue, dict):
        item = deepcopy(issue)
        if severity:
            item["severity"] = severity
            item["blocking"] = severity == "structural_blocker"
        return item
    message = issue_message_text(issue)
    resolved_severity = severity or classify_issue_severity(message)
    return {
        "id": clean_id(f"{category}_{index + 1}_{message[:80]}", f"{category}_{index + 1}"),
        "severity": resolved_severity,
        "category": category,
        "subject_type": "architecture",
        "subject_id": "architecture",
        "message": message,
        "required_fields": [],
        "evidence": [],
        "blocking": resolved_severity == "structural_blocker",
    }


def apply_authoritative_validation_report(architecture, report):
    """Project one structured report onto the exact graph returned to the UI."""
    report = deepcopy(report or {})
    buckets = (
        "structural_blockers", "verification_items", "build_time_tests",
        "advisories", "informational",
    )
    for bucket in buckets:
        report[bucket] = list(report.get(bucket) or [])
    report["issues"] = list(report.get("issues") or [])
    report["issue_counts"] = {bucket: len(report[bucket]) for bucket in buckets}
    report["root_cause_groups"] = list(report.get("root_cause_groups") or [])
    report["root_cause_counts"] = dict(report.get("root_cause_counts") or {})
    report["graph_fingerprint"] = architecture.get("graph_fingerprint")
    report["component_ids"] = [
        str(component.get("id"))
        for component in architecture.get("components") or []
        if component.get("id")
    ]
    report["connection_ids"] = [
        str(connection.get("id"))
        for connection in architecture.get("connections") or []
        if connection.get("id")
    ]

    for bucket in buckets:
        architecture[bucket] = report[bucket]
    architecture["informational_items"] = report["informational"]
    architecture["validation_issues"] = report["issues"]
    architecture["issue_counts"] = report["issue_counts"]
    architecture["root_cause_groups"] = report["root_cause_groups"]
    architecture["root_cause_counts"] = report["root_cause_counts"]
    architecture["design_status"] = report["status"]
    architecture["validation_report"] = report
    return architecture


def deduplicate_public_issues(issues):
    """Use the stable public rule/subject/graph-identity key exactly once."""
    severity_rank = {
        "informational": 0,
        "advisory": 1,
        "build_time_test": 2,
        "verification": 3,
        "structural_blocker": 4,
    }
    by_key = {}
    order = []
    for raw in as_list(issues):
        issue = structured_service_issue(raw)
        rule_id = str(issue.get("rule_id") or issue.get("id") or "")
        subject_type = str(issue.get("subject_type") or "")
        subject_id = str(issue.get("subject_id") or "")
        severity = str(issue.get("severity") or "")
        message_key = normalize_short_text(issue_message_text(issue))
        if subject_id == "architecture" and severity != "structural_blocker" and message_key:
            key = ("architecture_message", severity, message_key)
        else:
            key = (
                rule_id,
                subject_type,
                subject_id,
                tuple(sorted(str(value) for value in issue.get("connection_ids") or [])),
                tuple(sorted(str(value) for value in issue.get("interface_ids") or [])),
                tuple(sorted(str(value) for value in issue.get("net_ids") or [])),
            )
        if key not in by_key:
            order.append(key)
            by_key[key] = issue
            continue
        if severity_rank.get(str(issue.get("severity")), 0) > severity_rank.get(
            str(by_key[key].get("severity")), 0
        ):
            by_key[key] = issue
    return [by_key[key] for key in order]


def text_blob(*values):
    return " ".join(str(value or "") for value in values).lower()


def has_any(text, terms):
    return any(term in text for term in terms)

DRIVER_ROLE_TERMS = [
    "motor driver", "servo driver", "h-bridge", "h bridge", "mosfet driver",
    "driver board", "driver module", "relay module", "solid state relay", "ssr",
    "led driver", "current driver", "speed controller", "electronic speed controller",
    "esc", "stepper driver", "amplifier", "amplifier board", "audio amplifier",
    "audio amp", "amp module", "amp board", "class d amplifier", "class-d amplifier",
    "class d amp", "class-d amp", "power amplifier", "speaker amplifier",
    "power stage",
]

CONNECTOR_ROLE_TERMS = [
    "adapter", "input jack", "output jack", "panel jack", "audio jack",
    "terminal block", "terminal", "plug", "socket", "port", "connector",
    "interface connector", "breakout connector",
]

MECHANICAL_STRUCTURE_TERMS = [
    "frame",
    "chassis",
    "enclosure",
    "case",
    "cabinet",
    "speaker box",
    "speaker enclosure",
    "housing",
    "body",
    "mounting plate",
    "mechanical structure",
]

BATTERY_HOLDER_TERMS = [
    "battery holder", "cell holder", "battery clip", "battery snap",
    "9v snap", "aa holder", "aaa holder", "18650 holder",
]

EXTERNAL_POWER_SOURCE_TERMS = [
    "external power source", "external power", "external supply",
    "user-provided power", "user provided power", "user-owned power",
    "user owned power", "wall charger", "wall adapter", "mains adapter",
    "ac adapter", "dc adapter", "power bank", "plug into", "plugs into",
    "from a charger", "from charger", "powered by charger",
]

POWER_NEGOTIATION_ADAPTER_TERMS = [
    "power negotiation", "negotiation module", "sink module", "sink trigger",
    "trigger module", "power sink", "power trigger", "input adapter",
    "power adapter module", "voltage trigger", "source decoy",
]

LIVE_POWER_PROTECTION_TERMS = [
    "fuse", "fused", "breaker", "circuit breaker", "resettable fuse",
    "polyfuse", "ptc fuse", "reverse-polarity", "reverse polarity",
    "overcurrent", "current limiter", "current-limited", "current limited",
    "protection module", "protected power", "inline fuse",
]

PASSIVE_INTERFACE_SUPPORT_TERMS = [
    "pullup", "pull-up", "pulldown", "pull-down", "gate resistor",
    "series resistor", "decoupling capacitor", "bypass capacitor",
    "snubber", "termination resistor",
]


def text_has_battery_holder(text):
    text = str(text or "").lower()
    return has_any(text, BATTERY_HOLDER_TERMS) and not has_any(text, [
        "battery pack", "power bank", "battery with holder", "holder with battery",
        "battery included", "integrated battery",
    ])


def text_has_external_power_source(text):
    text = str(text or "").lower()
    explicit_terms = [term for term in EXTERNAL_POWER_SOURCE_TERMS if term != "power bank"]
    if has_any(text, explicit_terms):
        return True
    return "power bank" in text and has_any(text, [
        "external", "user-provided", "user provided", "user-owned", "user owned",
        "plug into", "plugs into", "from a power bank", "from the power bank",
        "owned power bank",
    ])


def text_is_concrete_power_source(text):
    """Identify the actual energy source, not holders, chargers, or monitors."""
    text = str(text or "").lower()

    if text_has_battery_holder(text):
        return False

    if has_any(text, [
        "battery charger", "charge controller", "battery monitor", "battery sensor",
        "battery management", "bms", "battery protection", "battery connector",
        "battery terminal", "battery cable", "battery harness",
    ]):
        return False

    return has_any(text, [
        "battery", "battery pack", "lipo", "li-po", "li ion", "li-ion",
        "lithium pack", "nimh pack", "alkaline battery", "power supply",
        "dc supply", "wall adapter", "ac adapter", "power bank", "solar panel",
    ])


def text_has_power_negotiation_adapter(text):
    text = str(text or "").lower()
    return has_any(text, POWER_NEGOTIATION_ADAPTER_TERMS) and has_any(text, [
        "power", "voltage", "source", "sink", "trigger", "adapter", "input",
        "charger", "supply", "vbus", "pd", "usb-c", "usb c",
    ])


def text_has_live_power_protection(text):
    text = str(text or "").lower()
    return has_any(text, LIVE_POWER_PROTECTION_TERMS)


def text_has_live_power_switch(text):
    text = str(text or "").lower()
    return has_any(text, LIVE_POWER_SWITCH_TERMS) and has_any(text, [
        "power", "12v", "5v", "24v", "vin", "+12v", "+5v", "dc",
        "amp", "adapter", "supply", "battery", "load", "fused",
    ])


def text_has_live_power_inline(text):
    return text_has_live_power_protection(text) or text_has_live_power_switch(text)


def text_has_mechanical_structure(text):
    text = str(text or "").lower()

    # Communication/data frames are not physical frame structures.
    text = re.sub(
        r"\b(?:can|data|message|packet|video|audio|ethernet)\s+frames?\b",
        "",
        text,
        flags=re.IGNORECASE,
    )

    explicit_structure_phrase = has_any(text, [
        "speaker box",
        "speaker enclosure",
        "mounting plate",
        "mechanical structure",
    ])

    physical_structure_word = bool(
        re.search(
            r"\b(?:frames?|chassis|enclosure|case|cabinet|housing|body)\b",
            text,
            flags=re.IGNORECASE,
        )
    )

    if has_any(text, [
        "screw",
        "standoff",
        "zip tie",
        "heat shrink",
        "wire",
        "cable",
    ]):
        return explicit_structure_phrase or bool(
            re.search(
                r"\b(?:frames?|chassis|enclosure|cabinet|housing)\b",
                text,
                flags=re.IGNORECASE,
            )
        )

    return explicit_structure_phrase or physical_structure_word


def text_has_connector(text):
    text = str(text or "").lower()
    connector_phrases = [
        "input jack", "output jack", "panel jack", "audio jack",
        "terminal block", "interface connector", "breakout connector",
    ]
    if has_any(text, connector_phrases):
        return True
    return bool(re.search(r"\b(adapter|jack|terminal|plug|socket|port|connector)\b", text, flags=re.IGNORECASE))

ACTIVE_LOAD_TERMS = [
    "motor", "servo", "pump", "heater", "solenoid", "linear actuator",
    "led strip", "high power led", "fan", "valve", "buzzer", "speaker",
    "woofer", "tweeter", "full-range driver", "full range driver",
    "relay coil", "load", "actuator",
]

ACTIVE_LOAD_INTERFACE_TERMS = [
    "v+", "v-", "vin", "vout", "gnd", "bat+", "bat-",
    "out+", "out-", "spk+", "spk-", "speaker+", "speaker-",
    "motor+", "motor-", "phase", "coil", "terminal", "terminals",
    "rated", "ohm", "Ω", "amp", "amps", "current", "voltage",
    "watt", "watts", "powered", "drive input", "load output",
]

STRUCTURE_OR_HOLDER_TERMS = [
    "enclosure", "case", "housing", "box", "cabinet", "frame",
    "chassis", "mount", "bracket", "holder", "clip", "strap",
    "stand", "standoff", "panel", "baffle", "gasket", "grille",
    "mechanical kit", "mounting kit",
]

SUPPORT_ONLY_TERMS = [
    "wire", "cable", "screw", "standoff", "zip tie", "heat shrink",
    "gasket", "adhesive", "tape", "foam", "spacer",
]


def text_is_structure_or_holder(text):
    text = str(text or "").lower()
    return has_any(text, STRUCTURE_OR_HOLDER_TERMS)


def text_has_active_load_evidence(text):
    text = str(text or "").lower()

    has_load_word = has_any(text, ACTIVE_LOAD_TERMS)
    has_electrical_interface = has_any(text, ACTIVE_LOAD_INTERFACE_TERMS)

    # "driver" alone is ambiguous: speaker driver is a load, motor driver is not.
    # This just checks for active-load evidence, not final kind.
    return has_load_word and has_electrical_interface


def text_is_support_only(text):
    text = str(text or "").lower()
    return has_any(text, SUPPORT_ONLY_TERMS) and not text_has_active_load_evidence(text)


def text_is_probable_active_load(text):
    text = str(text or "").lower()

    if not has_any(text, ACTIVE_LOAD_TERMS):
        return False

    # Generic guard: enclosures/mounts/holders are not active loads unless
    # the text has clear electrical/load interface evidence.
    if text_is_structure_or_holder(text) and not text_has_active_load_evidence(text):
        return False

    # Generic guard: support-only objects are never active graph loads.
    if text_is_support_only(text):
        return False

    # Exclude driver/power-stage boards from load classification.
    if text_has_driver_stage(text):
        return False

    return True

def text_has_driver_stage(text):
    text = str(text or "").lower()

    # Most driver identities are multi-word phrases, so ordinary substring
    # matching is useful for generated labels such as ``BLHeli_32 ESC board``.
    # Short acronyms are different: the old bare ``"esc" in text`` check also
    # matched unrelated words such as ``produces`` and reclassified brushless
    # motors as Driver nodes.  Keep acronym detection token-boundary-aware.
    acronym_terms = {"esc", "ssr"}
    for term in DRIVER_ROLE_TERMS:
        if term in acronym_terms:
            if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text):
                return True
            continue
        if term in text:
            return True
    return False


def text_is_raw_speaker_load(text):
    text = str(text or "").lower()

    if not has_any(text, [
        "speaker",
        "speaker driver",
        "woofer",
        "tweeter",
        "full-range driver",
        "full range driver",
    ]):
        return False

    if has_any(text, [
        "speaker wire",
        "speaker cable",
        "binding post",
        "binding posts",
        "speaker connector",
        "speaker terminal",
        "grill cloth",
        "grille cloth",
        "speaker grille",
        "speaker grill",
        "speaker enclosure",
        "speaker box",
        "baffle",
        "damping",
        "stuffing",
        "fiberfill",
    ]):
        return False

    return not has_any(text, [
        "amplifier",
        "amp module",
        "class d",
        "class-d",
        "power stage",
        "driver board",
        "driver module",
        "pam8403",
    ])

def text_is_propeller_or_mechanical_load(text):
    # IDs and BOM references are commonly snake_case (propeller_set) while
    # generated labels may use spaces or hyphens. Normalize separators before
    # applying object-identity rules so a passive propeller cannot inherit a
    # stale actuator role merely because its strongest evidence is an ID.
    text = re.sub(r"[_-]+", " ", str(text or "").lower())

    return bool(re.search(
        r"\b(propeller|propellers|props|prop|rotor\s+blade|fan\s+blade|folding\s+prop)\b",
        text,
        flags=re.IGNORECASE,
    )) and not has_any(text, [
        "electronic speed controller",
        "esc board",
        "motor driver",
        "driver board",
        "driver module",
    ])

def normalize_component_display_types(architecture):
    for component in architecture.get("components", []):
        kind = component_kind(component)

        component["semantic_kind"] = kind
        component["type"] = canonical_type_for_kind(kind)
        component["layer"] = canonical_layer_for_kind(kind)

        if kind == "power_distribution" and text_has_live_power_protection(component_text(component)):
            component["role"] = component.get("role") or "overcurrent protection"

    return architecture


def normalize_material_display_categories(architecture):
    for material in architecture.get("materials", []):
        kind = kind_from_material(material)
        material["semantic_kind"] = kind

        if kind not in {"other"}:
            material["category"] = canonical_type_for_kind(kind)

    return architecture

def text_is_protocol_controller(text):
    """A protocol/bus controller is not a physical load driver."""
    text = str(text or "").lower()

    is_protocol_controller = has_any(text, [
        "mcp2515",
        "mcp25625",
        "spi can controller",
        "can controller module",
        "can controller breakout",
        "standalone can controller",
        "protocol controller",
        "bus controller module",
    ])

    is_physical_driver = has_any(text, [
        "can transceiver",
        "canh",
        "canl",
        "motor driver",
        "gate driver",
        "h-bridge",
        "h bridge",
        "power stage",
    ])

    return is_protocol_controller and not is_physical_driver

def semantic_kind_override_from_text(text):
    text = str(text or "").lower()

    if has_any(text, [
        "speaker wire",
        "internal speaker wire",
        "speaker cable",
        "hookup wire",
        "audio cable",
        "two-conductor wire",
    ]):
        return "passive"

    # A physical motor/load driver can contain rail names such as
    # ``24V_FUSED``. The substring "fused" must not reclassify the whole
    # driver as a power-distribution block before its H-bridge outputs are
    # typed.
    if has_any(text, [
        "motor driver", "dual brushed motor driver", "h-bridge", "h bridge",
        "smartdrive", "sabertooth", "gate driver", "electronic speed controller",
        "esc board", "motor power stage",
    ]) and not text_is_protocol_controller(text):
        return "driver"

    if text_has_live_power_inline(text):
        return "power_distribution"

    # Integrated charger/boost boards such as PowerBoost 1000C are live regulators,
    # not external bench chargers/tools. This must run before the generic charger/tool rule.
    if text_describes_integrated_power_management(text):
        return "regulator"

    if has_any(text, ["external charger", "usb charger", "usb-c charger", "wall charger", "wall adapter", "power adapter", "power bank"]) and has_any(text, ["power source", "operating power", "5v", "12v", "supply", "powers", "primary dc power"]):
        return "external_power_source"

    if has_any(text, ["binding post", "binding posts", "terminal pair"]):
        return "connector"

    if has_any(text, ["panel jack", "input jack", "output jack", "audio jack", "trs jack", "3.5mm jack", "3.5 mm jack"]):
        return "connector"

    if "battery holder" in text or "battery clip" in text or "battery snap" in text:
        return "support"

def canonical_type_for_kind(kind):
    return {
        "controller": "Controller",
        "computer": "Computer",
        "sensor": "Sensor",
        "driver": "Driver",
        "actuator": "Actuator",
        "mechanical_load": "Mechanical Load",
        "display": "Display",
        "power_source": "Power Source",
        "external_power_source": "External Power Source",
        "power_distribution": "Power Distribution",
        "regulator": "Regulator",
        "communication": "Communication",
        "connector": "Connector",
        "external_interface": "External Interface",
        "mechanical_structure": "Mechanical Structure",
        "passive": "Passive",
        "external_tool": "Tool",
        "support": "Support",
    }.get(kind, "Other")


def canonical_layer_for_kind(kind):
    return {
        "controller": "compute",
        "computer": "compute",
        "sensor": "sensor",
        "driver": "actuator",
        "actuator": "actuator",
        "mechanical_load": "mechanical",
        "display": "display",
        "power_source": "power",
        "external_power_source": "power",
        "power_distribution": "power",
        "regulator": "power",
        "communication": "communication",
        "connector": "communication",
        "external_interface": "communication",
        "mechanical_structure": "mechanical",
        "passive": "other",
        "external_tool": "other",
        "support": "other",
    }.get(kind, "other")

GENERIC_COMPONENT_LABELS = {
    "frame", "enclosure", "case", "box", "mount", "battery",
    "motor", "motors", "sensor", "controller", "driver", "regulator",
    "camera", "receiver", "antenna", "propeller", "propellers",
    "flight controller", "fc", "video transmitter", "vtx",
    "electronic speed controller", "esc", "speed controller",
    "microsd module", "micro sd module",
    "microsd card module", "micro sd card module",
    "sd card module", "storage module",
}

def specific_component_label_from_bom(component, material_by_id):
    """Return an exact BOM/display label for a vague graph node when available."""
    for key in ("part_id", "bom_part_id", "_source_material_id"):
        raw_ref = str(component.get(key) or "").strip()
        if not raw_ref:
            continue

        material = material_by_id.get(raw_ref)
        if material:
            for value in (material.get("exact_part"), material.get("name")):
                if value and not looks_vague_part_name(value):
                    return strip_quantity_artifacts(value)

        # Some LLM outputs put the exact part name directly in part_id instead of a BOM id.
        # Use it rather than rendering generic labels like "Flight Controller".
        if not looks_vague_part_name(raw_ref) and not raw_ref.startswith("mat_"):
            return strip_quantity_artifacts(raw_ref.replace("_", " "))

    for key in ("exact_part", "selected_part", "name"):
        value = component.get(key)
        if value and not looks_vague_part_name(value):
            return strip_quantity_artifacts(value)

    return ""

def backfill_specific_component_labels(architecture):
    material_by_id = {
        material.get("id"): material
        for material in architecture.get("materials", [])
        if material.get("id")
    }

    for component in architecture.get("components", []):
        label = normalize_short_text(component.get("label"))
        if label not in GENERIC_COMPONENT_LABELS:
            continue

        specific = specific_component_label_from_bom(component, material_by_id)
        if specific:
            component["label"] = specific

    return architecture

def explicit_kind_from_category(value):
    category = str(value or "").strip().lower()
    category = category.replace("-", " ").replace("_", " ")

    mapping = {
        "controller": "controller",
        "computer": "computer",
        "sensor": "sensor",
        "driver": "driver",
        "actuator": "actuator",
        "mechanical load": "mechanical_load",
        "display": "display",
        "power source": "power_source",
        "external power source": "external_power_source",
        "external power": "external_power_source",
        "external supply": "external_power_source",
        "power distribution": "power_distribution",
        "protection": "power_distribution",
        "power protection": "power_distribution",
        "fuse": "power_distribution",
        "breaker": "power_distribution",
        "regulator": "regulator",
        "charger": "regulator",
        "battery charger": "regulator",
        "charging module": "regulator",
        "charge controller": "regulator",
        "communication": "communication",
        "connector": "connector",
        "adapter": "connector",
        "power adapter": "connector",
        "power negotiation": "connector",
        "sink trigger": "connector",
        "external interface": "external_interface",
        "external device": "external_interface",
        "external source": "external_interface",
        "user owned": "external_interface",
        "user provided": "external_interface",
        "mechanical structure": "mechanical_structure",
        "passive": "passive",
        "tool": "external_tool",
        "support": "support",
        "wiring": "support",
    }

    return mapping.get(category)



def role_claim_conflicts_with_category(item):
    text = item["text"]
    kind = item.get("kind")
    warnings = []

    claims_controller = has_any(text, [
        "controller", "control board", "compute board", "computer", "processor",
        "microcontroller", "autopilot", "real-time control", "stabilization"
    ])

    claims_mechanical_structure = has_any(text, [
        "frame", "chassis", "platform", "mounting frame", "body", "enclosure",
        "mechanical structure"
    ])

    claims_regulator = has_any(text, [
        "regulator", "buck", "boost", "bec", "converter", "steps down",
        "steps up", "regulated output", "voltage converter"
    ])

    claims_charger = has_any(text, [
        "charger", "charging module", "balance charger", "charge controller"
    ])

    claims_distribution = has_any(text, [
        "power distribution", "bus bar", "terminal block", "distribution board",
        "distribution block", "power rail"
    ])

    claims_tool = has_any(text, [
        "programmer", "debug probe", "test fixture", "oscilloscope", "multimeter",
        "bench supply", "lab supply"
    ])

    if claims_mechanical_structure and claims_controller and kind not in {"mechanical_structure", "support"}:
        warnings.append(
            "Role contradiction: this item is described as both a physical structure/platform and a controller/computer. Separate the mechanical structure from the controller."
        )

    if claims_charger and claims_regulator and not text_describes_integrated_power_management(text):
        warnings.append(
            "Role ambiguity: this item is described as both a charger and a regulator. "
            "Separate charger/regulator roles unless the part is explicitly an integrated power-management module."
        )

    if claims_tool and has_any(text, ["live power path", "operating power", "main power path", "powers the system"]):
        warnings.append(
            "Tool role error: external tools and test instruments should not be described as live operating components unless the user explicitly asked for a bench-test setup."
        )

    return warnings

def get_materials_by_kind(architecture, kind_terms):
    matches = []

    for material in architecture.get("materials", []):
        text = material_text(material)
        if has_any(text, kind_terms):
            matches.append(material)

    return matches


def infer_wire_kind(connection):
    explicit = str(connection.get("wire_kind") or "").strip().lower()
    if explicit in {"signal", "control"}:
        return "data"
    if explicit in {"power", "data", "mechanical"}:
        return explicit

    text = text_blob(
        connection.get("label"),
        connection.get("interface"),
        connection.get("wire"),
        connection.get("description"),
        connection.get("from_pin"),
        connection.get("to_pin"),
    )

    has_mechanical = has_any(text, [
        "mechanical", "mounts to", "mounted to", "attached to", "bolted to",
        "shaft", "gear mesh", "belt", "pulley", "bracket", "frame mount",
        "coupler", "linkage", "physical attachment", "holds", "mounted inside",
    ])
    has_signal = bool(re.search(
        r"\b(i2c|spi|uart|usb|can|pwm|gpio|analog|audio|line[- ]level|signal|data|control|input|enable|direction|step|tx|rx|sda|scl|mosi|miso|sck|left|right|trs|trrs)\b",
        text,
        flags=re.IGNORECASE,
    ))
    has_load_output = bool(re.search(
        r"\b(speaker\s+output|speaker\s*[+-]|out[+-]|output\s+to\s+(?:speaker|motor|load)|motor phase|phase wire|load output|driver output)\b",
        text,
        flags=re.IGNORECASE,
    ))
    has_power_supply = bool(re.search(
        r"\b(battery|vbat|vin|vout|5v|3\.3v|12v|24v|gnd|ground|power|supply|rail|phase|motor phase|high[- ]current|current|amps|a continuous)\b",
        text,
        flags=re.IGNORECASE,
    ))

    if has_mechanical and not has_signal and not has_power_supply:
        return "mechanical"

    if has_load_output:
        return "power"

    if has_signal:
        return "data"

    if has_power_supply:
        return "power"

    if has_mechanical:
        return "mechanical"

    return "data"

def component_text(component):
    return text_blob(
        component.get("id"),
        component.get("label"),
        component.get("type"),
        component.get("layer"),
        component.get("role"),
        component.get("part_id"),
        component.get("voltage"),
        " ".join(str(item) for item in as_list(component.get("interfaces"))),
    )


def material_text(material):
    return text_blob(
        material.get("id"),
        material.get("name"),
        material.get("category"),
        material.get("exact_part"),
        material.get("why"),
        material.get("notes"),
    )


def component_quantity(component, default=1):
    """Return a conservative positive integer quantity for graph symmetry checks."""
    raw = (component or {}).get("quantity")
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        match = re.search(r"\b(?:qty|quantity|x)\s*[:=]?\s*(\d+)\b", component_text(component or {}), flags=re.IGNORECASE)
        value = int(match.group(1)) if match else int(default or 1)
    return max(1, value)


def component_is_mechanical_actuator_candidate(component):
    """Recognize a real actuator even when generated role/category metadata is stale.

    This deliberately rejects ESC-only and generic motor-driver components. A
    component must either classify as an actuator, expose an explicit mechanical
    output, or have stable physical identity as a motor/servo/linear actuator.
    """
    component = component or {}
    identity = normalize_short_text(text_blob(
        component.get("id"),
        component.get("label"),
        component.get("name"),
        component.get("part_id"),
        component.get("exact_part"),
        component.get("model"),
        component.get("normalized_category"),
        component.get("type"),
    ))
    if not identity or text_is_propeller_or_mechanical_load(identity):
        return False

    explicit_mechanical_output = any(
        isinstance(interface, dict)
        and str(interface.get("kind") or "").strip().lower() == "mechanical"
        and str(interface.get("direction") or "").strip().lower() in {"output", "bidirectional", "structural"}
        for interface in as_list(component.get("typed_interfaces"))
    )
    if component_kind(component) == "actuator" or explicit_mechanical_output:
        return True

    physical_actuator_identity = bool(re.search(
        r"\b(?:brushless|brushed|bldc|dc|ac|stepper|servo|gear[ -]?motor|linear actuator)\b(?:\s+motors?)?"
        r"|\bmotors?\b",
        identity,
        flags=re.IGNORECASE,
    ))
    if not physical_actuator_identity:
        return False

    driver_only = bool(re.search(
        r"\b(?:electronic speed controller|esc|motor driver|h[ -]?bridge|gate driver)\b",
        identity,
        flags=re.IGNORECASE,
    ))
    physical_motor_evidence = bool(re.search(
        r"\b(?:\d{4}\s*(?:kv)?|\d+x\s*motors?|motor bank|motor set|brushless motors?|bldc motors?|gearmotors?|servo motors?)\b",
        identity,
        flags=re.IGNORECASE,
    ))
    return not driver_only or physical_motor_evidence


def mechanical_path_repairability(architecture, load_component):
    """Choose deterministic closure only when actuator/load pairing is bounded."""
    candidates = [
        component
        for component in as_list((architecture or {}).get("components"))
        if component.get("id") != (load_component or {}).get("id")
        and component_is_mechanical_actuator_candidate(component)
    ]
    if len(candidates) == 1:
        return "deterministic"
    if not candidates:
        return "topology_regeneration"

    load_quantity = component_quantity(load_component)
    identities = []
    for candidate in candidates:
        identity = normalize_short_text(first_nonempty(
            candidate.get("part_id"),
            candidate.get("exact_part"),
            candidate.get("label"),
            candidate.get("name"),
        ))
        identity = re.sub(r"\b(?:motor|actuator)[ _-]*[1-9]\d*\b", "motor", identity)
        identities.append(identity)
    if load_quantity == len(candidates) and len(set(identities)) == 1:
        return "deterministic"
    return "topology_regeneration"


def component_kind(component):
    # Concrete passive mechanical identity must override a stale generated
    # canonical actuator/load role.  Models sometimes label a propeller set as
    # an Actuator because it produces thrust, but the motor is the actuator and
    # the propeller is a passive mechanical load.  Trusting the stale role here
    # causes the driver validator to demand an electrical power stage for a
    # propeller and prevents the mechanical-coupling completer from running.
    stable_identity = text_blob(
        component.get("id"),
        component.get("label"),
        component.get("name"),
        component.get("part_id"),
        component.get("exact_part"),
        component.get("model"),
    )
    if text_is_propeller_or_mechanical_load(stable_identity):
        return "mechanical_load"

    canonical_role = str(component.get("canonical_role") or "").strip().lower()
    if canonical_role == "safety_device":
        capabilities = {
            normalize_short_text(
                value.get("name") or value.get("kind") or value.get("id")
                if isinstance(value, dict)
                else value
            ).replace("-", "_").replace(" ", "_")
            for value in as_list(component.get("capabilities"))
        }
        identity = component_text(component)
        live_power_protection = bool(
            capabilities & {
                "power_distribution", "overcurrent_protection",
                "reverse_polarity_protection", "surge_protection",
                "power_path_protection",
            }
            or re.search(
                r"\b(?:fuse|circuit breaker|surge protection|reverse[- ]polarity|"
                r"input protection|power[- ]path protection)\b",
                identity,
                flags=re.IGNORECASE,
            )
        )
        if live_power_protection:
            return "power_distribution"
    canonical_kind = {
        "compute": "computer",
        "controller": "controller",
        "sensor": "sensor",
        "actuator": "actuator",
        "motor": "actuator",
        "load": "actuator",
        "motor_driver": "driver",
        "power_switch": "driver",
        "power_converter": "regulator",
        "communication_bridge": "communication",
        "safety_device": "support",
        "passive_support": "passive",
        "mechanical_support": "mechanical_structure",
        "thermal_support": "support",
        "external_boundary": "external_interface",
        "software_service": "software",
    }.get(canonical_role)
    if canonical_kind:
        return canonical_kind
    text = component_text(component)

    # Classify concrete object identity before trusting an incorrect generated
    # type. Keep descriptions/roles out of this check: a motor description may
    # mention the propeller it drives, but the motor itself is still an
    # actuator. Labels/ids/part references such as "HQProp ... props" are
    # strong enough to identify a passive mechanical load.
    identity_text = text_blob(
        component.get("id"),
        component.get("label"),
        component.get("name"),
        component.get("part_id"),
    )

    # Concrete passive identity beats a stale protocol category inherited from
    # nearby nets/material text.  Pull-ups, thermistor probes, capacitors, and
    # similar two-terminal parts are circuit elements, not bus transceivers or
    # independently powered modules.
    explicit_identity_kind = explicit_kind_from_category(
        component.get("type") or component.get("category")
    )
    if (
        explicit_identity_kind == "passive"
        or has_any(identity_text, [
            "pull-up", "pullup", "pull-down", "pulldown", "bias resistor",
            "termination resistor", "series resistor", "bulk capacitor",
            "electrolytic capacitor", "suppression capacitor",
        ])
    ) and not has_any(identity_text, ["module", "board", "transceiver", "controller", "driver"]):
        return "passive"

    # Protocol controllers such as MCP2515 process communication data.
    # They are not physical drivers merely because the LLM labeled them Driver.
    if text_is_protocol_controller(identity_text):
        return "communication"

    # A signal/logic level translator remains a communication intermediary even
    # when its label says it carries motor commands. The word "motor" describes
    # the downstream signal, not a physical actuator inside the translator.
    if has_any(identity_text, [
        "level shifter", "level translator", "logic translator",
        "voltage translator", "signal translator",
    ]):
        return "communication"

    # Concrete part identity wins over a stale generic display type.  A raw
    # loudspeaker is the electrical load; "driver" in its part name does not
    # make it an amplifier/driver-stage component.
    if text_is_raw_speaker_load(identity_text):
        return "actuator"

    # A physical motor remains an actuator even when its role describes the
    # ESC or motor-driver channel that powers it.  Driver-stage inference must
    # come from the component's own identity, not neighboring hardware named
    # in prose such as "produces thrust from ESC channel 1".
    if (
        re.search(
            r"\b(?:"
            r"(?:brushed|brushless|bldc|dc|ac|stepper|servo)\s+motors?|"
            r"gear[ -]?motors?|"
            r"motors?"
            r")\b",
            identity_text,
        )
        and not text_has_driver_stage(identity_text)
    ):
        return "actuator"

    if text_has_mechanical_structure(identity_text):
        return "mechanical_structure"

    semantic_kind = semantic_kind_override_from_text(text)
    explicit_kind = explicit_kind_from_category(
        component.get("type") or component.get("category")
    )
    # A malformed generated source category cannot override stable physical
    # identity. Drop only the invalid source interpretation here; downstream
    # object classifiers still determine the actual sensor/antenna/passive/etc.
    if explicit_kind in {"power_source", "external_power_source"} and hard_energy_source_exclusion(component):
        explicit_kind = ""

    # A combined purchased assembly may be represented by separate functional
    # graph nodes.  For example, one FC/ESC stack BOM line legitimately backs
    # both a flight-controller node and an ESC node.  BOM-derived words such as
    # "motor driver" or "4-in-1 ESC" must not overwrite strong controller
    # identity on the controller sub-node.
    controller_identity = text_blob(
        component.get("id"), component.get("name"), component.get("role"),
        component.get("description"), " ".join(str(pin) for pin in as_list(component.get("pins"))),
    )
    if (
        explicit_kind in {"controller", "computer"}
        and has_any(controller_identity, [
            "flight controller", "runs betaflight", "stabilization", "autopilot",
            "microcontroller", "processor", "controller firmware", "osd",
        ])
        and not text_has_driver_stage(text_blob(component.get("id"), component.get("name")))
    ):
        return explicit_kind

    selected_status = str(
        component.get("selected_status") or ""
    ).strip().lower()

    # Chargers convert an input source into a controlled battery-charging
    # output. Their labels often include the word "battery", so classify the
    # conversion function before generic concrete-source detection.
    if has_any(identity_text, [
        "battery charger", "li-ion charger", "lithium charger",
        "charging module", "charge controller", "charger",
    ]):
        return "regulator"

    # A user-supplied battery/supply is still a power source. "External"
    # describes ownership/location; it must not erase the electrical role.
    if text_is_concrete_power_source(identity_text):
        if (
            selected_status == "external"
            or explicit_kind == "external_interface"
            or has_any(identity_text, ["external", "vehicle battery", "user supplied", "user-supplied"])
        ):
            return "external_power_source"
        return "power_source"

    if selected_status == "external":
        if (
            explicit_kind in {"power_source", "external_power_source"}
            or text_has_external_power_source(text)
        ):
            return "external_power_source"

        return "external_interface"

    if is_live_external_interface(component):
        return "external_interface"

    # The typed engine's normalized category is structured evidence and is
    # authoritative over a stale model-supplied display type (for example a
    # raw speaker mislabeled as Driver or a battery holder as Power Source).
    normalized_category = str(component.get("normalized_category") or "").strip().lower()
    normalized_kind = {
        "controller": "controller",
        "communication_controller": "communication",
        "communication_can_controller": "communication",
        "communication_transceiver": "communication",
        "communication_can_transceiver": "communication",
        "communication": "communication",
        "sensor": "sensor",
        "display": "display",
        "storage": "communication",
        "driver": "driver",
        "actuator": "actuator",
        "power_source": "power_source",
        "external_power_source": "external_power_source",
        "power_distribution": "power_distribution",
        "regulator": "regulator",
        "charger": "regulator",
        "battery charger": "regulator",
        "charging module": "regulator",
        "charge controller": "regulator",
        "connector": "connector",
        "external_interface": "external_interface",
        "mechanical_structure": "mechanical_structure",
        "mechanical_load": "mechanical_load",
        "passive": "passive",
        "assembly_support": "support",
        "tool": "external_tool",
    }.get(normalized_category)
    if normalized_kind in {"power_source", "external_power_source"} and hard_energy_source_exclusion(component):
        normalized_kind = None
    if normalized_kind:
        return normalized_kind

    if text_is_rf_antenna(text):
        return "communication"

    if text_is_propeller_or_mechanical_load(identity_text):
        return "mechanical_load"

    # Physical driver identity wins over rail/protection words embedded in a
    # net name such as 24V_FUSED. Otherwise a motor driver is reclassified as
    # power distribution and its M1A/M1B outputs inherit the 3.3 V logic domain.
    if semantic_kind == "driver" or text_has_driver_stage(identity_text) or text_has_driver_stage(text):
        return "driver"

    # Live inline power parts are functional graph elements even when the LLM labels
    # them as generic Support because they sit in the operating power path.
    if text_has_live_power_inline(text):
        return "power_distribution"

    # These semantic overrides should beat bad model labels.
    if semantic_kind in {"mechanical_load", "support", "external_tool", "passive"}:
        return semantic_kind

    # Explicit component type should beat random words like "mount_holes".
    if explicit_kind:
        return explicit_kind

    if semantic_kind:
        return semantic_kind

    if text_has_live_power_protection(text):
        return "power_distribution"

    if has_any(text, [
        "external interface", "user-provided", "user provided", "user-owned",
        "user owned", "existing external", "self-powered device", "owned device",
    ]) and not has_any(text, ["charger", "programmer", "debug probe", "test equipment", "tool"]):
        return "external_interface"

    # External tools first, so chargers/programmers/test equipment do not become power sources.
    if has_any(text, [
        "charger", "programmer", "debug probe", "st-link", "j-link", "usbasp",
        "test equipment", "fixture", "oscilloscope", "multimeter", "bench supply",
        "lab supply", "external tool", "tool"
    ]):
        return "external_tool"

    if has_any(text, [
        "regulator", "buck", "boost", "bec", "ldo", "dc-dc", "dc dc",
        "converter", "voltage converter", "step-down", "step down", "step-up", "step up"
    ]):
        return "regulator"

    if has_any(text, [
        "power distribution", "distribution board", "distribution block", "bus bar",
        "terminal block", "fuse block", "power rail", "pdb"
    ]):
        return "power_distribution"

    # Do not infer source identity from voltage/interface prose. A radio,
    # controller, display, or charger may expose "battery contacts" without
    # being the energy source. Concrete sources were already recognized above
    # from identity fields and explicit normalized categories.
    if text_is_concrete_power_source(identity_text):
        return "power_source"

    if text_has_driver_stage(text):
        return "driver"

    if has_any(text, [
        "microcontroller", "mcu", "controller", "control board", "arduino", "esp32",
        "stm32", "rp2040", "teensy", "pico", "plc", "autopilot"
    ]):
        return "controller"

    if has_any(text, [
        "raspberry", "jetson", "computer", "single board computer", "sbc",
        "companion computer", "linux board"
    ]):
        return "computer"

    if has_any(text, [
        "motor", "servo", "pump", "heater", "solenoid", "linear actuator",
        "led strip", "high power led", "fan", "valve", "buzzer", "speaker",
        "relay coil", "actuator"
    ]):
        return "actuator"

    if has_any(text, [
        "propeller", "prop ", "props", "fan blade", "rotor blade", "wheel",
        "pulley", "gear", "belt", "chain", "linkage", "shaft load", "mechanical load"
    ]):
        return "mechanical_load"

    if has_any(text, [
        "radio receiver", "receiver", "rx module", "transmitter", "radio transmitter",
        "wifi", "bluetooth", "lora", "zigbee", "ethernet", "can transceiver",
        "communication module", "telemetry"
    ]):
        return "communication"

    if has_any(text, [
        "sensor", "camera", "imu", "gps", "compass", "encoder", "limit switch",
        "thermistor", "temperature", "humidity", "pressure", "current sensor",
        "voltage sensor", "microphone"
    ]):
        return "sensor"

    if has_any(text, ["display", "oled", "lcd", "screen", "led matrix", "touchscreen"]):
        return "display"

    if text_has_connector(text):
        return "connector"

    if text_has_mechanical_structure(identity_text):
        return "mechanical_structure"

    if has_any(text, ["resistor", "capacitor", "inductor", "diode", "fuse", "pullup", "pull-up", "shunt", "passive"]):
        return "passive"

    if has_any(text, ["wire", "cable", "connector", "screw", "standoff", "strap", "heat shrink", "zip tie", "breadboard", "jumper", "perfboard", "pcb"]):
        return "support"

    return "other"

def extract_first_float(patterns, text):
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            try:
                return float(match.group(1))
            except Exception:
                pass
    return None


def extract_voltage_values(text):
    values = []

    for match in re.finditer(r"\b(\d+(?:\.\d+)?)\s*v\b", str(text or ""), flags=re.IGNORECASE):
        try:
            values.append(float(match.group(1)))
        except Exception:
            pass

    return values


def current_rating_role_from_window(window, full_text=""):
    window = str(window or "").lower()
    full_text = str(full_text or "").lower()

    regulated_output_terms = [
        "regulated output",
        "regulator output",
        "bec output",
        "5v bec",
        "3.3v bec",
        "5v output",
        "3.3v output",
        "output 5v",
        "output 3.3v",
        "logic rail",
        "logic power",
        "vcc out",
        "regulated 5v",
        "regulated 3.3v",
    ]

    regulated_context_terms = [
        "regulated",
        "regulator",
        "buck",
        "boost",
        "bec",
        "ldo",
        "converter",
    ]

    raw_distribution_terms = [
        "main path",
        "main rail",
        "battery rail",
        "source rail",
        "distribution path",
        "raw bus",
        "raw rail",
        "vbat",
        "bat+",
        "bat-",
        "xt60",
        "esc input",
        "driver input",
        "motor current",
        "load current",
        "high-current",
        "high current",
        "bus bar",
    ]

    raw_current_terms = [
        "continuous",
        "burst",
        "peak",
        "main current",
        "battery current",
        "source current",
        "distribution current",
        "load current",
        "motor current",
        "esc current",
    ]

    # Strongest rule:
    # If the amps appear near BEC / regulated-output language, that rating belongs
    # to the logic rail, even if the same part also has XT60/raw input text.
    if has_any(window, regulated_output_terms):
        return "regulated_output"

    has_regulated_context = has_any(window, regulated_context_terms)
    has_raw_context = has_any(window, raw_distribution_terms)
    has_raw_current_context = has_any(window, raw_current_terms)

    if has_regulated_context and not has_raw_current_context:
        return "regulated_output"

    if has_raw_context:
        return "raw_distribution"

    if has_any(full_text, ["power distribution", "pdb", "bus bar", "main power"]):
        if has_any(window, ["5v", "3.3v", "regulated", "bec", "logic"]):
            return "regulated_output"
        return "raw_distribution"

    return "unspecified"


def extract_current_ratings(text):
    text = str(text or "").lower()
    ratings = []
    for match in re.finditer(r"\b(\d+(?:\.\d+)?)\s*(?:a|amp|amps|amperes)\b", text, flags=re.IGNORECASE):
        try:
            value = float(match.group(1))
        except Exception:
            continue
        start = max(0, match.start() - 80)
        end = min(len(text), match.end() + 80)
        window = text[start:end]
        ratings.append({
            "value": value,
            "role": current_rating_role_from_window(window, text),
            "evidence": window.strip()[:160],
        })
    return ratings


def voltage_rating_role_from_window(window, full_text=""):
    window = str(window or "").lower()
    full_text = str(full_text or "").lower()
    if has_any(window, ["logic", "signal level", "gpio level", "control level", "logic-level"]):
        return "logic"
    if has_any(window, ["regulated", "regulator", "buck", "boost", "bec", "ldo", "converter", "vcc out", "output", "out rail"]):
        return "regulated_output"
    if has_any(window, ["battery", "source", "input", "vin", "vbat", "raw", "main rail", "source rail", "supply range"]):
        return "input"
    if has_any(window, ["load", "driver output", "motor output", "speaker output", "actuator output"]):
        return "load_output"
    if has_any(full_text, ["battery", "source", "vin", "vbat"]) and not has_any(window, ["output", "logic", "regulated"]):
        return "input"
    return "unknown"


def voltage_spec(min_v=None, nominal_v=None, max_v=None, rail="unknown", lipo_s_min=None, lipo_s_max=None):
    return {
        "min_v": min_v,
        "nominal_v": nominal_v,
        "max_v": max_v,
        "rail": rail,
        "lipo_s_min": lipo_s_min,
        "lipo_s_max": lipo_s_max,
    }


def empty_normalized_specs(source="model", confidence=0.0, notes=""):
    return {
        "power": {
            "input_voltage": voltage_spec(),
            "output_voltage": [],
            "current": {"continuous_a": None, "peak_a": None, "role": "unknown"},
            "power_w": None,
        },
        "signal": {
            "protocols": [],
            "logic_voltage_v": None,
            "analog": False,
            "requires_common_ground": None,
        },
        "mechanical": {
            "mount_pattern": "",
            "dimensions_mm": {},
            "interface_family": "",
            "orientation": "",
            "quantity_pairing": "",
        },
        "connector": {
            "connector_type": "",
            "polarity": "",
            "pin_count": None,
            "keyed": None,
        },
        "communication": {
            "communication_role": "unknown",
            "medium": "unknown",
            "payload_type": "unknown",
        },
        "evidence": {
            "source": source,
            "confidence": confidence,
            "notes": notes,
        },
    }


def merge_nested_dict(base, override):
    if not isinstance(override, dict):
        return base
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge_nested_dict(base[key], value)
        else:
            base[key] = value
    return base


def extract_voltage_ratings(text):
    text = str(text or "").lower()
    ratings = []

    for match in re.finditer(r"\b(\d+)\s*s?\s*(?:-|–|to)\s*(\d+)\s*s\b", text, flags=re.IGNORECASE):
        try:
            low = int(match.group(1))
            high = int(match.group(2))
        except Exception:
            continue
        start = max(0, match.start() - 80)
        end = min(len(text), match.end() + 80)
        window = text[start:end]
        ratings.append({
            "role": "input",
            "rail": "raw",
            "min_v": 3.0 * low,
            "nominal_v": 3.7 * low if low == high else None,
            "max_v": 4.2 * high,
            "lipo_s_min": low,
            "lipo_s_max": high,
            "evidence": window.strip()[:160],
        })

    for match in re.finditer(r"\b(\d+)\s*s\b", text, flags=re.IGNORECASE):
        try:
            series = int(match.group(1))
        except Exception:
            continue
        start = max(0, match.start() - 80)
        end = min(len(text), match.end() + 80)
        window = text[start:end]
        ratings.append({
            "role": voltage_rating_role_from_window(window, text),
            "rail": "raw",
            "min_v": 3.0 * series,
            "nominal_v": 3.7 * series,
            "max_v": 4.2 * series,
            "lipo_s_min": series,
            "lipo_s_max": series,
            "evidence": window.strip()[:160],
        })

    for match in re.finditer(r"\b(\d+(?:\.\d+)?)\s*v\b", text, flags=re.IGNORECASE):
        try:
            value = float(match.group(1))
        except Exception:
            continue
        start = max(0, match.start() - 80)
        end = min(len(text), match.end() + 80)
        window = text[start:end]
        role = voltage_rating_role_from_window(window, text)
        rail = "logic" if role == "logic" else "regulated" if role == "regulated_output" else "raw" if role == "input" else "unknown"
        ratings.append({
            "role": role,
            "rail": rail,
            "min_v": value,
            "nominal_v": value,
            "max_v": value,
            "lipo_s_min": None,
            "lipo_s_max": None,
            "evidence": window.strip()[:160],
        })
    return ratings


def choose_input_voltage_spec(voltage_ratings):
    candidates = [
        rating for rating in voltage_ratings
        if rating.get("role") == "input" or rating.get("lipo_s_min") or rating.get("lipo_s_max")
    ]
    if not candidates:
        return voltage_spec()
    min_v = min([rating.get("min_v") for rating in candidates if rating.get("min_v") is not None] or [None])
    max_v = max([rating.get("max_v") for rating in candidates if rating.get("max_v") is not None] or [None])
    nominal_values = [rating.get("nominal_v") for rating in candidates if rating.get("nominal_v") is not None]
    lipo_min = min([rating.get("lipo_s_min") for rating in candidates if rating.get("lipo_s_min")] or [None])
    lipo_max = max([rating.get("lipo_s_max") for rating in candidates if rating.get("lipo_s_max")] or [None])
    return voltage_spec(
        min_v=min_v,
        nominal_v=nominal_values[0] if len(set(nominal_values)) == 1 else None,
        max_v=max_v,
        rail="raw",
        lipo_s_min=lipo_min,
        lipo_s_max=lipo_max,
    )


def normalized_current_from_ratings(current_ratings):
    if not current_ratings:
        return {"continuous_a": None, "peak_a": None, "role": "unknown"}
    output_roles = {"raw_distribution", "regulated_output"}
    by_role = {}
    for rating in current_ratings:
        role = rating.get("role") or "unknown"
        by_role[role] = max(by_role.get(role, 0), rating.get("value") or 0)
    if "raw_distribution" in by_role:
        return {"continuous_a": by_role["raw_distribution"], "peak_a": None, "role": "output"}
    if "regulated_output" in by_role:
        return {"continuous_a": by_role["regulated_output"], "peak_a": None, "role": "output"}
    best = max(current_ratings, key=lambda rating: rating.get("value") or 0)
    return {"continuous_a": best.get("value"), "peak_a": None, "role": "unknown" if best.get("role") not in output_roles else "output"}


def extract_protocols_from_text(text):
    protocols = []
    for protocol in ["i2c", "spi", "uart", "usb", "can", "pwm", "gpio", "analog", "audio", "ethernet", "rs485", "rs-485"]:
        if re.search(rf"\b{re.escape(protocol)}\b", str(text or ""), flags=re.IGNORECASE):
            protocols.append(protocol.upper() if protocol not in {"analog", "audio"} else protocol)
    return list(dict.fromkeys(protocols))


def communication_role_from_text(text):
    text = str(text or "").lower()
    if has_any(text, ["external controller", "handheld controller", "user controller", "remote control"]):
        return "external_controller"
    if has_any(text, ["onboard receiver", "receiver module", "rx module"]):
        return "onboard_receiver"
    if has_any(text, ["transmitter module", "video transmitter", "telemetry transmitter", "audio transmitter"]):
        return "output_transmitter"
    if has_any(text, ["gateway", "repeater", "relay"]):
        return "relay"
    if has_any(text, ["bidirectional", "transceiver"]):
        return "bidirectional"
    if "receiver" in text:
        return "sink"
    if "transmitter" in text:
        return "source"
    return "unknown"


def communication_medium_from_text(text):
    text = str(text or "").lower()
    if has_any(text, ["rf", "radio", "wifi", "wi-fi", "bluetooth", "lora", "zigbee"]):
        return "rf"
    if has_any(text, ["ethernet", "usb", "uart", "can", "rs485", "wire"]):
        return "wired"
    if has_any(text, ["optical", "ir ", "infrared"]):
        return "optical"
    if has_any(text, ["audio", "microphone", "speaker"]):
        return "audio"
    if has_any(text, ["network", "ip "]):
        return "network"
    return "unknown"


def communication_payload_from_text(text):
    text = str(text or "").lower()
    if has_any(text, ["control", "command", "pwm", "sbus", "dshot"]):
        return "control"
    if "telemetry" in text:
        return "telemetry"
    if has_any(text, ["video", "camera"]):
        return "video"
    if has_any(text, ["audio", "voice", "music"]):
        return "audio"
    if has_any(text, ["data", "sensor", "message"]):
        return "data"
    return "unknown"


def normalized_specs_from_text(text, provided=None, source="model"):
    text = str(text or "")
    specs = empty_normalized_specs(source=source, confidence=0.55 if text.strip() else 0.0, notes=text[:240])
    voltage_ratings = extract_voltage_ratings(text)
    current_ratings = extract_current_ratings(text)

    specs["power"]["input_voltage"] = choose_input_voltage_spec(voltage_ratings)
    output_voltages = []
    for rating in voltage_ratings:
        if rating.get("role") in {"regulated_output", "load_output"}:
            output_voltages.append(voltage_spec(
                min_v=rating.get("min_v"),
                nominal_v=rating.get("nominal_v"),
                max_v=rating.get("max_v"),
                rail=rating.get("rail") or "unknown",
                lipo_s_min=rating.get("lipo_s_min"),
                lipo_s_max=rating.get("lipo_s_max"),
            ))
        if rating.get("role") == "logic" and specs["signal"]["logic_voltage_v"] is None:
            specs["signal"]["logic_voltage_v"] = rating.get("nominal_v")

    specs["power"]["output_voltage"] = output_voltages
    specs["power"]["current"] = normalized_current_from_ratings(current_ratings)
    power_w = extract_first_float([r"\b(\d+(?:\.\d+)?)\s*w\b", r"\b(\d+(?:\.\d+)?)\s*watt"], text)
    specs["power"]["power_w"] = power_w

    specs["signal"]["protocols"] = extract_protocols_from_text(text)
    specs["signal"]["analog"] = has_any(text.lower(), ["analog", "line-level", "line level", "audio"])
    if has_any(text.lower(), ["common ground", "shared ground", "ground reference"]):
        specs["signal"]["requires_common_ground"] = True

    dim_mm = extract_first_float([r"\b(\d+(?:\.\d+)?)\s*mm\b"], text.lower())
    if dim_mm:
        specs["mechanical"]["dimensions_mm"]["primary"] = dim_mm
    if has_any(text.lower(), ["mount", "mounting", "standoff", "bracket", "pattern"]):
        specs["mechanical"]["mount_pattern"] = text[:120]
        specs["mechanical"]["interface_family"] = "mounting"
    if has_any(text.lower(), ["cw", "clockwise", "ccw", "counterclockwise", "counter-clockwise"]):
        specs["mechanical"]["orientation"] = text[:120]
    if has_any(text.lower(), ["pair", "matched", "left/right", "cw/ccw", "ccw/cw"]):
        specs["mechanical"]["quantity_pairing"] = text[:120]

    connector_match = re.search(r"\b(xt60|usb-c|usb-a|usb|jst|barrel jack|terminal block|trs|trrs|rj45|dupont|molex)\b", text, flags=re.IGNORECASE)
    if connector_match:
        specs["connector"]["connector_type"] = connector_match.group(1)
    pin_match = re.search(r"\b(\d+)\s*(?:pin|pins)\b", text, flags=re.IGNORECASE)
    if pin_match:
        specs["connector"]["pin_count"] = int(pin_match.group(1))
    if has_any(text.lower(), ["keyed", "polarized"]):
        specs["connector"]["keyed"] = True
    if has_any(text.lower(), ["+", "-", "polarity", "reverse polarity"]):
        specs["connector"]["polarity"] = "polarized"

    specs["communication"]["communication_role"] = communication_role_from_text(text)
    specs["communication"]["medium"] = communication_medium_from_text(text)
    specs["communication"]["payload_type"] = communication_payload_from_text(text)

    return merge_nested_dict(specs, provided or {})


def extract_lipo_series_values(text):
    values = []

    for match in re.finditer(r"\b(\d+)\s*s\b", str(text or ""), flags=re.IGNORECASE):
        try:
            values.append(int(match.group(1)))
        except Exception:
            pass

    return sorted(set(values))


def lipo_series_voltage_range_conflicts(series_values, voltage_values):
    if not series_values or not voltage_values:
        return False

    min_series = min(series_values)
    max_series = max(series_values)
    min_voltage = min(voltage_values)
    max_voltage = max(voltage_values)

    min_nominal = 3.7 * min_series
    max_nominal = 3.7 * max_series

    # Example: 7.4V-22.2V is approximately 2S-6S nominal, not 3S-16S.
    if min_voltage < min_nominal - 1.0:
        return True

    if max_voltage < max_nominal - 1.0:
        return True

    return False


def is_high_current_or_moving_context(text):
    """Return True only for explicit high-current or genuinely moving-load context.

    Do not treat generic hardware words such as ``blade`` as motion by themselves.
    For example, an automotive blade fuse is power protection, not a rotating load.
    """
    text = str(text or "").lower()
    text = text.replace("heat shrink", "insulation")

    # Remove explicit statements saying that a design is not high-current.
    text = re.sub(
        r"\b(?:no|without)\s+(?:any\s+)?high[- ]current\s+loads?\b",
        "",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(
        r"\bnot\s+(?:a\s+)?high[- ]current"
        r"(?:\s+or\s+moving[- ]load)?\s+system\b",
        "",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(
        r"\bdoes\s+not\s+(?:contain|include|use|drive)\s+"
        r"(?:any\s+)?high[- ]current\s+loads?\b",
        "",
        text,
        flags=re.IGNORECASE,
    )

    # "Low-current logger" is evidence against high-current classification,
    # while any real moving-load words elsewhere still remain detectable.
    text = re.sub(
        r"\blow[- ]current\b",
        "",
        text,
        flags=re.IGNORECASE,
    )

    explicit_high_current = bool(re.search(
        r"\b(?:"
        r"high[- ]current|high[- ]power|stall current|inrush|"
        r"mains|ac line|120v|240v|stored[- ]energy"
        r")\b",
        text,
        flags=re.IGNORECASE,
    ))

    moving_load = bool(re.search(
        r"\b(?:"
        r"motors?|escs?|servos?|pumps?|heaters?|heating elements?|"
        r"solenoids?|moving loads?|motion systems?|wheels?|"
        r"propellers?|rotors?|rotating loads?|fans?|pulleys?|gears?|"
        r"(?:fan|rotor|propeller|turbine|cutting)\s+blades?|"
        r"blades?\s+(?:pitch|rotation|rpm)"
        r")\b",
        text,
        flags=re.IGNORECASE,
    ))

    return explicit_high_current or moving_load


def is_vehicle_environment_context(text):
    return bool(
        re.search(
            r"\b(?:vehicle|automotive|car|truck|tractor|mobile equipment)\b",
            str(text or ""),
            flags=re.IGNORECASE,
        )
    )

def is_bench_or_tool_context(text):
    return has_any(str(text or "").lower(), [
        "bench", "prototype", "test only", "programmer", "debug", "charger", "tool", "lab supply",
        "bench supply", "breadboard test", "temporary",
    ])


def has_explicit_cw_ccw_pair(text):
    text = str(text or "").lower()

    has_two_cw = bool(re.search(r"\b2\s*(?:x|×)?\s*(?:cw|clockwise)\b", text))
    has_two_ccw = bool(re.search(r"\b2\s*(?:x|×)?\s*(?:ccw|counter[- ]?clockwise)\b", text))

    has_pair_set = bool(re.search(
        r"\b(?:cw\s*/\s*ccw|ccw\s*/\s*cw|cw\s+and\s+ccw|clockwise\s+and\s+counter[- ]?clockwise)\b",
        text,
        flags=re.IGNORECASE,
    ))

    has_set_or_pair = has_any(text, ["set", "pair", "matched", "4pcs", "4 pcs", "pack of 4"])

    return (has_two_cw and has_two_ccw) or (has_pair_set and has_set_or_pair)


def has_prop_direction_contradiction(text):
    text = str(text or "").lower()

    cw_for_ccw = bool(
        re.search(r"\bcw\b[^.;\n]{0,90}counter[- ]?clockwise", text)
        or re.search(r"clockwise[^.;\n]{0,90}counter[- ]?clockwise", text)
    )

    ccw_for_cw = bool(
        re.search(r"\bccw\b[^.;\n]{0,90}for\s+clockwise", text)
        or re.search(r"counter[- ]?clockwise[^.;\n]{0,90}for\s+clockwise", text)
    )

    return cw_for_ccw or ccw_for_cw


def is_low_voltage_logic_context(text):
    text = str(text or "").lower()
    return has_any(text, [
        "logic rail",
        "5v logic",
        "3.3v logic",
        "near modules",
        "near module",
        "decoupling near",
        "logic decoupling",
        "5v rail",
        "3.3v rail",
    ])


def has_cw_direction(text):
    text = str(text or "").lower()
    return bool(re.search(r"\b(cw|clockwise)\b", text))


def has_ccw_direction(text):
    text = str(text or "").lower()
    return bool(re.search(r"\b(ccw|counterclockwise|counter-clockwise)\b", text))


def has_repeated_single_direction(text):
    text = str(text or "").lower()

    return bool(
        re.search(r"\b[23468]\s*[x×]\s+[^.;,\n]{0,60}\b(cw|clockwise)\b", text)
        or re.search(r"\b[23468]\s*[x×]\s+[^.;,\n]{0,60}\b(ccw|counterclockwise|counter-clockwise)\b", text)
    )


def extract_specs_from_text(text):
    text = str(text or "").lower()

    specs = {
        "frame_mm": None,
        "motor_stator_diameter_mm": None,
        "motor_stator_height_mm": None,
        "kv": None,
        "prop_inches": None,
        "prop_mm": None,
        "battery_s": None,
        "battery_mah": None,
        "battery_c": None,
        "current_a": None,
        "regulator_current_a": None,
        "current_ratings": [],
        "voltage_values": extract_voltage_values(text),
        "voltage_ratings": extract_voltage_ratings(text),
        "battery_series_values": extract_lipo_series_values(text),
        "wire_awg": None,
        "wire_mm2": None,
    }

    if has_any(text, ["frame", "chassis", "platform", "structure", "wheelbase", "diameter", "clearance"]):
        parsed_frame_mm = extract_first_float(
            [
                r"\b(\d{2,4})\s*mm\b",
                r"\b(\d+(?:\.\d+)?)\s*cm\b",
            ],
            text,
        )

        if parsed_frame_mm and "cm" in text and parsed_frame_mm < 100:
            parsed_frame_mm *= 10

        if parsed_frame_mm:
            specs["frame_mm"] = parsed_frame_mm

    if has_any(text, ["motor", "brushless", "stepper"]):
        motor_match = re.search(r"\b([1-4]\d)(\d{2})\b", text)
        if motor_match:
            specs["motor_stator_diameter_mm"] = float(motor_match.group(1))
            specs["motor_stator_height_mm"] = float(motor_match.group(2))

        specs["kv"] = extract_first_float(
            [
                r"\b(\d{3,5})\s*kv\b",
                r"\bkv\s*(\d{3,5})\b",
            ],
            text,
        )

    if has_any(text, ["prop", "propeller", "rotor", "wheel", "blade", "fan blade", "pulley", "gear"]):
        specs["prop_inches"] = extract_first_float(
            [
                r"\b(\d+(?:\.\d+)?)\s*(?:in|inch|inches|\"|-inch)\b",
                r"\b(\d+(?:\.\d+)?)\s*[x×]\s*\d+(?:\.\d+)?\b",
            ],
            text,
        )

        specs["prop_mm"] = extract_first_float(
            [
                r"\b(\d+(?:\.\d+)?)\s*mm\b",
            ],
            text,
        )

    specs["battery_s"] = extract_first_float([r"\b(\d+)\s*s\b"], text)
    specs["battery_mah"] = extract_first_float([r"\b(\d{3,6})\s*mah\b"], text)
    specs["battery_c"] = extract_first_float([r"\b(\d+(?:\.\d+)?)\s*c\b"], text)

    specs["current_ratings"] = extract_current_ratings(text)
    if specs["current_ratings"]:
        specs["current_a"] = specs["current_ratings"][0]["value"]

    specs["wire_awg"] = extract_first_float(
        [
            r"\bawg\s*(\d{1,2})\b",
            r"\b(\d{1,2})\s*awg\b",
        ],
        text,
    )

    specs["wire_mm2"] = extract_first_float(
        [
            r"\b(\d+(?:\.\d+)?)\s*mm2\b",
            r"\b(\d+(?:\.\d+)?)\s*mm\^2\b",
            r"\b(\d+(?:\.\d+)?)\s*mm²\b",
        ],
        text,
    )

    if has_any(text, ["regulator", "buck", "boost", "bec", "ldo", "converter"]):
        regulated_values = [
            rating["value"]
            for rating in specs["current_ratings"]
            if rating.get("role") == "regulated_output"
        ]
        specs["regulator_current_a"] = max(regulated_values) if regulated_values else specs["current_a"]

    return specs


def kind_from_material(material):
    category = str(material.get("category") or "").lower()

    name_text = text_blob(
        material.get("id", ""),
        material.get("name", ""),
        material.get("exact_part", ""),
        category,
    )

    if text_is_protocol_controller(name_text):
        return "communication"

    full_text = material_text(material)

    # Harnesses, pigtails, straps, pads, and loose wire are support items even
    # when an LLM incorrectly labels them as a power source. Their name is more
    # specific than a broad category field.
    if has_any(name_text, [
        "pigtail", "hookup wire", "silicone wire", "signal wire",
        "motor wire", "battery strap", "battery straps", "anti-slip pad",
        "anti slip pad", "heat-shrink", "heat shrink", "standoff",
    ]):
        return "support"

    category_key = category.replace("-", " ").replace("_", " ")
    if "motor driver" in category_key or category_key.startswith("driver"):
        return "driver"
    if "flight controller" in category_key or category_key.startswith("controller"):
        return "controller"
    if "connector" in category_key:
        return "connector"

    explicit_kind = explicit_kind_from_category(category)
    if explicit_kind in {
        "controller", "driver", "sensor", "actuator", "mechanical_load",
        "display", "communication", "connector", "mechanical_structure",
        "passive", "support", "external_interface", "external_power_source",
    }:
        return explicit_kind

    # Concrete electrical identity beats a generic "External Interface"
    # category. A vehicle battery is an external power source, not a data port.
    if text_is_concrete_power_source(name_text):
        if (
            explicit_kind_from_category(category) == "external_interface"
            or has_any(name_text, ["external", "vehicle battery", "user supplied", "user-supplied"])
        ):
            return "external_power_source"
        return "power_source"

    if text_is_rf_antenna(name_text):
        return "communication"

    # Concrete mechanical object beats vague categories such as
    # "Actuator Support" or "Accessory".
    if text_is_propeller_or_mechanical_load(name_text):
        return "mechanical_load"

    semantic_kind = semantic_kind_override_from_text(name_text)
    if semantic_kind:
        return semantic_kind

    if has_any(name_text, ["wire", "cable", "pigtail", "lead", "harness", "speaker wire", "trs cable", "usb cable"]):
        return "support"

    if text_has_live_power_protection(name_text):
        return "power_distribution"

    if text_has_power_negotiation_adapter(name_text):
        return "connector"

    if text_has_external_power_source(name_text):
        return "external_power_source"

    if text_describes_integrated_power_management(full_text) or text_describes_integrated_power_management(name_text):
        return "regulator"

    if explicit_kind:
        return explicit_kind

    if has_any(name_text, [
        "external interface", "user-provided", "user provided", "user-owned",
        "user owned", "existing external", "self-powered device", "owned device",
    ]):
        return "external_interface"

    # Materials often mention other parts in notes/why, so classify by the item itself first.
    if "tool" in category or has_any(name_text, ["charger", "programmer", "debug probe", "usbasp", "st-link", "j-link", "bench supply", "lab supply"]):
        return "external_tool"

    if "passive" in category or has_any(name_text, ["resistor", "capacitor", "inductor", "diode", "pullup", "pull-up", "shunt"]):
        return "passive"

    if "connector" in category or has_any(name_text, ["adapter", "input jack", "output jack", "panel jack", "audio jack", "terminal block", "plug", "socket", "port", "interface connector"]):
        return "connector"

    if text_is_propeller_or_mechanical_load(name_text):
        return "mechanical_load"

    if "wiring" in category or "support" in category or has_any(name_text, ["wire", "cable", "screw", "standoff", "mount", "strap", "breadboard", "jumper", "heat shrink", "zip tie", "perfboard", "pcb"]):
        return "support"

    if has_any(name_text, ["regulator", "buck", "boost", "bec", "converter", "dc-dc", "dc dc", "ldo"]):
        return "regulator"

    if has_any(name_text, ["power distribution", "power module", "bus bar", "distribution board", "distribution block", "power rail", "pdb"]):
        return "power_distribution"

    if "power" in category and has_any(name_text, ["battery", "lipo", "li po", "li-ion", "power supply", "adapter", "supply", "solar panel", "power bank"]):
        return "power_source"

    if text_has_driver_stage(name_text):
        return "driver"

    if has_any(name_text, ["motor", "servo", "pump", "heater", "solenoid", "linear actuator", "led strip", "fan", "valve", "buzzer", "speaker"]):
        return "actuator"

    if has_any(name_text, ["propeller", " prop", "props", "fan blade", "rotor blade", "wheel", "pulley", "gear", "belt", "chain", "linkage"]):
        return "mechanical_load"

    if text_has_mechanical_structure(name_text):
        return "mechanical_structure"

    fake_component = {
        "id": material.get("id", ""),
        "label": (
            material.get("name")
            or material.get("exact_part")
            or material.get("id")
            or ""
        ),
        "type": material.get("category", ""),
        "role": full_text,
        "voltage": material.get("notes", ""),
        "interfaces": [],
    }
    return component_kind(fake_component)

def collect_design_items(architecture):
    items = []

    for material in architecture.get("materials", []):
        text = material_text(material)

        try:
            quantity = int(material.get("quantity", 1))
        except Exception:
            quantity = 1

        items.append({
            "source": "material",
            "id": material.get("id", ""),
            "name": material.get("name", ""),
            "kind": kind_from_material(material),
            "quantity": max(quantity, 1),
            "text": text,
            "specs": extract_specs_from_text(text),
            "normalized_specs": material.get("normalized_specs") or normalized_specs_from_text(text),
        })

    for component in architecture.get("components", []):
        text = component_text(component)

        items.append({
            "source": "component",
            "id": component.get("id", ""),
            "name": component.get("label", ""),
            "kind": component_kind(component),
            "quantity": 1,
            "text": text,
            "specs": extract_specs_from_text(text),
            "normalized_specs": component.get("normalized_specs") or normalized_specs_from_text(text),
        })

    return items


def items_of_kind(items, *kinds):
    wanted = set(kinds)
    return [item for item in items if item["kind"] in wanted]


def first_spec(items, spec_name):
    for item in items:
        value = item["specs"].get(spec_name)
        if value is not None:
            return value
    return None


def total_current_capacity(items, current_role=None):
    # Materials and expanded graph components can describe the same hardware.
    # Use the larger source subtotal instead of summing materials + components
    # and double-counting a BOM item that was expanded into graph nodes.
    totals_by_source = {}

    for item in items:
        if current_role:
            current_values = [
                rating.get("value")
                for rating in item["specs"].get("current_ratings", [])
                if rating.get("role") == current_role and rating.get("value")
            ]
            current = max(current_values) if current_values else None
        else:
            current = item["specs"].get("current_a")
        if current:
            totals_by_source[item.get("source") or "unknown"] = totals_by_source.get(item.get("source") or "unknown", 0) + current * item["quantity"]

    return max(totals_by_source.values()) if totals_by_source else None


def max_current_capacity(items, current_role=None):
    """Return the largest single-device current rating without summing series parts."""
    values = []

    for item in items:
        if current_role:
            item_values = [
                rating.get("value")
                for rating in item["specs"].get("current_ratings", [])
                if rating.get("role") == current_role and rating.get("value")
            ]
            current = max(item_values) if item_values else None
        else:
            current = item["specs"].get("current_a")

        if current:
            values.append(current)

    return max(values) if values else None


def battery_continuous_current_a(battery_items):
    best = None

    for item in battery_items:
        mah = item["specs"].get("battery_mah")
        c_rating = item["specs"].get("battery_c")

        if mah and c_rating:
            current = (mah / 1000.0) * c_rating
            best = max(best or 0, current)

    return best

def expected_lipo_voltage(series_count):
    if not series_count:
        return None

    return {
        "nominal": 3.7 * series_count,
        "full": 4.2 * series_count,
        "low": 3.3 * series_count,
    }


def voltage_values_look_wrong_for_series(voltage_values, series_count):
    expected = expected_lipo_voltage(series_count)

    if not expected or not voltage_values:
        return False

    nominal = expected["nominal"]
    full = expected["full"]

    for voltage in voltage_values:
        if abs(voltage - nominal) <= 1.0 or abs(voltage - full) <= 1.0:
            return False

    return True


def component_kind_by_id(architecture):
    return {
        component.get("id"): component_kind(component)
        for component in architecture.get("components", [])
    }


def prop_diameter_mm_from_specs(specs):
    if specs.get("prop_inches"):
        return specs["prop_inches"] * 25.4

    return specs.get("prop_mm")


def connection_touches_kind(connection, kind_map, kind):
    return kind_map.get(connection.get("from")) == kind or kind_map.get(connection.get("to")) == kind


def connection_between_kinds(connection, kind_map, kind_a, kind_b):
    from_kind = kind_map.get(connection.get("from"))
    to_kind = kind_map.get(connection.get("to"))

    return {from_kind, to_kind} == {kind_a, kind_b}



def connection_text(connection):
    return text_blob(
        connection.get("label"),
        connection.get("interface"),
        connection.get("kind"),
        connection.get("primary_kind"),
        connection.get("wire_kind"),
        connection.get("wire"),
        connection.get("description"),
        connection.get("from_interface"),
        connection.get("to_interface"),
        connection.get("compatibility_status"),
        connection.get("reason"),
        " ".join(str(item) for item in as_list(connection.get("assumptions"))),
        connection.get("from_pin"),
        connection.get("to_pin"),
    )


def connection_has_power_and_data_terms(connection):
    explicit_kind = str(connection.get("wire_kind") or "").strip().lower()
    primary_kind = str(connection.get("kind") or connection.get("primary_kind") or "").strip().lower()

    # If the connection is already explicitly typed, do not guess from text.
    # Text often mentions "control", "signal", "ground", or "power" in descriptions
    # even when the actual edge is correctly separated.
    if explicit_kind in {"power", "data", "signal", "mechanical"}:
        return False

    if primary_kind in {"resource", "data", "signal", "control", "mechanical"}:
        return False

    text = connection_text(connection)

    # Use word-boundary matching. The old substring logic treated words like
    # "flight controller" as containing "control", and "low-current signal" as
    # containing power current. That caused false merged-edge warnings.
    has_power_terms = bool(re.search(
        r"\b(power|battery|vbat|vin|vout|5v|3\.3v|12v|24v|gnd|ground|phase|supply|rail|high[- ]current)\b",
        text,
        flags=re.IGNORECASE,
    ))

    has_data_terms = bool(re.search(
        r"\b(signal|data|control|pwm|gpio|i2c|spi|uart|usb|can|enable|direction|step|tx|rx|sda|scl|mosi|miso|sck|dshot|sbus)\b",
        text,
        flags=re.IGNORECASE,
    ))

    if explicit_kind == "power":
        return has_data_terms and bool(re.search(r"\b(signal|data|pwm|gpio|i2c|spi|uart|can|dshot|sbus)\b", text, flags=re.IGNORECASE))

    if explicit_kind == "data":
        data_role = str(connection.get("connection_type") or "").lower()
        # Signal/control/audio/data cables often carry a ground reference. Ground alone
        # should not make them look like merged power edges; only real supply/phase terms should.
        if data_role in {"signal_control", "analog_audio", "digital_audio", "sensor_data", "communication"} or bool(re.search(r"\b(signal|audio|data|input|control|uart|i2c|spi|can|usb|rx|tx)\b", text, flags=re.IGNORECASE)):
            return has_power_terms and bool(re.search(r"\b(vbat|vin|vout|5v|3\.3v|12v|24v|phase)\b", text, flags=re.IGNORECASE))
        return has_power_terms and bool(re.search(r"\b(vbat|vin|vout|5v|3\.3v|12v|24v|gnd|ground|phase)\b", text, flags=re.IGNORECASE))

    if explicit_kind == "mechanical":
        return False

    return has_power_terms and has_data_terms

def supports_lipo_series(text, source_series):
    text = str(text or "").lower()
    if not source_series:
        return False

    # Matches "2-6S", "2S-6S", "2 to 6S", "2–6s"
    for match in re.finditer(r"\b(\d+)\s*s?\s*(?:-|–|to)\s*(\d+)\s*s\b", text, flags=re.IGNORECASE):
        try:
            low = int(match.group(1))
            high = int(match.group(2))
        except Exception:
            continue
        if low <= int(source_series) <= high:
            return True

    # Matches exact "4S"
    return bool(re.search(rf"\b{int(source_series)}\s*s\b", text, flags=re.IGNORECASE))


def communication_role_name_conflicts_with_structured_use(item, role_word):
    text = str(item.get("text") or "").lower()
    # VTX/video transmitters and user-owned radio/goggles are valid communication roles.
    # Do not confuse "video transmitter" with "pilot controller transmitter".
    if has_any(text, [
        "vtx",
        "video transmitter",
        "fpv video",
        "5.8ghz",
        "goggles",
        "external",
        "user-owned",
        "user owned",
        "radio transmitter",
        "transmitter and fpv goggles",
    ]):
        return False
    role_word = str(role_word or "").lower()
    if role_word not in text:
        return False

    specs = item.get("normalized_specs") or normalized_specs_from_text(text)
    communication = specs.get("communication") if isinstance(specs, dict) else {}
    structured_role = str((communication or {}).get("communication_role") or "unknown")

    # Names alone are not enough to declare a mismatch. Only explicit structured
    # communication roles can make receiver/transmitter wording contradictory.
    if role_word == "receiver":
        return structured_role in {"external_controller", "output_transmitter"}
    if role_word == "transmitter":
        return structured_role == "onboard_receiver"
    return False


def item_input_voltage_spec(item):
    specs = item.get("normalized_specs") or {}
    return ((specs.get("power") or {}).get("input_voltage") or {})


def item_structured_input_supports_series(item, source_series):
    if not source_series:
        return None
    input_voltage = item_input_voltage_spec(item)
    if not input_voltage:
        return None
    lipo_min = input_voltage.get("lipo_s_min")
    lipo_max = input_voltage.get("lipo_s_max")
    if lipo_min and lipo_max:
        return int(lipo_min) <= int(source_series) <= int(lipo_max)
    max_v = input_voltage.get("max_v")
    if max_v:
        expected = expected_lipo_voltage(source_series)
        return bool(expected and float(max_v) >= expected["full"] - 0.5)
    return None


def item_has_only_non_input_voltage(item):
    input_voltage = item_input_voltage_spec(item)
    has_input = any(input_voltage.get(key) is not None for key in ["min_v", "nominal_v", "max_v", "lipo_s_min", "lipo_s_max"])
    if has_input:
        return False
    specs = item.get("normalized_specs") or {}
    power = specs.get("power") or {}
    return bool(power.get("output_voltage") or (specs.get("signal") or {}).get("logic_voltage_v"))


def item_has_no_input_voltage_context(item):
    ratings = as_list((item.get("specs") or {}).get("voltage_ratings"))
    if not ratings:
        return False
    return not any(
        rating.get("role") == "input" or rating.get("lipo_s_min") or rating.get("lipo_s_max")
        for rating in ratings
        if isinstance(rating, dict)
    )

protection_terms = [
    "fuse",
    "fused",
    "switch",
    "breaker",
    "protection",
    "overcurrent",
    "reverse polarity",
    "smoke stopper",
    "smokestopper",
    "current-limited",
    "current limited",
    "bench test limiter",
    "inline fuse",
    "xt60 smoke stopper",
]

def awg_from_text(text):
    match = re.search(r"\b(\d{1,2})\s*AWG\b", str(text or ""), flags=re.IGNORECASE)
    if not match:
        return None

    try:
        return int(match.group(1))
    except ValueError:
        return None


def wire_mm2_from_text(text):
    match = re.search(r"\b(\d+(?:\.\d+)?)\s*mm\s*(?:\^2|2|²)\b", str(text or ""), flags=re.IGNORECASE)
    if not match:
        return None

    try:
        return float(match.group(1))
    except ValueError:
        return None


def connection_is_high_current_power_path(connection):
    if not connection_is_power(connection):
        return False

    text = connection_text(connection)

    # Prefer the actual endpoint/net identity over explanatory prose. A valid
    # low-current branch such as FC 5V -> VTX VIN may mention an alternative
    # VBAT wiring option in its description/assumptions; that should not turn
    # the selected 5V branch into a battery/ESC/motor path.
    identity_text = text_blob(
        connection.get("id"),
        connection.get("label"),
        connection.get("net_name"),
        connection.get("wire_label"),
        connection.get("interface"),
        connection.get("from_pin"),
        connection.get("to_pin"),
        connection.get("from_interface_id"),
        connection.get("to_interface_id"),
    )

    if connection_is_ground_only_power_edge(connection):
        return False

    strong_high_current_terms = [
        "battery", "lipo", "xt60", "vbat", "bat_raw", "bat+",
        "esc vin", "esc_vin", "main power", "main rail", "pdb",
        "motor phase", "motor phases", "phase wire", "phase wires",
        "4s", "6s", "high-current", "high current",
    ]

    if has_any(identity_text, strong_high_current_terms):
        return True

    if has_any(identity_text, ["3.3v", "3v3", "5v", "5 v"]):
        return False

    return has_any(text, strong_high_current_terms)


def validate_connection_wire_gauge_warnings(architecture, high_current_system=False):
    if not high_current_system:
        return []

    warnings = []

    for connection in architecture.get("connections", []):
        if not connection_is_high_current_power_path(connection):
            continue

        text = connection_text(connection)
        awg = awg_from_text(text)
        wire_mm2 = wire_mm2_from_text(text)

        if awg is not None and awg >= 22:
            warnings.append(
                f"Wire gauge mismatch: {connection.get('label') or connection.get('id')} uses {awg}AWG on a high-current power path. Use thicker stranded wire for battery/ESC/motor power."
            )

        if wire_mm2 is not None and wire_mm2 <= 0.2:
            warnings.append(
                f"Wire cross-section mismatch: {connection.get('label') or connection.get('id')} uses {wire_mm2}mm² on a high-current power path. Use thicker stranded wire for battery/ESC/motor power."
            )

        if (
            re.search(r"\bsolid[- ]core\b", text, flags=re.IGNORECASE)
            and not has_any(text, ["stranded", "silicone"])
        ):
            warnings.append(
                f"Wire type mismatch: {connection.get('label') or connection.get('id')} uses solid-core wording on a high-current/vibration path. Use stranded silicone wire."
            )

    return warnings

def validate_generic_compatibility(architecture):
    warnings = []
    items = collect_design_items(architecture)

    structures = items_of_kind(items, "mechanical_structure")
    actuators = items_of_kind(items, "actuator")
    mechanical_loads = items_of_kind(items, "mechanical_load")
    drivers = items_of_kind(items, "driver")
    power_sources = items_of_kind(items, "power_source", "external_power_source")
    regulators = items_of_kind(items, "regulator")
    power_distribution = [
        item
        for item in items_of_kind(items, "power_distribution")
        if not is_temporary_support_text(item.get("text"))
    ]
    controllers = items_of_kind(items, "controller")
    computers = items_of_kind(items, "computer")
    communications = items_of_kind(items, "communication")
    sensors = items_of_kind(items, "sensor")
    support_items = items_of_kind(items, "support")
    passives = items_of_kind(items, "passive")
    external_tools = items_of_kind(items, "external_tool")

    frame_mm = first_spec(structures, "frame_mm")
    motor_diameter = first_spec(actuators, "motor_stator_diameter_mm")
    motor_kv = first_spec(actuators, "kv")
    load_inches = first_spec(mechanical_loads, "prop_inches")
    load_mm = first_spec(mechanical_loads, "prop_mm")

    all_text = " ".join(item["text"] for item in items)

    for item in items:
        warnings.extend(role_claim_conflicts_with_category(item))

    if frame_mm and motor_diameter:
        if frame_mm >= 350 and motor_diameter <= 18:
            warnings.append(
                "Physical size mismatch: the selected mechanical structure is large, but the actuator/motor class is very small. Choose a smaller structure or a larger actuator."
            )

    if motor_diameter and load_inches:
        if motor_diameter <= 18 and load_inches >= 10:
            warnings.append(
                "Actuator/load mismatch: the selected actuator/motor class is too small for the selected rotating load size. This could overheat or fail."
            )

    if motor_kv and load_inches:
        if motor_kv >= 1800 and load_inches >= 8:
            warnings.append(
                "Actuator/load mismatch: high-KV motors are usually paired with smaller rotating loads. Verify motor KV, load size, current draw, and voltage."
            )

        if motor_kv >= 1400 and load_inches >= 10:
            warnings.append(
                "Critical actuator/load mismatch: a high-KV motor is being paired with a large rotating load. Do not approve until real manufacturer current/load data confirms the combination is safe."
            )

        if motor_kv <= 1000 and load_inches <= 5:
            warnings.append(
                "Actuator/load mismatch: low-KV motors are usually paired with larger rotating loads. Verify the motor/load combination."
            )

        if motor_kv <= 500 and load_inches <= 12:
            warnings.append(
                "Actuator/load mismatch: very low-KV motors usually need much larger rotating loads or a different power system. Verify motor KV, load size, and voltage."
            )

    if frame_mm and load_mm:
        if frame_mm >= 150 and load_mm <= 30:
            warnings.append(
                "Physical size mismatch: the rotating load size appears tiny compared with the structure/chassis size. Check whether the unit should be inches instead of millimeters."
            )

    # Universal hard validation rules that are too important to leave to the LLM.
    for item in power_distribution:
        text = item["text"]

        # Fuses, breakers, PTCs, switches, and protection modules are allowed
        # on any already-created rail, including regulated 5V.
        if text_has_live_power_protection(text) or has_any(text, [
            "fuse", "polyfuse", "ptc", "breaker", "switch",
            "overcurrent", "current limiter", "current-limited",
            "protected 5v", "fused 5v", "5v fused", "inline protection",
        ]):
            continue

        is_raw_distribution = has_any(text, [
            "raw", "battery rail", "source rail", "vbat", "main rail",
            "pdb", "power distribution", "distribution block", "bus bar",
        ])

        creates_or_carries_regulated_rail = has_any(text, [
            "regulator", "buck", "boost", "bec", "converter", "regulated",
            "logic distribution", "5v distribution", "regulated 5v",
            "5v output", "5v rail",
        ])

        if "5v" in text and is_raw_distribution and not creates_or_carries_regulated_rail:
            warnings.append(
                "Power distribution rail error: a raw distribution block normally carries the upstream source rail. "
                "Do not label raw battery/source distribution as 5V unless a regulator/converter creates that rail."
            )

    for item in drivers:
        series_values = item["specs"].get("battery_series_values") or []
        input_voltage = item_input_voltage_spec(item)
        if input_voltage.get("lipo_s_min") and input_voltage.get("lipo_s_max"):
            continue
        voltage_values = [
            value for value in [
                input_voltage.get("min_v"),
                input_voltage.get("nominal_v"),
                input_voltage.get("max_v"),
            ]
            if value is not None
        ]

        if len(series_values) >= 2 and lipo_series_voltage_range_conflicts(series_values, voltage_values):
            warnings.append(
                f"Driver voltage specification conflict: {item['name'] or item['id']} lists source cell counts {series_values} but voltage values {voltage_values}. Cell-count labels must match the actual voltage range."
            )

    for item in actuators:
        text = item["text"]
        # Raw actuators should not inherit driver/module capabilities. Servos and smart actuator modules are exceptions.
        if has_any(text, ["firmware", "digital control input", "i2c input", "spi input", "uart input"]) and not has_any(text, ["servo", "smart actuator", "module", "integrated driver"]):
            warnings.append(
                "Actuator role error: raw actuators should not be described as having driver firmware or digital control interfaces. Put those features on the driver/controller/module."
            )

        if has_any(text, ["5v logic input", "logic input", "pwm input", "control input"]) and has_any(text, ["brushless", "dc motor", "bare motor", "raw motor"]):
            warnings.append(
                "Actuator role error: a bare motor/actuator does not have a logic input; the driver receives the control signal and powers the actuator."
            )

    for item in mechanical_loads:
        text = item["text"]
        if item["quantity"] >= 2 and (has_cw_direction(text) or has_ccw_direction(text)) and not has_explicit_cw_ccw_pair(text):
            warnings.append(
                "Directional part error: paired rotating systems need complementary directions/orientations, such as matched CW and CCW parts, not all one direction."
            )

        if has_prop_direction_contradiction(text) and not has_explicit_cw_ccw_pair(text):
            warnings.append(
                "Directional wording error: direction-specific mechanical parts must match the actual rotation/orientation they are made for."
            )

    # Structure/chassis clearance vs rotating load diameter.
    load_diameter_mm = prop_diameter_mm_from_specs({
        "prop_inches": load_inches,
        "prop_mm": load_mm,
    })

    if frame_mm and load_diameter_mm:
        if load_diameter_mm > frame_mm * 0.75:
            warnings.append(
                "Physical clearance mismatch: the rotating load diameter is too large for the selected structure/chassis size."
            )

        if frame_mm >= 350 and load_diameter_mm < frame_mm * 0.35:
            warnings.append(
                "Physical size mismatch: the rotating load diameter is far too small for the selected structure/chassis size."
            )

    if load_inches and load_inches >= 10 and not frame_mm:
        warnings.append(
            "Structure/chassis size missing: large rotating loads require an explicit structure or clearance size before the design can be considered build-ready."
        )

    total_mechanical_loads = sum(item["quantity"] for item in mechanical_loads)
    if total_mechanical_loads >= 4 and not has_any(
        all_text,
        ["cw", "ccw", "clockwise", "counterclockwise", "counter-clockwise", "left", "right", "mirrored", "opposite direction"],
    ):
        warnings.append(
            "Directional parts missing: multi-rotating or mirrored mechanical systems need direction/orientation-specific parts when the geometry requires it."
        )

    for item in power_sources:
        series_values = item["specs"].get("battery_series_values") or []

        if len(series_values) > 1:
            warnings.append(
                f"Power source specification contradiction: {item['name'] or item['id']} lists multiple battery cell counts "
                f"{series_values}. Pick one source cell count and propagate that voltage through the design."
            )

    source_series = first_spec(power_sources, "battery_s")

    if source_series:
        for item in power_sources:
            voltage_values = item["specs"].get("voltage_values") or []
            item_series_values = item["specs"].get("battery_series_values") or []
            item_series = item_series_values[0] if len(item_series_values) == 1 else source_series
            expected = expected_lipo_voltage(item_series)

            if voltage_values_look_wrong_for_series(voltage_values, item_series):
                warnings.append(
                    f"Voltage mismatch: a {int(item_series)}S battery source should be about "
                    f"{expected['nominal']:.1f}V nominal and {expected['full']:.1f}V fully charged, "
                    "but this item lists incompatible voltage values."
                )

        expected = expected_lipo_voltage(source_series)
        for item in drivers + actuators + power_distribution:
            voltage_values = item["specs"].get("voltage_values") or []
            structured_support = item_structured_input_supports_series(item, source_series)

            if structured_support is False:
                warnings.append(
                    f"Voltage rating mismatch: the selected source is {int(source_series)}S, "
                    f"but {item['name'] or item['id']} has a structured input-voltage limit below the source full-charge voltage."
                )
                continue

            if (
                voltage_values
                and structured_support is not True
                and not item_has_only_non_input_voltage(item)
                and not item_has_no_input_voltage_context(item)
                and max(voltage_values) < expected["nominal"] - 2
                and not supports_lipo_series(item["text"], source_series)
            ):
                warnings.append(
                    f"Voltage rating mismatch: the design uses a {int(source_series)}S source, "
                    f"but {item['name'] or item['id']} is labeled with a much lower voltage range."
                )

    source_mah = first_spec(power_sources, "battery_mah")
    source_current = battery_continuous_current_a(power_sources) or total_current_capacity(power_sources)

    # Do not treat every driver/actuator as drone-class high current. A small speaker, buzzer,
    # lamp, relay coil, or other low-power output still needs ratings, but it should not trigger
    # battery C-rating / high-current harness rules unless the text actually implies that class.
    driver_current = total_current_capacity(drivers)
    actuator_current = total_current_capacity(actuators)
    distribution_current = max_current_capacity(power_distribution, current_role="raw_distribution")
    vehicle_environment = is_vehicle_environment_context(all_text)
    high_current_system = (
        is_high_current_or_moving_context(all_text)
        or (source_current is not None and source_current >= 5)
        or (driver_current is not None and driver_current >= 5)
        or (actuator_current is not None and actuator_current >= 5)
        or (distribution_current is not None and distribution_current >= 5)
    )

    if high_current_system and power_sources and source_current is None:
        warnings.append(
            "Power source sizing incomplete: high-current or moving builds need battery/source continuous current capability, such as C-rating, max current, or supply amperage, before they are ready to build."
        )

    if load_inches and load_inches >= 8 and source_mah and source_mah <= 1500:
        warnings.append(
            "Energy source capacity likely undersized: a small 1300mAh-class pack may be too small for a large rotating-load build. Verify load current and runtime against real test/load data."
        )

    if load_inches and load_inches >= 8 and source_series and source_mah is None:
        warnings.append(
            "Energy source sizing incomplete: large rotating-load systems need selected capacity and current capability based on actuator/load current draw before the build is ready."
        )

    rating_terms = [
        "max load current", "load current", "max actuator current", "motor max current",
        "stall current", "current draw", "datasheet current", "bench tested", "verified current",
        "continuous current", "max current", "rated current", "a continuous",
        "output power", "rated power", "watt", "watts", " w", "ohm", "ω", "impedance",
        "supply current", "output current", "load rating", "driver rating"
    ]
    if drivers and actuators and not has_any(all_text, rating_terms):
        warnings.append(
            "Driver/load rating incomplete: confirm the selected driver output rating matches the load voltage/current/power/impedance before marking the draft validated."
        )

    if (drivers or actuators) and not has_any(all_text, rating_terms):
        warnings.append(
            "Output rating incomplete: actuator/load systems need source rating, driver output rating, and load rating before they can be marked validated."
        )

    if (
        (high_current_system or vehicle_environment)
        and power_sources
        and (drivers or actuators or regulators)
        and not has_any(all_text, protection_terms)
    ):
        warnings.append(
            "Protection missing: high-current, moving, hot, stored-energy, or mains-powered systems should include appropriate switching, fuse/breaker/overcurrent protection, or reverse-polarity protection when relevant."
        )

    if (
        (
            is_high_current_or_moving_context(all_text)
            or vehicle_environment
        )
        and not has_any(all_text, [
            "mount",
            "standoff",
            "bracket",
            "strain relief",
            "enclosure",
            "zip tie",
            "heat shrink",
        ])
    ):
        warnings.append(
            "Mechanical/support detail incomplete: moving, vibrating, outdoor, or high-current builds need mounting, strain relief, insulation, and enclosure/support details."
        )

    if re.search(r"\b[23468]\s*[x×]\s+[^.;,\n]{0,50}\b(cw|clockwise)\b", all_text) and not re.search(
        r"\b(ccw|counterclockwise|counter-clockwise)\b", all_text
    ):
        warnings.append(
            "Directional quantity mismatch: this design lists multiple one-direction rotating parts but does not include the mirrored direction parts."
        )

    # Chargers/programmers/tools should not be wired as live system modules.
    kind_map = component_kind_by_id(architecture)

    for connection in architecture.get("connections", []):
        if connection_touches_kind(connection, kind_map, "external_tool"):
            warnings.append(
                "Tool placement error: chargers, programmers, debug tools, fixtures, and test instruments should not be live system components or part of the operating power/data flow."
            )

    by_component_id = component_by_id(architecture)
    for connection in architecture.get("connections", []):
        if not connection_is_power(connection):
            continue
        from_component = by_component_id.get(connection.get("from")) or {}
        to_component = by_component_id.get(connection.get("to")) or {}
        candidates = [
            (from_component, to_component),
            (to_component, from_component),
        ]
        for driver_component, load_component in candidates:
            if component_kind(driver_component) != "driver" or component_kind(load_component) not in {"actuator", "mechanical_load"}:
                continue
            driver_text = component_text(driver_component)
            load_text = component_text(load_component)
            edge_text = connection_text(connection)
            if not has_any(text_blob(driver_text, edge_text), ["pwm", "pulse-width", "pulse width"]):
                continue
            if has_any(load_text, [
                "pwm compatible", "pwm-compatible", "pwm input", "pwm rated",
                "rated for pwm", "supports pwm", "4-wire", "4 wire",
                "logic control input", "speed control input",
            ]):
                continue
            warnings.append(
                "Load PWM tolerance unverified: a PWM-capable driver does not prove the connected load is safe for PWM switching. Verify the load datasheet or mark the load as PWM-compatible before treating that control mode as validated."
            )
            break

    for item in items:
        text = item["text"]
        awg = item["specs"].get("wire_awg")
        wire_mm2 = item["specs"].get("wire_mm2")

        if "breadboard" in text and high_current_system and not is_bench_or_tool_context(all_text):
            warnings.append(
                "Build method warning: breadboards are only for bench prototypes. They are not suitable for vibration, moving, wearable, outdoor, or high-current final builds; use soldered wiring, connectors, perfboard, PCB, or a proper harness."
            )

    warnings.extend(validate_connection_wire_gauge_warnings(architecture, high_current_system))

    if source_series:
        expected = expected_lipo_voltage(source_series)
        source_full_voltage = expected["full"] if expected else None

        for item in passives:
            text = item["text"]
            voltage_values = item["specs"].get("voltage_values") or []

            if "capacitor" in text and source_full_voltage and voltage_values:
                lowest_rating = min(voltage_values)
                if lowest_rating < source_full_voltage and not is_low_voltage_logic_context(text):
                    warnings.append(
                        f"Passive voltage rating unsafe: a {int(source_series)}S battery reaches about {source_full_voltage:.1f}V fully charged, so low-voltage capacitors must not be placed on the main source/distribution/actuator rail. Use capacitors rated above the full-charge/source voltage."
                    )

            if "capacitor" in text and has_any(text, ["battery", "source", "distribution", "main power", "power rail", "driver"]):
                if not has_any(text, ["470uf", "470µf", "1000uf", "1000µf", "low-esr", "low esr", "25v", "35v"]):
                    warnings.append(
                        "Power filtering capacitor mismatch: high-current source/distribution/driver rails usually need an appropriately sized low-ESR bulk capacitor with voltage rating above the source full-charge voltage, plus local logic decoupling near modules."
                    )

            if "resistor" in text and has_any(text, ["pullup", "pull-up", "i2c"]):
                if re.search(r"\b220\s*(?:ohm|Ω|r)\b", text) or re.search(r"\b220\b", text):
                    warnings.append(
                        "I2C pullup resistor mismatch: 220Ω is too low for normal I2C pullups. Use roughly 2.2kΩ-10kΩ unless a datasheet gives a specific reason."
                    )

    if has_any(all_text, ["i2c", "pullup", "pull-up"]) and re.search(r"\b220\s*(?:ohm|Ω|r)\b", all_text):
        warnings.append(
            "Pullup resistor mismatch: 220Ω is not a normal I2C pullup value; use about 2.2kΩ-10kΩ unless specifically justified."
        )

    cw_present = has_cw_direction(all_text)
    ccw_present = has_ccw_direction(all_text)

    if (cw_present or ccw_present) and not (cw_present and ccw_present):
        warnings.append(
            "Directional parts look incomplete: paired rotating systems usually need mirrored directions, such as CW and CCW parts."
        )

    if has_repeated_single_direction(all_text) and not (cw_present and ccw_present):
        warnings.append(
            "Directional quantity mismatch: this design lists multiple same-direction rotating parts but does not include the mirrored direction parts."
        )

    if source_current and driver_current and source_current < driver_current * 0.8:
        warnings.append(
            f"Power source current may be undersized: estimated source capability is about {source_current:.1f}A, while drivers are rated around {driver_current:.1f}A total."
        )

    if distribution_current and driver_current and distribution_current < driver_current * 0.8:
        warnings.append(
            f"Power distribution rating may be undersized: distribution path is rated around {distribution_current:.1f}A, while drivers total around {driver_current:.1f}A."
        )

    regulator_current = total_current_capacity(regulators, current_role="regulated_output") or total_current_capacity(regulators)
    logic_load_count = (
        len(controllers)
        + len(computers)
        + len(communications)
        + len(sensors)
    )

    if regulator_current and regulator_current < 3 and logic_load_count >= 2:
        warnings.append(
            "Regulated logic power may be undersized: use a higher-current regulator when powering multiple controllers, computers, communication modules, sensors, or logic boards."
        )

    for item in items:
        text = item["text"]

        if communication_role_name_conflicts_with_structured_use(item, "receiver"):
            warnings.append(
                "Role mismatch: this item is labeled like a receiver but appears to be a transmitter/controller. Separate transmitter/control input and onboard receiver/communication module."
            )

        if communication_role_name_conflicts_with_structured_use(item, "transmitter"):
            warnings.append(
                "Role mismatch: this item is labeled like a transmitter but appears to be a receiver. Separate transmitter/control input and onboard receiver/communication module."
            )

        if "voltage divider" in text and ("0.1 ohm" in text or "0.1Ω" in text):
            warnings.append(
                "Passive component mismatch: 0.1Ω is typically a shunt/current-sense value, not a normal voltage-divider resistor value."
            )

        if "with driver" in text:
            if drivers:
                warnings.append(
                    "BOM duplication risk: one item says it includes the actuator driver, but a separate driver is also listed. Make the kit/standalone choice explicit."
                )

    return list(dict.fromkeys(warnings))


GENERIC_INTERFACE_DIRECTIONS = {"input", "output", "bidirectional", "structural", "dependency", "unknown"}
GENERIC_INTERFACE_KINDS = {
    "resource", "signal", "control", "data", "material", "mechanical", "spatial",
    "dependency", "human_interaction", "software_api", "lifecycle", "safety", "unknown",
}
GENERIC_CONNECTION_KINDS = set(GENERIC_INTERFACE_KINDS)
GENERIC_COMPATIBILITY_STATUSES = {"compatible", "incompatible", "uncertain", "unverified"}
GENERIC_INTERFACE_ROLES = {
    "source_input", "regulated_output", "load_output", "switched_return",
    "control_input", "ground_reference", "sense_output", "unknown",
}
GENERIC_UNCERTAINTY_TERMS = [
    "unknown", "tbd", "to be determined", "depends", "maybe", "probably", "likely",
    "verify", "check", "confirm", "not sure", "datasheet", "missing", "uncertain",
    "estimate", "roughly", "approx", "approximately", "unverified",
]
POWER_INTERFACE_HINTS = [
    "power", "supply", "5v", "3.3v", "12v", "24v", "vin", "vbat", "vout",
    "vcc", "vdd", "vbus", "gnd", "ground", "battery", "rail", "phase lead",
    "phase output", "motor phase", "load output", "driver output",
    "speaker output", "speaker terminals",
]
INFORMATION_INTERFACE_HINTS = [
    "i2c", "spi", "uart", "usb data", "can", "ethernet", "serial", "data",
    "rx", "tx", "audio", "analog", "signal", "line-level", "line level",
    "pwm", "gpio", "control", "enable", "direction", "dshot", "sbus",
]


def normalize_quantity_value(value, default=1):
    try:
        quantity = int(value)
    except Exception:
        quantity = default
    return max(quantity, 1)


def normalize_nonnegative_quantity(value, default=0):
    try:
        quantity = int(value)
    except Exception:
        quantity = default
    return max(quantity, 0)


def question_text(question):
    if isinstance(question, dict):
        return str(question.get("question") or question.get("text") or question.get("label") or question.get("title") or "")
    return str(question or "")


def question_is_verification_question(question):
    text = normalize_short_text(question_text(question))
    return has_any(text, [
        "confirm",
        "verify",
        "datasheet",
        "current capability",
        "steady-state",
        "steady state",
        "stall",
        "inrush",
        "charger can supply",
        "external usb-c pd charger",
        "supply 12v",
        "rds(on)",
        "vgs",
        "do you want pwm",
        "pwm speed",
        "simple on/off",
        "on/off control",
    ])


def classify_question(question):
    if isinstance(question, dict):
        raw = str(
            question.get("question_type")
            or question.get("type")
            or question.get("category")
            or question.get("blocking")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")

        if raw in {
            "required_blocking_question", "optional_preference_question",
            "configuration_question", "post_build_question",
        }:
            # Even if the model marked a verification question as blocking,
            # downgrade it unless it is truly an architecture choice.
            if raw == "required_blocking_question" and question_is_verification_question(question):
                return "configuration_question"
            return raw

        if raw in {"required", "blocking", "true"}:
            if question_is_verification_question(question):
                return "configuration_question"
            return "required_blocking_question"

        if raw in {"optional", "preference"}:
            return "optional_preference_question"

        if raw in {"configuration", "config"}:
            return "configuration_question"

        if raw in {"post_build", "followup", "follow_up"}:
            return "post_build_question"

    text = normalize_short_text(question_text(question))

    if question_is_verification_question(question):
        return "configuration_question"

    if has_any(text, [
        "setup instructions", "tutorial", "walkthrough", "documentation",
        "after build", "post-build", "post build", "calibration guide",
    ]):
        return "post_build_question"

    if has_any(text, [
        "prefer", "preference", "ecosystem", "brand", "color", "style",
        "mounting style", "do you want", "would you like",
    ]):
        return "optional_preference_question"

    if has_any(text, [
        "wifi", "wi-fi", "credentials", "threshold", "sample rate",
        "address", "pin mapping", "firmware option", "configuration",
        "pwm", "gpio", "frequency",
    ]):
        return "configuration_question"

    if has_any(text, [
        "required before", "cannot proceed", "can't proceed", "unsafe without",
        "must choose", "must provide", "which exact architecture", "required choice",
        "mutually exclusive", "ac or dc", "battery or wall", "12v or 24v",
        "blocking", "unknown safety", "missing critical",
    ]):
        return "required_blocking_question"

    # Default should not block. The backend should choose safe defaults.
    return "configuration_question"


def normalize_question_entry(question):
    q_type = classify_question(question)
    if isinstance(question, dict):
        normalized = {str(key): question[key] for key in question}
        normalized.setdefault("question", question_text(question))
    else:
        normalized = {"question": question_text(question)}
    normalized["question_type"] = q_type
    normalized["blocks_buildability"] = q_type == "required_blocking_question"
    return normalized


def normalize_confidence(value, default=0.72):
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        confidence = default
    if confidence > 1:
        confidence = confidence / 100.0
    return max(0.0, min(confidence, 1.0))


def normalize_interface_kind(value, fallback_text=""):
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    text = text_blob(value, fallback_text)
    value_text = text_blob(value)
    aliases = {
        "power": "resource",
        "power_source": "resource",
        "supply": "resource",
        "voltage": "resource",
        "current": "resource",
        "power_input": "resource",
        "power_output": "resource",
        "i2c_data": "data",
        "spi_data": "data",
        "uart_data": "data",
        "usb_data": "data",
        "can_data": "data",
        "data_input": "data",
        "data_output": "data",
        "analog_audio": "signal",
        "audio_input": "signal",
        "audio_output": "signal",
        "signal_input": "signal",
        "signal_output": "signal",
        "control_input": "control",
        "control_output": "control",
        "signal": "signal",
        "analog": "signal",
        "audio": "signal",
        "control": "control",
        "pwm": "control",
        "gpio": "control",
        "data": "data",
        "i2c": "data",
        "spi": "data",
        "uart": "data",
        "usb": "data",
        "csi": "data",
        "mipi_csi": "data",
        "camera_serial_interface": "data",
        "can": "data",
        "mechanical": "mechanical",
        "mount": "mechanical",
        "spatial": "spatial",
        "dependency": "dependency",
        "human": "human_interaction",
        "human_interaction": "human_interaction",
        "software": "software_api",
        "software_api": "software_api",
        "api": "software_api",
        "lifecycle": "lifecycle",
        "safety": "safety",
        "material": "material",
        "unknown": "unknown",
    }
    if raw in aliases:
        return aliases[raw]
    if raw in GENERIC_INTERFACE_KINDS:
        return raw

    # Audio input/output terminal names often contain + or - but are signals,
    # not DC rails.  Resolve them before generic voltage/polarity inference.
    if re.search(
        r"(?:^|\b)(?:a|in|input|audio in|line in|spk|speaker|out|output)\s*[+-](?=\s|$)",
        value_text,
        flags=re.IGNORECASE,
    ) or re.search(
        r"\b(?:speaker|voice coil|bridge[- ]?tied|btl)\s+(?:positive|negative|output|terminal)",
        value_text,
        flags=re.IGNORECASE,
    ):
        return "signal"
    if has_any(value_text, [
        "rf", "wireless", "air link", "radio link", "antenna",
        "expresslrs", "elrs", "bluetooth", "zigbee", "lora",
    ]):
        return "data"
    if has_any(value_text, [
        "gimbal", "pilot control", "user control", "hand control",
        "push button", "button", "switches",
    ]):
        return "human_interaction"
    # Names such as "three-phase inputs" and "A/B/C" are electrical
    # motor terminals even when the component also has a shaft/mount.
    if re.search(
        r"\b(?:three[ -]?phase|motor[ _-]?phases?|phase[ _-]?(?:a|b|c)|"
        r"m[1-8][ _-]?(?:a|b|c)|a/b/c|u/v/w|winding terminals?)\b",
        value_text,
        flags=re.IGNORECASE,
    ):
        return "resource"

    value_has_power = has_any(value_text, POWER_INTERFACE_HINTS)
    value_has_information = has_any(value_text, INFORMATION_INTERFACE_HINTS)
    if value_has_power and not value_has_information:
        return "resource"
    if value_has_power and has_any(value_text, [
        "usb power", "vbus", "5v", "3.3v", "12v", "24v", "vin", "vbat",
        "vcc", "vdd", "gnd", "ground", "supply", "rail", "motor phase",
        "load output", "driver output", "speaker output", "speaker terminals",
    ]):
        return "resource"
    if has_any(value_text, ["i2c", "spi", "uart", "usb", "csi", "mipi", "camera serial interface", "camera ribbon", "can", "ethernet", "serial", "data", "rx", "tx"]):
        return "data"
    if has_any(value_text, ["audio", "analog", "signal", "line-level", "line level"]):
        return "signal"
    if has_any(value_text, ["pwm", "gpio", "control", "enable", "direction", "dshot", "sbus"]):
        return "control"
    if has_any(value_text, ["mount", "bracket", "shaft", "gear", "belt", "wheel", "blade", "frame", "enclosure", "mechanical"]):
        return "mechanical"
    if has_any(value_text, ["5v", "3.3v", "12v", "24v", "vin", "vbat", "vcc", "vdd", "gnd", "ground", "battery", "supply", "rail", "current", "power", "vbus", "motor phase", "load output", "driver output", "speaker output", "speaker terminals"]):
        return "resource"
    if has_any(text, ["mount", "bracket", "shaft", "gear", "belt", "wheel", "blade", "frame", "enclosure", "mechanical"]):
        return "mechanical"
    if has_any(text, ["5v", "3.3v", "12v", "24v", "vin", "vbat", "gnd", "ground", "battery", "supply", "rail", "current", "power", "vbus", "motor phase", "load output", "driver output", "speaker output", "speaker terminals"]):
        return "resource"
    if has_any(text, ["pwm", "gpio", "control", "enable", "direction", "dshot", "sbus"]):
        return "control"
    if has_any(text, ["i2c", "spi", "uart", "usb", "csi", "mipi", "camera serial interface", "camera ribbon", "can", "ethernet", "serial", "data", "rx", "tx"]):
        return "data"
    if has_any(text, ["audio", "analog", "signal", "line-level", "line level"]):
        return "signal"
    if has_any(text, ["user", "button", "switch", "hand", "human"]):
        return "human_interaction"
    if has_any(text, ["depends", "requires", "dependency", "service"]):
        return "dependency"
    return "unknown"


def interface_kind_from_family(value):
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return {
        "power": "resource",
        "resource": "resource",
        "signal": "signal",
        "data": "data",
        "control": "control",
        "mechanical": "mechanical",
        "structural": "mechanical",
        "spatial": "spatial",
        "dependency": "dependency",
        "safety": "safety",
        "software": "software_api",
        "software_api": "software_api",
        "unknown": "unknown",
    }.get(raw, "")


def interface_family_label(kind):
    kind = str(kind or "unknown")
    if kind == "resource":
        return "power"
    if kind in {"signal", "data", "control", "mechanical", "spatial", "dependency", "safety"}:
        return kind
    if kind in {"software_api", "human_interaction"}:
        return "data"
    if kind == "material":
        return "dependency"
    if kind == "lifecycle":
        return "dependency"
    return "unknown"


def connection_family_label(kind):
    return interface_family_label(kind)


def normalize_interface_direction(value, kind="", component_kind_value=""):
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    text = normalize_short_text(value)
    aliases = {
        "in": "input",
        "out": "output",
        "source": "output",
        "sink": "input",
        "both": "bidirectional",
        "bi": "bidirectional",
        "bidirectional": "bidirectional",
        "structural": "structural",
        "physical": "structural",
        "dependency": "dependency",
        "unknown": "unknown",
    }
    if raw in aliases:
        return aliases[raw]
    if raw in GENERIC_INTERFACE_DIRECTIONS:
        return raw
    if kind in {"mechanical", "spatial"}:
        return "structural"
    if kind == "dependency":
        return "dependency"
    if kind == "resource":
        if has_any(text, ["output", "out", "vout", "source", "supply", "load output", "driver output", "speaker output", "phase output"]):
            return "output"
        if has_any(text, ["input", "in", "vin", "vbat", "vcc", "vdd"]):
            return "input"
        if component_kind_value in {"power_source", "external_power_source"}:
            return "output"
        if component_kind_value in {"power_distribution", "regulator", "connector"}:
            return "bidirectional"
        if component_kind_value == "driver" and has_any(text, [
            "harness", "connector", "bus", "stack cable", "stack harness",
        ]):
            return "bidirectional"
        if component_kind_value == "driver" and has_any(text, ["motor phase", "speaker terminals", "speaker output", "load output"]):
            return "output"
        if component_kind_value in {"driver", "actuator", "display", "sensor", "controller", "computer", "communication"}:
            return "input"
    if kind == "signal" and component_kind_value == "driver":
        if re.search(r"\b(?:spk|speaker|bridge[- ]?tied|btl|load)\b.*(?:output|[+-])|^(?:spk|speaker)\s*[+-]$", text):
            return "output"
        if re.search(r"\b(?:audio|analog|line)?\s*(?:input|in)\b|^(?:a|in)\s*[+-]$", text):
            return "input"
    if kind in {"signal", "data"} and component_kind_value == "sensor":
        return "output"
    if kind in {"signal", "data", "control"} and component_kind_value in {"controller", "computer", "communication", "connector"}:
        return "bidirectional"
    if kind in {"resource", "control", "signal", "data"} and component_kind_value in {"driver", "actuator", "display", "sensor"}:
        return "input"
    return "unknown"


def normalize_properties(value):
    if isinstance(value, dict):
        return {str(key): value[key] for key in value}
    if isinstance(value, list):
        result = {}
        for item in value:
            if isinstance(item, dict):
                for key, val in item.items():
                    result[str(key)] = val
            elif str(item or "").strip():
                result[clean_id(item, f"property_{len(result) + 1}")] = str(item)
        return result
    if str(value or "").strip():
        return {"text": str(value)}
    return {}


def normalize_constraint_list(value):
    constraints = []
    for item in as_list(value):
        if isinstance(item, dict):
            normalized = {str(key): item[key] for key in item}
            normalized.setdefault("dimension", str(item.get("dimension") or item.get("name") or "constraint"))
            constraints.append(normalized)
        elif str(item or "").strip():
            constraints.append({"dimension": "text", "value": str(item)})
    return constraints


def uncertainty_entries_from_text(text, field="text"):
    blob = normalize_short_text(text) if "normalize_short_text" in globals() else str(text or "").lower()
    if not blob or not has_any(blob, GENERIC_UNCERTAINTY_TERMS):
        return []
    return [{
        "id": clean_id(f"{field}_uncertainty", "uncertainty"),
        "field": field,
        "issue": "Generated text contains unresolved uncertainty or verification language.",
        "evidence": str(text or "")[:240],
    }]


def interface_properties_from_text(name, kind, direction):
    text = str(name or "")
    props = {}
    voltage_values = extract_voltage_values(text)
    if voltage_values and kind == "resource":
        props["voltage"] = f"{voltage_values[0]:g}V"
    protocols = extract_protocols_from_text(text)
    if protocols and kind in {"signal", "control", "data"}:
        props["protocol"] = protocols[0]
    if has_any(text.lower(), ["gnd", "ground"]):
        props["ground_reference"] = True
    return props


def infer_interface_role(name, kind, direction="", component_kind_value="", fallback_text=""):
    text = normalize_short_text(name)
    fallback = normalize_short_text(fallback_text)
    direction = str(direction or "")
    if kind == "resource":
        generic_power_name = text in {"power", "resource", "supply", "power interface"}
        groundish = has_any(text, [
            "ground", "gnd", "ground reference", "source ground",
            "negative return", "source return",
        ])
        mosfet_source_terminal = bool(re.search(
            r"\b(?:mosfet\s+source|source\s+(?:pin|terminal|lead|pad)|source/gnd)\b",
            text,
            flags=re.IGNORECASE,
        )) and component_kind_value == "driver"
        switched_return = has_any(text, [
            "switched return", "switched negative", "negative switched",
            "load return", "load negative", "low-side output", "low side output",
            "drain", "drain terminal", "drain pin",
        ])
        if groundish or mosfet_source_terminal:
            return "ground_reference"
        if switched_return:
            return "switched_return"
        loadish = has_any(text, [
            "motor phase", "phase output", "load output", "driver output",
            "speaker output", "speaker terminals", "out+/out-", "out+", "out-",
            "actuator output", "load positive", "load +", "positive output",
        ])
        if loadish and (component_kind_value == "driver" or direction == "output"):
            return "load_output"
        if loadish and component_kind_value in {"actuator", "mechanical_load"}:
            return "source_input"
        if has_any(text, [
            "regulated output", "regulator output", "bec output", "buck output",
            "5v output", "3.3v output", "logic rail", "vcc out", "vout",
            "regulated rail",
        ]):
            return "regulated_output"
        if has_any(text, [
            "input", "power input", "source input", "raw input", "battery input",
            "vin", "vbat", "vcc", "vdd", "supply input",
        ]):
            return "source_input"
        if component_kind_value == "regulator" and direction == "output":
            return "regulated_output"
        if component_kind_value == "driver" and direction == "output" and not has_any(fallback, ["mosfet source", "source terminal", "source pin"]):
            return "load_output"
        if not generic_power_name and component_kind_value in {"driver", "regulator", "controller", "computer", "sensor", "display", "communication"} and direction == "input":
            return "source_input"
        return "unknown"
    if kind in {"signal", "control", "data"}:
        if has_any(text, ["gate", "gate input", "gate drive", "enable", "pwm", "gpio", "control input"]):
            return "control_input"
        if has_any(text, ["sense", "feedback", "telemetry", "status output", "measurement output", "sensor output"]):
            return "sense_output"
        if component_kind_value == "sensor" and direction == "output":
            return "sense_output"
        if direction == "input" or has_any(text, ["control input", "signal input", "data input", "enable", "pwm input", "gpio input"]):
            return "control_input"
    return "unknown"


def desired_endpoint_interface_role(connection, endpoint, connection_kind):
    if connection_kind not in {"resource", "signal", "control", "data"}:
        return "unknown"
    text = connection_text(connection)
    if connection_kind == "resource":
        is_ground_only = bool(re.search(
            r"\b(common\s+ground|ground\s+reference|source\s+ground|ground\s+return|source\s+to\s+ground|mosfet\s+source)\b",
            text,
            flags=re.IGNORECASE,
        ))
        is_switched_return = has_any(text, [
            "switched return", "switched negative", "negative switched",
            "load return", "load negative", "low-side", "low side",
            "drain", "fan negative switched",
        ])
        is_load_output = has_any(text, [
            "load output", "driver output", "motor phase", "phase output",
            "speaker output", "actuator output", "output to load",
            "h-bridge terminal", "driver channel",
        ]) or _connection_is_hbridge_load_output(connection)
        is_regulated = has_any(text, [
            "regulated", "logic power", "logic rail", "5v", "3.3v",
            "vcc", "bec", "buck", "regulator output",
        ]) and not is_load_output
        if endpoint == "from":
            if is_ground_only:
                return "ground_reference"
            if is_switched_return:
                return "switched_return"
            if is_load_output:
                return "load_output"
            if is_regulated:
                return "regulated_output"
            return "unknown"
        if is_ground_only:
            return "ground_reference"
        return "source_input"
    text = connection_text(connection)
    if connection_kind == "control":
        return "control_input"
    if endpoint == "to" and connection_kind == "signal" and has_any(text, ["control", "input", "gpio", "enable", "analog", "audio", "line-level", "line level"]):
        return "control_input"
    if has_any(text, ["sense", "feedback", "telemetry", "sensor"]):
        return "sense_output"
    return "unknown"


def interface_role_compatible(interface, desired_role):
    desired_role = str(desired_role or "unknown")
    actual = str((interface or {}).get("interface_role") or "unknown")
    if desired_role == "unknown" or actual == "unknown":
        return True
    if desired_role == actual:
        return True
    if desired_role == "source_input":
        return actual in {"source_input", "control_input"}
    if desired_role == "control_input":
        return actual in {"control_input", "source_input"}
    return False


def interface_role_score(interface, desired_role):
    desired_role = str(desired_role or "unknown")
    actual = str((interface or {}).get("interface_role") or "unknown")
    if desired_role == "unknown":
        return 0
    if actual == desired_role:
        return 4
    if actual == "unknown":
        return 1
    if interface_role_compatible(interface, desired_role):
        return 1
    return -100



def _is_driver_motor_output_terminal(value):
    """Recognize explicit H-bridge/brushed-motor output terminals.

    These terminals carry a floating, switched motor waveform. They are not a
    logic rail, a fixed positive supply, or a ground return even when the
    parent driver also exposes 3.3 V control inputs and a 24 V motor supply.
    """
    text = str(value or "").strip()
    compact = re.sub(r"[^a-z0-9+-]+", "", text.lower())
    return bool(
        re.fullmatch(r"m[1-8][abc]", compact)
        or re.fullmatch(r"(?:a|b)o[12]", compact)
        or re.fullmatch(r"out(?:[1-8]|[ab])", compact)
        or re.fullmatch(r"(?:left|right|l|r)(?:motor)?[+-]", compact)
        or re.search(
            r"\b(?:h[ -]?bridge|motor|load|channel\s*[1-8])\b.*\b(?:terminal|output|out)\s*[ab12+-]?\b",
            text,
            flags=re.IGNORECASE,
        )
    )


def _is_motor_load_terminal(value, component_identity=""):
    """Recognize the two electrical terminals of a brushed motor/load."""
    identity = normalize_short_text(component_identity)
    if not has_any(identity, ["motor", "gearmotor", "brushed actuator", "dc actuator"]):
        return False
    text = str(value or "").strip()
    compact = re.sub(r"[^a-z0-9+-]+", "", text.lower())
    return bool(
        compact in {"m+", "m-", "motor+", "motor-", "a", "b", "terminala", "terminalb"}
        or re.fullmatch(r"(?:motor|load)?terminal[ab+-]", compact)
    )


def _connection_is_hbridge_load_output(connection):
    """Return True for one conductor of a driver-to-brushed-motor output pair."""
    source_pin = str(connection.get("from_pin") or connection.get("source_pin") or "")
    target_pin = str(connection.get("to_pin") or connection.get("target_pin") or "")
    blob = connection_text(connection)
    direct = _is_driver_motor_output_terminal(source_pin) and bool(
        re.fullmatch(r"(?:m|motor|load)?[+-]|[ab]", re.sub(r"[^a-z0-9+-]+", "", target_pin.lower()))
    )
    semantic = bool(re.search(
        r"\b(?:h[ -]?bridge|driver channel|motor output|brushed motor)\b",
        blob,
        flags=re.IGNORECASE,
    )) and not bool(re.search(r"\b(?:logic|gpio|pwm|dir|enable|uart|i2c|spi)\b", blob, flags=re.IGNORECASE))
    return direct or semantic


def _component_power_terminal_semantics(component, name):
    """Return exact physical power-terminal semantics for known power parts.

    Generic interface inference historically treated labels such as ``IN+``
    and ``OUT-`` as audio-style signal terminals.  That is appropriate on an
    amplifier, but catastrophic on regulators and power-distribution modules:
    ``OUT-`` could collapse onto ``OUT+`` and disappear from the schematic.

    This helper is intentionally component-aware and preserves the exact
    terminal label.  It does not infer a terminal on arbitrary components.
    """
    component_kind_value = component_kind(component)
    identity = normalize_short_text(" ".join([
        str(component.get("label") or ""),
        str(component.get("name") or ""),
        str(component.get("type") or ""),
        str(component.get("role") or ""),
        str(component.get("description") or ""),
    ]))
    power_component = bool(
        component_kind_value in {
            "power_source", "external_power_source", "power_distribution",
            "regulator", "driver", "connector",
        }
        or re.search(
            r"\b(?:battery|breaker|fuse|contactor|power distribution|"
            r"buck|boost|regulator|dc[- ]?dc|motor driver)\b",
            identity,
            flags=re.IGNORECASE,
        )
    )
    if not power_component:
        return None

    exact = _pin_identity(name)
    negative = {
        "-", "GND", "GROUND", "0V", "VSS", "RETURN", "RET", "COM", "COMMON",
        "B-", "BAT-", "BATT-", "VBAT-", "VIN-", "VOUT-", "IN-", "OUT-",
        "INPUT-", "OUTPUT-", "DC-", "PWR-", "POWER-", "SUPPLY-", "PACK-",
    }
    positive_inputs = {
        "IN+", "INPUT+", "VIN+", "VBAT+", "BAT+", "BATT+", "LINE", "B+",
        "DC+", "PWR+", "POWER+", "SUPPLY+", "SOURCE+", "POS_IN", "BAT_IN",
    }
    positive_outputs = {
        "OUT+", "OUTPUT+", "VOUT+", "LOAD", "LOAD+", "B+OUT", "SOURCE_OUT+",
        "BRANCH_1+", "BRANCH_2+", "MOTOR_OUT", "LOGIC_OUT", "POS_OUT",
    }

    if exact in negative:
        return {
            "kind": "resource",
            "direction": "passive",
            "interface_role": "ground_reference",
            "interface_kind": "ground",
            "current_role": "return",
            "pin": str(name),
            "physical_terminal": True,
        }
    if exact in positive_inputs:
        return {
            "kind": "resource",
            "direction": "input",
            "interface_role": "source_input",
            "interface_kind": "power_input",
            "current_role": "positive_input",
            "pin": str(name),
            "physical_terminal": True,
        }
    if exact in positive_outputs:
        role = "regulated_output" if component_kind_value == "regulator" else "load_output"
        return {
            "kind": "resource",
            "direction": "output",
            "interface_role": role,
            "interface_kind": "power_source",
            "current_role": "positive_output",
            "pin": str(name),
            "physical_terminal": True,
        }
    return None


def normalize_interface_entry(entry, component, index):
    component_id = component.get("id") or "component"
    component_kind_value = component_kind(component)
    if isinstance(entry, dict):
        name = str(entry.get("name") or entry.get("label") or entry.get("id") or f"interface_{index + 1}")
        family_kind = interface_kind_from_family(entry.get("family"))
        kind = normalize_interface_kind(entry.get("kind") or entry.get("type") or entry.get("category") or family_kind, name)
        direction = normalize_interface_direction(entry.get("direction") or name, kind, component_kind_value)
        confidence = normalize_confidence(entry.get("confidence"), 0.78)
        required_properties = normalize_properties(entry.get("required_properties") or entry.get("requires") or entry.get("required"))
        provided_properties = normalize_properties(entry.get("provided_properties") or entry.get("provides") or entry.get("provided"))
        constraints = normalize_constraint_list(entry.get("constraints"))
        supported_ranges = deepcopy(as_list(entry.get("supported_ranges") or entry.get("compatibility") or entry.get("range")))
        evidence = deepcopy(as_list(entry.get("evidence")))
        source_value = entry.get("source") or entry.get("evidence_source") or entry.get("source_of_truth") or ""
        source = str(source_value) if not isinstance(source_value, (dict, list, tuple)) else ""
        support_requirements = [str(item) for item in as_list(entry.get("support_requirements") or entry.get("support") or entry.get("passive_support")) if str(item or "").strip()]
    else:
        name = str(entry or f"interface_{index + 1}")
        if component_kind_value in {"mechanical_structure", "mechanical_load"}:
            kind = "mechanical"
        else:
            kind = normalize_interface_kind(name, component_text(component))
        direction = normalize_interface_direction(name, kind, component_kind_value)
        confidence = 0.68 if kind != "unknown" else 0.42
        required_properties = {}
        provided_properties = {}
        constraints = []
        supported_ranges = []
        evidence = []
        source = "legacy component.interfaces entry"
        support_requirements = []

    exact_power_terminal = _component_power_terminal_semantics(component, name)
    if exact_power_terminal:
        kind = exact_power_terminal["kind"]
        direction = exact_power_terminal["direction"]
        confidence = max(confidence, 0.96)

    # Voltage-level translators commonly name their channel terminals LV1/HV1,
    # A1/B1, and similar. Those are signal terminals; only the bare LV/HV/VCCA/
    # VCCB pins are supplies. Falling back to the component's "3.3 V to 5 V"
    # description previously typed LV1/HV1 as power inputs and created a false
    # UART full-duplex blocker on legitimate one-way command links.
    translator_identity = normalize_short_text(" ".join([
        str(component.get("label") or ""), str(component.get("name") or ""),
        str(component.get("type") or ""), str(component.get("role") or ""),
        str(component.get("description") or ""),
    ]))
    channel_pin = re.fullmatch(
        r"(?:LV|HV|A|B|L|H|LOW|HIGH)[ _-]?[1-8]",
        str(name or "").strip(),
        flags=re.IGNORECASE,
    )
    if channel_pin and re.search(r"\b(?:level shifter|level converter|logic translator|voltage translator)\b", translator_identity):
        kind = "data"
        direction = "bidirectional"
        confidence = max(confidence, 0.9)

    # A raw loudspeaker's + and - voice-coil terminals carry the amplifier's
    # differential audio waveform. They are signal/load terminals, not DC
    # supply pins. Preserve that distinction even when the legacy model only
    # supplied generic names such as "Positive terminal" and "Negative terminal".
    component_identity = normalize_short_text(" ".join([
        str(component.get("label") or ""),
        str(component.get("type") or ""),
        str(component.get("role") or ""),
        str(component.get("description") or ""),
    ]))
    if (
        component_kind_value == "actuator"
        and has_any(component_identity, ["speaker", "loudspeaker", "voice coil", "audio driver"])
        and re.search(r"(?:^|\b)(?:positive|negative|plus|minus|spk)\b|^[+-]$", name, flags=re.IGNORECASE)
    ):
        kind = "signal"
        direction = "input"

    driver_motor_output = component_kind_value == "driver" and _is_driver_motor_output_terminal(name)
    motor_load_input = component_kind_value == "actuator" and _is_motor_load_terminal(name, component_identity)
    if driver_motor_output:
        kind = "resource"
        direction = "output"
    elif motor_load_input:
        kind = "resource"
        direction = "input"

    support_text = normalize_short_text(" ".join([name, source, component_text(component)]))
    for term in PASSIVE_INTERFACE_SUPPORT_TERMS:
        if term in support_text and term not in support_requirements:
            support_requirements.append(term)

    inferred_props = interface_properties_from_text(name, kind, direction)
    if inferred_props:
        if direction in {"input", "dependency"}:
            required_properties = {**inferred_props, **required_properties}
        elif direction in {"output"}:
            provided_properties = {**inferred_props, **provided_properties}
        else:
            required_properties = {**inferred_props, **required_properties}
            provided_properties = {**inferred_props, **provided_properties}

    interface_id = clean_id(
        (entry.get("id") if isinstance(entry, dict) else "") or f"{component_id}_{kind}_{name}_{index + 1}",
        f"{component_id}_interface_{index + 1}",
    )
    uncertainty = deepcopy(as_list(entry.get("uncertainty"))) if isinstance(entry, dict) else []
    if kind == "unknown" or confidence < 0.55:
        uncertainty.append({
            "id": clean_id(f"{interface_id}_uncertain", "interface_uncertainty"),
            "field": "interface",
            "issue": "Interface kind or compatibility confidence is not fully determined.",
            "evidence": name,
        })
    uncertainty.extend(uncertainty_entries_from_text(" ".join([name, source]), "interface"))
    explicit_role = ""
    if isinstance(entry, dict):
        explicit_role = str(entry.get("interface_role") or entry.get("power_role") or entry.get("signal_role") or "").strip().lower().replace("-", "_").replace(" ", "_")
    inferred_role = infer_interface_role(name, kind, direction, component_kind_value, component_text(component))
    if driver_motor_output:
        inferred_role = "load_output"
    elif motor_load_input:
        inferred_role = "source_input"
    interface_role = explicit_role if explicit_role in GENERIC_INTERFACE_ROLES else inferred_role

    if exact_power_terminal:
        interface_role = exact_power_terminal["interface_role"]

    rich_fields = {}
    if isinstance(entry, dict):
        for field in (
            "interface_kind", "voltage_domain", "operating_voltage_domain",
            "voltage_rating_domain", "rated_voltage_domain", "voltage_rating_v",
            "rated_voltage_v", "logic_level", "current_role", "signal_role",
            "signal_roles", "bus_id", "net_id", "pin", "pins", "multiplicity",
            "required_companion_interfaces", "required_companions",
            "companion_interface_requirements", "verification_status",
            "compatibility_status", "source_of_truth", "repair_provenance",
            "assumptions", "metadata", "required_for_operation",
            "traceability_paths", "selected_decision_id", "dependency_id",
            "power_input_range_v", "power_output_range_v",
            "digital_output_low_max_v", "digital_output_high_min_v",
            "digital_output_high_max_v", "digital_input_low_max_v",
            "digital_input_high_min_v", "digital_input_absolute_max_v",
            "logic_family", "signal_mode", "open_drain", "pullup_voltage_v",
            "analog_output_min_v", "analog_output_max_v",
            "analog_input_min_v", "analog_input_max_v",
            "analog_input_absolute_max_v", "tolerant_voltage_range_v",
        ):
            if field in entry:
                rich_fields[field] = deepcopy(entry[field])
        explicit_required = entry.get("required")
        rich_fields["required"] = (
            explicit_required
            if isinstance(explicit_required, bool)
            else not bool(entry.get("optional"))
        )
        rich_fields["optional"] = bool(
            entry.get("optional") or explicit_required is False
        )

    if exact_power_terminal:
        rich_fields.update({
            key: value
            for key, value in exact_power_terminal.items()
            if key not in {"kind", "direction", "interface_role"}
        })

    configuration_only = bool(re.search(
        r"\b(?:configuration|programming|debug|maintenance|bootloader|firmware update|setup port)\b",
        normalize_short_text(" ".join([name, source])),
        flags=re.IGNORECASE,
    ))
    if configuration_only:
        rich_fields["required"] = False
        rich_fields["optional"] = True
        rich_fields["required_for_operation"] = False

    if kind == "resource" and not rich_fields.get("interface_kind"):
        inferred_interface_kind = {
            "regulated_output": "power_source",
            "source_input": "power_input",
            "ground_reference": "ground",
        }.get(interface_role)
        if inferred_interface_kind:
            rich_fields["interface_kind"] = inferred_interface_kind

    return {
        **rich_fields,
        "id": interface_id,
        "component_id": component_id,
        "name": name,
        "family": interface_family_label(kind),
        "interface_role": interface_role,
        "direction": direction,
        "kind": kind,
        "medium": str(entry.get("medium") or "") if isinstance(entry, dict) else "",
        "protocol": str(entry.get("protocol") or "") if isinstance(entry, dict) else "",
        "connector": str(entry.get("connector") or "") if isinstance(entry, dict) else "",
        "format": str(entry.get("format") or "") if isinstance(entry, dict) else "",
        "supported_ranges": supported_ranges,
        "required_properties": required_properties,
        "provided_properties": provided_properties,
        "constraints": constraints,
        "confidence": confidence,
        "source": source,
        "evidence": evidence,
        "support_requirements": support_requirements,
        "uncertainty": uncertainty,
    }


def normalize_component_interfaces(component):
    raw_interfaces = as_list(component.get("typed_interfaces") or component.get("interfaces"))
    typed = [normalize_interface_entry(entry, component, index) for index, entry in enumerate(raw_interfaces)]
    if not typed:
        component_kind_value = component_kind(component) if "component_kind" in globals() else explicit_kind_from_category(component.get("type"))

        if component_kind_value == "mechanical_structure":
            typed = [normalize_interface_entry({
                "id": f"{component.get('id')}_mechanical_mount",
                "name": "Mechanical mounting",
                "kind": "mechanical",
                "direction": "bidirectional",
                "confidence": 0.8,
                "source": "Default mechanical interface for passive enclosure/frame/housing.",
                "traceability_paths": deepcopy(as_list(component.get("traceability_paths"))),
            }, component, 0)]
        elif component_kind_value in {"support", "passive", "external_tool"}:
            typed = []
        else:
            kind = normalize_interface_kind(component.get("type"), component_text(component))
            typed = [normalize_interface_entry({
                "id": f"{component.get('id')}_interface_unknown",
                "name": "Unspecified interface",
                "kind": kind,
                "direction": "unknown",
                "confidence": 0.35,
                "source": "No interface was provided by the model.",
                "traceability_paths": deepcopy(as_list(component.get("traceability_paths"))),
            }, component, 0)]
    return typed


def legacy_interface_names(interfaces):
    names = []
    for item in as_list(interfaces):
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("label") or item.get("id") or "").strip()
        else:
            name = str(item or "").strip()
        if name:
            names.append(name)
    return names


def normalize_component_capabilities(component):
    raw = as_list(component.get("capabilities"))
    typed_interfaces = component.get("typed_interfaces") or []
    component_kind_value = component_kind(component)
    if raw:
        capabilities = []
        for index, capability in enumerate(raw):
            if isinstance(capability, dict):
                name = str(capability.get("name") or capability.get("label") or capability.get("kind") or f"Capability {index + 1}")
                kind = normalize_interface_kind(capability.get("kind") or name, name)
                confidence = normalize_confidence(capability.get("confidence"), 0.72)
                description = str(capability.get("description") or capability.get("why") or "")
            else:
                name = str(capability)
                kind = normalize_interface_kind(name, name)
                confidence = 0.68 if kind != "unknown" else 0.45
                description = name
            capabilities.append({
                "id": clean_id(f"{component.get('id')}_{name}", f"capability_{index + 1}"),
                "name": name,
                "kind": kind,
                "description": description,
                "interface_ids": [iface.get("id") for iface in typed_interfaces if iface.get("kind") == kind],
                "confidence": confidence,
            })
        return capabilities

    kinds = []
    for iface in typed_interfaces:
        kind = iface.get("kind") or "unknown"
        if component_kind_value in {"mechanical_structure", "mechanical_load"}:
            kind = "mechanical"
        if kind not in kinds:
            kinds.append(kind)
    if not kinds:
        kinds = [schema_text_kind(component.get("label"), component.get("role"), component.get("type"))]
    return [
        {
            "id": clean_id(f"{component.get('id')}_{kind}_capability", f"capability_{index + 1}"),
            "name": canonical_type_for_kind(kind) if kind not in GENERIC_INTERFACE_KINDS else kind.replace("_", " ").title(),
            "kind": kind,
            "description": str(component.get("role") or component.get("description") or ""),
            "interface_ids": [iface.get("id") for iface in typed_interfaces if iface.get("kind") == kind],
            "confidence": min([normalize_confidence(iface.get("confidence"), 0.68) for iface in typed_interfaces if iface.get("kind") == kind] or [0.68]),
        }
        for index, kind in enumerate(kinds)
    ]


def normalize_verification_status(value, confidence=0.72, uncertainty=None):
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if raw in {"verified", "passed", "compatible", "confirmed"}:
        return "verified"
    if raw in {"uncertain", "unverified", "needs_datasheet", "missing", "failed"}:
        return raw
    if uncertainty or confidence < 0.55:
        return "uncertain"
    return "unverified"


def normalize_connection_kind_from_text(value, connection=None):
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    connection_text_value = connection_text(connection or {})
    if (
        re.search(r"\b(?:spk\s*[+-]|speaker (?:positive|negative|output)|bridge[- ]?tied|btl)\b", connection_text_value, flags=re.IGNORECASE)
        and not re.search(r"\b(?:speaker power supply|speaker amplifier supply|vcc|vdd|vin|vbat)\b", connection_text_value, flags=re.IGNORECASE)
    ):
        return "signal"
    aliases = {
        "power": "resource",
        "supply": "resource",
        "resource": "resource",
        "signal": "signal",
        "control": "control",
        "data": "data",
        "communication": "data",
        "mechanical": "mechanical",
        "mount": "mechanical",
        "spatial": "spatial",
        "dependency": "dependency",
        "software": "software_api",
        "software_api": "software_api",
        "human": "human_interaction",
        "human_interaction": "human_interaction",
        "lifecycle": "lifecycle",
        "safety": "safety",
        "material": "material",
        "unknown": "unknown",
    }
    if raw in aliases:
        return aliases[raw]
    if raw in GENERIC_CONNECTION_KINDS:
        return raw
    return normalize_interface_kind(value, connection_text(connection or {}))


def wire_kind_for_connection_kind(kind, connection=None):
    if kind in {"mechanical", "spatial"}:
        return "mechanical"
    if kind == "resource":
        text = connection_text(connection or {})
        if has_any(text, ["power", "battery", "supply", "5v", "3.3v", "12v", "24v", "vbat", "vin", "gnd", "current"]):
            return "power"
        return "data"
    if kind in {"signal", "control", "data", "software_api", "human_interaction"}:
        return "data"
    return str((connection or {}).get("wire_kind") or "data")


def normalize_direction_value(value, default="output"):
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {"from_to": "output", "source_to_target": "output", "target_to_source": "input", "both": "bidirectional"}
    if raw in aliases:
        return aliases[raw]
    if raw in GENERIC_INTERFACE_DIRECTIONS:
        return raw
    return default


def normalize_compatibility_status(value):
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "ok": "compatible",
        "passed": "compatible",
        "verified": "compatible",
        "valid": "compatible",
        "bad": "incompatible",
        "failed": "incompatible",
        "unknown": "uncertain",
        "needs_datasheet": "unverified",
        "missing": "unverified",
    }
    return aliases.get(raw, raw if raw in GENERIC_COMPATIBILITY_STATUSES else "")


def interface_family(kind):
    if kind in {"signal", "control", "data", "software_api", "human_interaction"}:
        return "information"
    if kind in {"mechanical", "spatial"}:
        return "physical"
    return kind or "unknown"


def effective_interface_family(interface):
    if isinstance(interface, dict) and interface.get("family"):
        return str(interface.get("family") or "unknown")
    return interface_family_label((interface or {}).get("kind"))


def interface_allowed_for_connection_kind(connection_kind, interface):
    family = effective_interface_family(interface)
    connection_family = connection_family_label(connection_kind)
    if connection_family == "unknown" or family == "unknown":
        return False
    if connection_family == "power":
        return family == "power"
    if connection_family in {"signal", "data", "control"}:
        return family in {"signal", "data", "control"}
    if connection_family in {"mechanical", "spatial"}:
        return family in {"mechanical", "spatial"}
    return family == connection_family


def endpoints_are_kind_compatible(connection_kind, from_interface, to_interface):
    from_kind = from_interface.get("kind") or "unknown"
    to_kind = to_interface.get("kind") or "unknown"
    if "unknown" in {from_kind, to_kind, connection_kind}:
        return None
    if interface_family(from_kind) == interface_family(to_kind) == interface_family(connection_kind):
        return True
    if connection_kind == "resource" and from_kind == to_kind == "resource":
        return True
    return False


def interface_is_placeholder(interface):
    if not isinstance(interface, dict):
        return True
    source = str(interface.get("source") or "").lower()
    name = str(interface.get("name") or "").lower()
    interface_id = str(interface.get("id") or "").lower()
    return bool(
        interface.get("inferred")
        or "inferred" in source
        or "created by normalization" in source
        or "no interface was provided" in source
        or "unspecified" in name
        or "unspecified" in interface_id
    )


def direction_check_status(connection_kind, from_interface, to_interface):
    family = connection_family_label(connection_kind)
    from_direction = str(from_interface.get("direction") or "unknown")
    to_direction = str(to_interface.get("direction") or "unknown")
    if family in {"mechanical", "spatial"}:
        return "ok" if from_direction in {"structural", "unknown"} and to_direction in {"structural", "unknown"} else "uncertain"
    if family == "dependency":
        return "ok"
    if from_direction == "input" and to_direction == "output":
        return "conflict"
    if from_direction == "unknown" or to_direction == "unknown":
        return "uncertain"
    return "ok"


def interface_has_structured_evidence(interface):
    return bool(
        interface.get("required_properties")
        or interface.get("provided_properties")
        or interface.get("constraints")
        or interface.get("protocol")
        or interface.get("connector")
        or effective_interface_family(interface) not in {"unknown"}
    )


def _is_single_ended_audio_reference(connection, from_interface, to_interface):
    connection_blob = normalize_short_text(connection_text(connection))
    from_blob = normalize_short_text(text_blob(
        from_interface.get("id"), from_interface.get("name"),
        from_interface.get("pin"), from_interface.get("interface_kind"),
        from_interface.get("signal_role"), from_interface.get("signal_roles"),
    ))
    to_blob = normalize_short_text(text_blob(
        to_interface.get("id"), to_interface.get("name"),
        to_interface.get("pin"), to_interface.get("interface_kind"),
        to_interface.get("signal_role"), to_interface.get("signal_roles"),
    ))
    source_is_reference = bool(re.search(r"\b(?:gnd|ground|return|reference|0v|vss)\b", from_blob))
    target_is_negative_audio_input = bool(
        re.search(r"\b(?:a-|in-|input-|audio return|audio reference|negative input)\b", to_blob)
        or _pin_identity(to_interface.get("name")) in {"A-", "IN-", "INPUT-"}
    )
    return bool(
        connection.get("kind") == "signal"
        and re.search(r"\b(?:audio|analog|line|mono)\b", connection_blob)
        and source_is_reference
        and target_is_negative_audio_input
    )


def _is_storage_media_insertion(connection, from_interface, to_interface):
    """Recognize a removable memory card inserted into its matching socket.

    This relationship is mechanical/form-factor coupling.  The card receives
    electrical contacts through the socket internally, so the graph must not
    classify the card body/socket relationship as an incompatible interface.
    """
    blob = normalize_short_text(text_blob(
        connection_text(connection),
        from_interface.get("id"), from_interface.get("name"),
        to_interface.get("id"), to_interface.get("name"),
    ))
    return bool(
        re.search(r"\b(?:microsd|micro sd|sd card)\b", blob)
        and re.search(r"\b(?:socket|slot|insert|insertion|contacts?|card body|retention)\b", blob)
    )


def evaluate_connection_compatibility(connection, from_interface, to_interface, from_uncertain=False, to_uncertain=False):
    explicit = normalize_compatibility_status(connection.get("compatibility_status") or connection.get("compatibility"))
    kind = connection.get("kind") or "unknown"
    evidence = []

    if explicit == "incompatible":
        evidence.append("The model explicitly marked the connection incompatible.")
        return "incompatible", evidence

    if _is_storage_media_insertion(connection, from_interface, to_interface):
        evidence.append("Matching removable storage media and socket form factor.")
        return "compatible", evidence

    if kind not in GENERIC_CONNECTION_KINDS or kind == "unknown":
        evidence.append("Connection kind is missing or unsupported.")
        return "unverified", evidence

    if not interface_allowed_for_connection_kind(kind, from_interface) or not interface_allowed_for_connection_kind(kind, to_interface):
        if _is_single_ended_audio_reference(connection, from_interface, to_interface):
            evidence.append(
                "A system/audio ground is being used as the negative reference for a single-ended analog input; verify the amplifier board pinout before assembly."
            )
            return explicit if explicit in {"uncertain", "unverified"} else "unverified", evidence
        evidence.append(
            f"Interface family mismatch for {kind}: "
            f"{effective_interface_family(from_interface)} -> {effective_interface_family(to_interface)}."
        )
        return "incompatible", evidence

    conflict = interface_constraints_conflict(kind, from_interface, to_interface)
    if conflict:
        evidence.append(f"Constraint conflict: {conflict[0]} differs ({conflict[1]} vs {conflict[2]}).")
        return "incompatible", evidence

    if interface_is_placeholder(from_interface) or interface_is_placeholder(to_interface):
        evidence.append("One or both endpoint interfaces were inferred placeholders, so compatibility needs verification.")
        return "unverified", evidence

    if from_uncertain or to_uncertain:
        evidence.append("One or both endpoint interfaces were selected by weak inference.")
        return "unverified", evidence

    direction_status = direction_check_status(kind, from_interface, to_interface)
    if direction_status == "conflict":
        evidence.append("Endpoint directions are reversed for the connection flow.")
        return "incompatible", evidence
    if direction_status == "uncertain":
        evidence.append("Endpoint direction is incomplete or weakly inferred.")
        return "uncertain", evidence

    min_confidence = min(normalize_confidence(from_interface.get("confidence")), normalize_confidence(to_interface.get("confidence")))
    if min_confidence < 0.55:
        evidence.append("Endpoint interface confidence is below the verification threshold.")
        return "uncertain", evidence

    if not (interface_has_structured_evidence(from_interface) and interface_has_structured_evidence(to_interface)):
        evidence.append("Endpoint family matches, but structured endpoint evidence is incomplete.")
        return "unverified", evidence

    evidence.append("Endpoint families, directions, and structured constraints match with no known conflict.")
    return "compatible", evidence


def property_numeric_value(value):
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"-?\d+(?:\.\d+)?", str(value or ""))
    return float(match.group(0)) if match else None


def interface_constraint_dimensions(interface):
    dimensions = {}
    for prop_group in [interface.get("provided_properties"), interface.get("required_properties")]:
        if isinstance(prop_group, dict):
            for key, value in prop_group.items():
                numeric = property_numeric_value(value)
                if numeric is not None:
                    dimensions.setdefault(str(key).lower(), []).append(numeric)
    for constraint in as_list(interface.get("constraints")):
        if not isinstance(constraint, dict):
            continue
        key = str(constraint.get("dimension") or constraint.get("name") or "").lower()
        numeric = property_numeric_value(constraint.get("value") or constraint.get("max") or constraint.get("min"))
        if key and numeric is not None:
            dimensions.setdefault(key, []).append(numeric)
    return dimensions


def interface_constraints_conflict(connection_kind, from_interface, to_interface):
    if connection_kind == "unknown" or interface_family(from_interface.get("kind")) != interface_family(to_interface.get("kind")):
        return None
    from_dimensions = interface_constraint_dimensions(from_interface)
    to_dimensions = interface_constraint_dimensions(to_interface)
    shared = set(from_dimensions) & set(to_dimensions)
    for dimension in shared:
        for left in from_dimensions[dimension]:
            for right in to_dimensions[dimension]:
                tolerance = max(abs(left), abs(right), 1.0) * 0.08
                if abs(left - right) > tolerance:
                    return dimension, left, right
    return None


def split_directional_interface_hint(value):
    text = str(value or "").strip()
    if not text:
        return None
    parts = re.split(r"\s*(?:->|=>|\u2192)\s*", text, maxsplit=1)
    if len(parts) != 2:
        return None
    left, right = parts[0].strip(), parts[1].strip()
    if not left or not right:
        return None
    return left, right


def is_repetition_marker(value):
    text = str(value or "").strip().lower()
    return bool(re.search(r"\b(same as previous|same as prior|same as above|repeat previous|repeat prior)\b", text))


def directional_endpoint_hint(connection, endpoint):
    for key in ["interface", "label", "wire", "description"]:
        directional = split_directional_interface_hint(connection.get(key))
        if directional:
            return directional[0] if endpoint == "from" else directional[1]
    return ""


def interface_hint_matches(interface, hint):
    hint_id = clean_id(hint, "")
    if not hint_id:
        return False
    values = {
        clean_id(interface.get("id"), ""),
        clean_id(interface.get("name"), ""),
        clean_id(interface.get("protocol"), ""),
        clean_id(interface.get("medium"), ""),
    }
    values.discard("")
    if hint_id in values:
        return True
    if any(value.endswith(f"_{hint_id}") or hint_id.endswith(f"_{value}") for value in values):
        return True

    hint_tokens = set(re.findall(r"[a-z0-9+.#-]{2,}", normalize_short_text(hint)))
    interface_tokens = set(re.findall(
        r"[a-z0-9+.#-]{2,}",
        text_blob(interface.get("id"), interface.get("name"), interface.get("protocol"), interface.get("medium")),
    ))
    if not hint_tokens or not interface_tokens:
        return False
    return hint_tokens.issubset(interface_tokens) or interface_tokens.issubset(hint_tokens)


def inferred_interface_direction(connection_kind, endpoint):
    if connection_kind in {"mechanical", "spatial"}:
        return "structural"
    if connection_kind == "dependency":
        return "dependency"
    return "output" if endpoint == "from" else "input"


def connection_endpoint_hint(connection, endpoint):
    directional_hint = directional_endpoint_hint(connection, endpoint)
    if directional_hint and not is_repetition_marker(directional_hint):
        return directional_hint

    keys = [
        f"{endpoint}_interface_id", f"{endpoint}InterfaceId", f"{endpoint}_interface", f"{endpoint}Interface",
        f"{endpoint}_pin", f"{endpoint}Pin",
    ]
    for key in keys:
        value = str(connection.get(key) or "").strip()
        if value and not is_repetition_marker(value):
            return str(connection.get(key))
    return ""


def _pin_identity(value):
    """Canonicalize exact terminal names without collapsing + and - together."""
    text = str(value or "").strip().upper()
    text = re.sub(r"\b(?:INPUT|OUTPUT|TERMINAL|PIN|PORT|CHANNEL)\b", "", text)
    text = re.sub(r"\s+", "", text)
    text = text.replace("POSITIVE", "+").replace("NEGATIVE", "-")
    text = text.replace("PLUS", "+").replace("MINUS", "-")
    return text


def _terminal_hint_semantics(hint):
    raw = normalize_short_text(hint)
    compact = re.sub(r"[^a-z0-9+.-]+", " ", raw).strip()
    if not compact:
        return None

    exact = _pin_identity(hint)
    exact_negative_terminals = {
        "-", "GND", "GROUND", "0V", "VSS", "RETURN", "RET", "COM", "COMMON",
        "B-", "BAT-", "BATT-", "VBAT-", "VIN-", "VOUT-", "IN-", "OUT-",
        "INPUT-", "OUTPUT-", "DC-", "PWR-", "POWER-", "SUPPLY-", "PACK-",
    }
    ground = bool(
        exact in exact_negative_terminals
        or
        compact in {"-", "gnd", "ground", "0v", "vss", "return", "negative"}
        or re.search(r"\b(?:gnd|ground|0v|vss|battery return|power return|negative terminal)\b", compact)
        or re.search(r"\b(?:bat|vbat|vin|vout|in|out|input|output|dc|pwr|power|supply)\s*-\s*$", compact)
    )
    if ground:
        return {
            "name": exact if exact in exact_negative_terminals and exact not in {"-", "GROUND", "RETURN", "RET", "COMMON"} else "GND",
            "pin": str(hint or "GND"),
            "interface_role": "ground_reference",
            "direction": "passive",
            "interface_kind": "ground",
            "physical_terminal": bool(exact in exact_negative_terminals and exact not in {"-", "GND", "GROUND", "RETURN", "RET", "COM", "COMMON"}),
        }

    voltage_match = re.search(r"(?<![a-z0-9])(\d+(?:\.\d+)?)\s*v(?![a-z0-9])", compact)
    compact_voltage_match = re.search(r"(?<![a-z0-9])(\d+)v(\d+)(?![a-z0-9])", compact)
    raw_positive = bool(
        compact in {
            "+", "positive", "vcc", "vdd", "vin", "vbat", "bat+", "vbat+",
            "vbus", "usb vbus", "load+", "out+", "in+", "vin+", "vout+", "sys+",
        }
        or re.search(
            r"\b(?:vbus|usb\s+vbus|vbat|battery positive|bat\s*\+|vbat\s*\+|"
            r"load\s*\+|out\s*\+|in\s*\+|vin\s*\+|vout\s*\+|sys\s*\+|"
            r"input\s*\+|output\s*\+|dc\s*\+|pwr\s*\+|power\s*\+|supply\s*\+|"
            r"vin|vcc|vdd|positive terminal)\b",
            compact,
        )
        or voltage_match
        or compact_voltage_match
    )
    if raw_positive:
        if voltage_match:
            rail_name = f"{voltage_match.group(1)}V"
        elif compact_voltage_match:
            rail_name = f"{compact_voltage_match.group(1)}V{compact_voltage_match.group(2)}"
        elif "vbus" in compact:
            rail_name = "VBUS"
        elif re.search(r"\b(?:load\s*\+)\b", compact):
            rail_name = "LOAD+"
        elif re.search(r"\b(?:out\s*\+|output\s*\+|vout\s*\+)\b", compact):
            rail_name = "OUT+"
        elif re.search(r"\b(?:in\s*\+|input\s*\+|vin\s*\+)\b", compact):
            rail_name = "IN+"
        elif re.search(r"\b(?:sys\s*\+)\b", compact):
            rail_name = "SYS+"
        elif "vbat" in compact or "battery" in compact or re.search(r"\bbat\s*\+", compact):
            rail_name = "VBAT"
        else:
            rail_name = "POWER"
        return {
            "name": rail_name,
            "pin": str(hint or rail_name),
            "interface_role": "power_terminal",
            "direction": "unknown",
            "interface_kind": "power",
            "physical_terminal": rail_name in {"IN+", "OUT+", "LOAD+", "SYS+"},
        }
    return None


def _terminal_interface_matches(interface, semantics):
    text = normalize_short_text(text_blob(
        interface.get("id"), interface.get("name"), interface.get("pin"),
        interface.get("interface_role"), interface.get("interface_kind"),
    ))
    interface_kind = normalize_short_text(interface.get("interface_kind"))
    combined_positive_ground = bool(
        re.search(r"\b(?:vbat|vin|vcc|vdd|positive)\b", text)
        and re.search(r"\b(?:gnd|ground|negative|return)\b", text)
    )
    semantic_name = _pin_identity(semantics.get("name"))
    if semantics.get("physical_terminal") and semantic_name:
        exact_values = {
            _pin_identity(value)
            for value in (interface.get("pin"), interface.get("name"))
            if value not in (None, "")
        }
        return semantic_name in exact_values
    if semantics["interface_kind"] == "ground":
        return (
            not combined_positive_ground
            and bool(re.search(r"\b(?:gnd|ground|0v|vss|negative|return)\b", text))
        )
    if interface_kind == "ground" or combined_positive_ground:
        return False
    name = normalize_short_text(semantics.get("name"))
    if name == "vbus":
        return bool(re.search(r"\b(?:vbus|usb[ _-]?vbus|usb[ _-]?5v)\b", text))
    if name == "vbat":
        return bool(re.search(r"\b(?:vbat|battery positive|bat\s*\+|battery terminal)\b", text))
    if name == "load+":
        return bool(re.search(r"\b(?:load\s*\+|load positive|load output)\b", text))
    if name == "out+":
        return bool(re.search(r"\b(?:out\s*\+|output positive|protected output)\b", text))
    if name == "sys+":
        return bool(re.search(r"\b(?:sys\s*\+|system positive|system output)\b", text))
    if name == "power":
        return bool(re.search(r"\b(?:positive|plus|anode|power input|power output)\b", text))
    if re.fullmatch(r"\d+(?:\.\d+)?v", name):
        return name in text.replace(" ", "")
    if re.fullmatch(r"\d+v\d+", name):
        compact_text = text.replace(" ", "").replace(".", "v")
        return name in compact_text
    return False


def _ensure_terminal_interface(component, hint, endpoint, connection_kind):
    semantics = _terminal_hint_semantics(hint)
    if not semantics or connection_kind != "resource":
        return None
    typed_interfaces = component.setdefault("typed_interfaces", [])
    for interface in typed_interfaces:
        if _terminal_interface_matches(interface, semantics):
            return interface

    direction = semantics["direction"]
    role = semantics["interface_role"]
    name = semantics["name"]
    if semantics["interface_kind"] != "ground":
        direction = "output" if endpoint == "from" else "input"
        role = "regulated_output" if endpoint == "from" and re.fullmatch(r"\d+(?:\.\d+)?V", name, flags=re.IGNORECASE) else (
            "load_output" if endpoint == "from" else "source_input"
        )
    interface = {
        "id": clean_id(f"{component.get('id')}_resource_{name}", f"{component.get('id')}_resource_terminal"),
        "component_id": component.get("id"),
        "name": name,
        "pin": str(semantics.get("pin") or hint or name),
        "family": "power",
        "interface_role": role,
        "direction": direction,
        "kind": "resource",
        "interface_kind": semantics["interface_kind"],
        "physical_terminal": bool(semantics.get("physical_terminal")),
        "medium": "",
        "protocol": "",
        "connector": "",
        "format": "",
        "supported_ranges": [],
        "required_properties": {},
        "provided_properties": {},
        "constraints": [],
        "confidence": 0.82,
        "inferred": False,
        "source": "Deterministically normalized from an explicit endpoint pin/terminal hint.",
        "uncertainty": [],
    }
    typed_interfaces.append(interface)
    return interface


def find_best_interface(component, connection, endpoint, connection_kind):
    typed_interfaces = component.get("typed_interfaces") or []
    hint = connection_endpoint_hint(connection, endpoint)
    hint_id = clean_id(hint, "")
    desired_role = desired_endpoint_interface_role(connection, endpoint, connection_kind)

    # Motor/ESC phase terminals are highly distinctive.  Resolve them before
    # generic resource scoring so an ESC's GND or 5V BEC interface cannot win
    # merely because it is the only strongly typed power interface.
    phase_text = text_blob(
        hint, connection.get("label"), connection.get("interface"),
        connection.get("from_pin"), connection.get("to_pin"),
        connection.get("wire"), connection.get("description"),
    )
    if connection_kind == "resource" and re.search(
        r"\b(?:three[ -]?phase|motor[ _-]?phases?|phase[ _-]?(?:a|b|c)|"
        r"m[1-8][ _-]?(?:a|b|c)|(?:a|b)o[12]|out[12ab]|a/b/c|u/v/w)\b",
        phase_text,
        flags=re.IGNORECASE,
    ):
        phase_candidates = []
        for interface in typed_interfaces:
            interface_text = text_blob(
                interface.get("id"), interface.get("name"), interface.get("pin"),
                interface.get("interface_role"), interface.get("direction"),
            )
            if not re.search(
                r"\b(?:three[ -]?phase|motor[ _-]?phases?|phase[ _-]?(?:a|b|c)|"
                r"m[1-8][ _-]?(?:a|b|c)|(?:a|b)o[12]|out[12ab]|a/b/c|u/v/w)\b",
                interface_text,
                flags=re.IGNORECASE,
            ):
                continue
            if has_any(interface_text, ["gnd", "ground", "5v bec", "regulated", "shaft", "mount"]):
                continue
            direction = normalize_short_text(interface.get("direction"))
            score = 10
            if endpoint == "from" and direction == "output":
                score += 4
            if endpoint == "to" and direction == "input":
                score += 4
            if normalize_short_text(interface.get("interface_role")) == ("load output" if endpoint == "from" else "source input"):
                score += 4
            phase_candidates.append((score, interface))
        if phase_candidates:
            phase_candidates.sort(key=lambda item: item[0], reverse=True)
            return phase_candidates[0][1], False

    # Strong protocol semantics override a stale endpoint pin chosen from the
    # wrong family.  This is architecture-wide: SmartAudio/CRSF/UART, I2C, SPI,
    # PWM/DShot, CAN, and analog-video edges must terminate on the matching
    # declared interface rather than an RF connector, supply pin, or mount.
    protocol_blob = normalize_short_text(text_blob(
        connection.get("protocol"), connection.get("label"), connection.get("interface"),
        connection.get("wire"), connection.get("description"), connection.get("signal_role"),
        connection.get("signal_roles"), connection.get("kind"), connection.get("wire_kind"),
    ))
    protocol_patterns = [
        ("smartaudio", r"\bsmart[ -]?audio\b|\bvtx control\b"),
        ("crsf", r"\bcrsf\b|\bexpresslrs\b|\belrs\b"),
        ("uart", r"\buart\b|\bserial\b|\btx\b|\brx\b"),
        ("i2c", r"\bi2c\b|\bsda\b|\bscl\b"),
        ("spi", r"\bspi\b|\bmosi\b|\bmiso\b|\bsck\b|\bchip select\b"),
        ("dshot", r"\bdshot\b"),
        ("pwm", r"\bpwm\b"),
        ("can", r"\bcanh\b|\bcanl\b|\bcan bus\b|\bcan tx\b|\bcan rx\b"),
        ("analog_video", r"\b(?:cvbs|analog video|video in|video out|cam(?:era)? video)\b"),
    ]
    active_protocols = [name for name, pattern in protocol_patterns if re.search(pattern, protocol_blob, re.IGNORECASE)]
    if active_protocols and connection_kind not in {"mechanical", "spatial", "resource"}:
        protocol_candidates = []
        for interface in typed_interfaces:
            if not interface_allowed_for_connection_kind(connection_kind, interface):
                continue
            interface_blob = normalize_short_text(text_blob(
                interface.get("id"), interface.get("name"), interface.get("pin"),
                interface.get("protocol"), interface.get("interface_role"),
                interface.get("signal_role"), interface.get("signal_roles"),
                interface.get("medium"), interface.get("family"),
            ))
            # Never route a wired control/data protocol onto a radiated RF port.
            if re.search(r"\b(?:5\.?8\s*ghz|2\.?4\s*ghz|rf antenna|radiated rf|mmcx|u\.?fl|sma)\b", interface_blob, re.IGNORECASE):
                continue
            score = 0
            for protocol_name in active_protocols:
                aliases = {
                    "smartaudio": r"\bsmart[ -]?audio\b|\bsa\b|\bvtx control\b|\buart\b",
                    "crsf": r"\bcrsf\b|\belrs\b|\buart\b|\btx\b|\brx\b",
                    "uart": r"\buart\b|\bserial\b|\btx\b|\brx\b",
                    "i2c": r"\bi2c\b|\bsda\b|\bscl\b",
                    "spi": r"\bspi\b|\bmosi\b|\bmiso\b|\bsck\b|\bcs\b",
                    "dshot": r"\bdshot\b|\bm[1-8]\b|\bs[1-8]\b|\bmotor signal\b",
                    "pwm": r"\bpwm\b|\bcontrol\b",
                    "can": r"\bcanh\b|\bcanl\b|\bcan\b|\btxd\b|\brxd\b",
                    "analog_video": r"\bcvbs\b|\banalog video\b|\bvideo(?: in| out)?\b|\bcam(?:era)?\b",
                }[protocol_name]
                if re.search(aliases, interface_blob, re.IGNORECASE):
                    score += 10
            direction = normalize_short_text(interface.get("direction"))
            if endpoint == "from" and direction in {"output", "bidirectional"}:
                score += 2
            if endpoint == "to" and direction in {"input", "bidirectional"}:
                score += 2
            if score:
                protocol_candidates.append((score, interface))
        protocol_candidates.sort(key=lambda item: item[0], reverse=True)
        if protocol_candidates and (len(protocol_candidates) == 1 or protocol_candidates[0][0] > protocol_candidates[1][0]):
            selected_interface = protocol_candidates[0][1]
            selected_pin = str(selected_interface.get("pin") or selected_interface.get("name") or "").strip()
            if selected_pin:
                connection[f"{endpoint}_pin"] = selected_pin
                connection[f"{endpoint}Pin"] = selected_pin
            return selected_interface, False

    # Preserve an *exact* explicit component-owned interface even when its
    # family conflicts with the edge.  Do not use fuzzy token matching here:
    # protocol siblings such as RS-485 A, B, and DE share most tokens and a
    # fuzzy match can silently redirect A/B data edges onto the DE control pin.
    # Exact preservation still lets the validator see real contradictions
    # (for example an electrical edge explicitly attached to a mount).
    if hint_id:
        explicit_pin_hint = str(
            connection.get(f"{endpoint}_pin")
            or connection.get(f"{endpoint}Pin")
            or ""
        ).strip()
        explicit_terminal_semantics = _terminal_hint_semantics(explicit_pin_hint)
        for interface in typed_interfaces:
            explicit_values = {
                clean_id(interface.get("id"), ""),
                clean_id(interface.get("name"), ""),
            }
            explicit_values.discard("")
            if hint_id in explicit_values and not interface_allowed_for_connection_kind(connection_kind, interface):
                # Generated models occasionally attach a power conductor to a
                # protocol interface id (for example 5V -> UART). An exact pin
                # terminal is stronger evidence for a resource edge, so let the
                # bounded terminal repair select/create the component-owned
                # power or ground interface instead of preserving the bad hint.
                if connection_kind == "resource" and explicit_terminal_semantics:
                    continue
                return interface, False

    pin_hint = str(
        connection.get(f"{endpoint}_pin")
        or connection.get(f"{endpoint}Pin")
        or ""
    ).strip()

    pin_text = normalize_short_text(pin_hint)
    combined_pin_pair = bool(
        (re.search(r"\b(?:gnd|ground|negative|return)\b", pin_text) or "-" in pin_text)
        and (re.search(r"\b(?:vbat|vin|vcc|vdd|positive|\d+(?:\.\d+)?v|\d+v\d+)\b", pin_text) or "+" in pin_text)
    )

    # ``clean_id`` collapses A+ and A- (and SPK+ / SPK-) onto the same token.
    # Preserve polarity punctuation for a true single-terminal match before
    # fuzzy scoring. Do not do this for combined labels such as ``3V3/GND``:
    # split positive/return edges must be resolved by their edge role below.
    exact_pin_key = _pin_identity(pin_hint)
    if exact_pin_key and not combined_pin_pair:
        exact_pin_matches = []
        for interface in typed_interfaces:
            candidate_values = [
                interface.get("pin"), interface.get("name"), interface.get("id"),
            ]
            if exact_pin_key in {_pin_identity(value) for value in candidate_values if value not in (None, "")}:
                if interface_allowed_for_connection_kind(connection_kind, interface):
                    exact_pin_matches.append(interface)
        if len(exact_pin_matches) == 1:
            return exact_pin_matches[0], False

    pin_semantics = _terminal_hint_semantics(pin_hint)
    if pin_semantics and not combined_pin_pair:
        terminal_interface = _ensure_terminal_interface(
            component, pin_hint, endpoint, connection_kind
        )
        if terminal_interface is not None:
            return terminal_interface, False

    # Split positive/return edges often retain a combined original pin label
    # such as ``3V3/GND`` or ``VBAT/GND``.  In that case the edge's explicit
    # electrical role is more trustworthy than token order in the pin text.
    # Select a component-owned positive or ground interface by current role,
    # with endpoint direction used to distinguish source rails from inputs.
    classification_text = normalize_short_text(text_blob(
        connection.get("classification"), connection.get("signal_role"),
        connection.get("wire_role"), connection.get("label"),
    ))
    is_ground_edge = bool(re.search(
        r"\b(?:ground return|ground|gnd|negative return|return path)\b",
        classification_text,
    )) and not bool(re.search(r"\bpositive\b", classification_text))
    is_positive_edge = bool(re.search(
        r"\b(?:positive power|positive supply|source power|regulated power|vbat)\b",
        classification_text,
    ))
    if connection_kind == "resource" and (is_ground_edge or is_positive_edge):
        role_candidates = []
        for interface in typed_interfaces:
            if not interface_allowed_for_connection_kind(connection_kind, interface):
                continue
            interface_text = normalize_short_text(text_blob(
                interface.get("id"), interface.get("name"), interface.get("pin"),
                interface.get("current_role"), interface.get("interface_role"),
                interface.get("signal_role"), interface.get("signal_roles"),
            ))
            current_role = normalize_short_text(interface.get("current_role"))
            direction = normalize_short_text(interface.get("direction"))
            if is_ground_edge:
                if (
                    interface.get("interface_kind") == "ground"
                    or current_role in {"return", "ground", "ground return"}
                    or re.search(r"\b(?:gnd|ground|return reference|negative terminal)\b", interface_text)
                ):
                    role_candidates.append((10, interface))
                continue

            if re.search(r"\b(?:gnd|ground|return|negative)\b", interface_text):
                continue
            score = 0
            if endpoint == "from":
                if current_role in {"positive output", "positive_output", "source", "regulated output", "regulated_output"}:
                    score += 8
                if direction == "output":
                    score += 3
            else:
                if current_role in {"positive input", "positive_input", "sink", "source input", "source_input"}:
                    score += 8
                if direction == "input":
                    score += 3
            if "positive" in interface_text or re.search(r"\b(?:vbat|vin|vcc|vdd|bat\+)\b", interface_text):
                score += 2
            if score:
                role_candidates.append((score, interface))
        if role_candidates:
            role_candidates.sort(key=lambda item: item[0], reverse=True)
            if len(role_candidates) == 1 or role_candidates[0][0] > role_candidates[1][0]:
                return role_candidates[0][1], False

    terminal_interface = _ensure_terminal_interface(
        component, hint, endpoint, connection_kind
    )
    if terminal_interface is not None:
        return terminal_interface, False

    # Common schematic symbols use + / - while component interfaces use
    # Positive terminal / Negative terminal.  Resolve those aliases before
    # falling back to broad family scoring.
    compact_hint = normalize_short_text(hint).strip()
    if compact_hint in {"+", "positive", "pos"}:
        for interface in typed_interfaces:
            if re.search(r"\b(?:positive|plus|anode)\b", normalize_short_text(text_blob(interface.get("id"), interface.get("name"), interface.get("pin")))):
                return interface, False
    if compact_hint in {"-", "negative", "neg"}:
        for interface in typed_interfaces:
            if re.search(r"\b(?:negative|minus|cathode|ground|gnd)\b", normalize_short_text(text_blob(interface.get("id"), interface.get("name"), interface.get("pin")))):
                return interface, False

    if hint_id:
        # Exact ID/name matches must win before fuzzy token matching.  Without
        # this, sibling protocol interfaces such as RS-485 A/B/DE can collapse
        # onto whichever shared-token interface appears first.
        for interface in typed_interfaces:
            exact_values = {
                clean_id(interface.get("id"), ""),
                clean_id(interface.get("name"), ""),
            }
            exact_values.discard("")
            if (
                hint_id in exact_values
                and interface_allowed_for_connection_kind(connection_kind, interface)
                and interface_role_compatible(interface, desired_role)
            ):
                return interface, False

        for interface in typed_interfaces:
            if (
                interface_allowed_for_connection_kind(connection_kind, interface)
                and interface_role_compatible(interface, desired_role)
                and interface_hint_matches(interface, hint)
            ):
                return interface, False

    connection_blob = text_blob(
        hint,
        connection.get("label"), connection.get("interface"), connection.get("wire"), connection.get("description"),
        connection.get("from_pin"), connection.get("to_pin"), connection.get("kind"), connection.get("wire_kind"),
    )
    # An explicit endpoint hint is stronger than a generic family match, but
    # legacy prompts often provide a pin alias (G, SDA/SCL, RX2) instead of an
    # interface ID.  Score declared interfaces first and require a stronger
    # winner when a hint was present.  Only synthesize a new interface when no
    # declared interface is a convincing semantic match; this prevents both
    # VBAT_IN -> motor-output mistakes and duplicate MOSFET/I2C interfaces.
    candidates = []
    for interface in typed_interfaces:
        if not interface_allowed_for_connection_kind(connection_kind, interface):
            continue
        role_score = interface_role_score(interface, desired_role)
        if role_score <= -100:
            continue
        score = 0
        if interface_family(interface.get("kind")) == interface_family(connection_kind):
            score += 4
        if interface.get("kind") == connection_kind:
            score += 2
        score += role_score
        interface_tokens = set(re.findall(r"[a-z0-9+.#-]{2,}", text_blob(interface.get("id"), interface.get("name"), interface.get("protocol"), interface.get("medium"))))
        connection_tokens = set(re.findall(r"[a-z0-9+.#-]{2,}", connection_blob))
        score += min(len(interface_tokens & connection_tokens), 3)
        score += normalize_confidence(interface.get("confidence"), 0.5)
        candidates.append((score, interface))
    candidates.sort(key=lambda item: item[0], reverse=True)
    candidate_threshold = 6.5 if hint_id else 4.5
    if (
        candidates
        and candidates[0][0] >= candidate_threshold
        and (len(candidates) == 1 or candidates[0][0] > candidates[1][0])
    ):
        return candidates[0][1], False

    inferred_structural = connection_kind in {"mechanical", "spatial"}
    inferred_resource = connection_kind == "resource"
    inferred_from_hint = bool(hint_id) and connection_kind in GENERIC_INTERFACE_KINDS
    explicit_structural_endpoint = inferred_from_hint and inferred_structural
    inferred_endpoint = inferred_structural or inferred_resource or inferred_from_hint
    inferred_direction = inferred_interface_direction(connection_kind, endpoint) if inferred_endpoint else "unknown"
    inferred_name = hint if inferred_from_hint else (
        f"Inferred {connection_kind.replace('_', ' ')} interface"
        if inferred_endpoint else f"Unspecified {connection_kind.replace('_', ' ')} interface"
    )
    placeholder = {
        "id": clean_id(f"{component.get('id')}_{connection_kind}_{inferred_name}", "unspecified_interface"),
        "component_id": component.get("id"),
        "name": inferred_name,
        "family": connection_family_label(connection_kind),
        "interface_role": desired_role if desired_role != "unknown" else infer_interface_role(inferred_name, connection_kind, inferred_direction, component_kind(component), connection_blob),
        "direction": inferred_direction if inferred_endpoint else "unknown",
        "kind": connection_kind if connection_kind in GENERIC_INTERFACE_KINDS else "unknown",
        "medium": "",
        "protocol": "",
        "connector": "",
        "format": "",
        "supported_ranges": [],
        "required_properties": {},
        "provided_properties": {},
        "constraints": [],
        "confidence": 0.78 if explicit_structural_endpoint else (0.74 if inferred_from_hint else (0.62 if inferred_endpoint else 0.35)),
        "inferred": not explicit_structural_endpoint,
        "source": (
            "Normalized from an explicit structural connection endpoint hint."
            if explicit_structural_endpoint
            else "Inferred by normalization from an explicit connection endpoint hint."
            if inferred_from_hint
            else "Inferred by normalization from the connection kind and endpoint role."
            if inferred_endpoint
            else "Created by normalization because the connection did not identify a concrete endpoint interface."
        ),
        "uncertainty": [] if explicit_structural_endpoint else [{
            "id": clean_id(f"{component.get('id')}_{connection_kind}_endpoint_uncertain", "endpoint_uncertain"),
            "field": "connection_endpoint",
            "issue": "Endpoint interface was inferred by normalization and must be verified before buildability is claimed.",
            "evidence": connection_blob[:240],
        }],
    }
    typed_interfaces.append(placeholder)
    component["typed_interfaces"] = typed_interfaces
    return placeholder, not inferred_endpoint


def infer_connection_status(connection, from_interface, to_interface, from_uncertain=False, to_uncertain=False):
    status, evidence = evaluate_connection_compatibility(connection, from_interface, to_interface, from_uncertain, to_uncertain)
    connection["compatibility_evidence"] = evidence
    return status


def carry_forward_repeated_connection_hints(connection, previous_connection):
    if not previous_connection or not is_repetition_marker(connection_text(connection)):
        return connection
    for key in ["kind", "primary_kind", "wire_kind", "connection_type", "interface", "label", "from_pin", "to_pin", "wire"]:
        value = str(connection.get(key) or "")
        if not value.strip() or is_repetition_marker(value):
            previous_value = previous_connection.get(key)
            if previous_value is not None:
                connection[key] = previous_value
    if not str(connection.get("description") or "").strip():
        connection["description"] = str(previous_connection.get("description") or "")
    return connection


def enrich_connections_with_interfaces(connections, components):
    by_id = {component.get("id"): component for component in components if component.get("id")}
    enriched = []
    for index, connection in enumerate(connections):
        previous_connection = enriched[-1] if enriched else None
        connection = carry_forward_repeated_connection_hints(connection, previous_connection)
        from_component = by_id.get(connection.get("from"))
        to_component = by_id.get(connection.get("to"))
        if not from_component or not to_component:
            enriched.append(connection)
            continue

        kind = normalize_connection_kind_from_text(
            connection.get("kind") or connection.get("relationship_kind") or connection.get("wire_kind") or connection.get("connection_type") or connection.get("interface"),
            connection,
        )
        connection["kind"] = kind
        connection["primary_kind"] = kind
        connection["direction"] = normalize_direction_value(connection.get("direction"), "output")
        connection["wire_kind"] = wire_kind_for_connection_kind(kind, connection)
        connection["from_component_id"] = connection.get("from")
        connection["to_component_id"] = connection.get("to")

        from_interface, from_uncertain = find_best_interface(from_component, connection, "from", kind)
        to_interface, to_uncertain = find_best_interface(to_component, connection, "to", kind)
        # Preserve the model's raw endpoint text for diagnostics, but expose
        # only component-owned canonical IDs to all downstream validators.
        raw_source_hint = str(
            connection.get("source_interface_id")
            or connection.get("from_interface_id")
            or ""
        )
        raw_target_hint = str(
            connection.get("target_interface_id")
            or connection.get("to_interface_id")
            or ""
        )
        connection["source_interface_hint"] = raw_source_hint
        connection["target_interface_hint"] = raw_target_hint
        connection["from_interface_id"] = from_interface.get("id")
        connection["to_interface_id"] = to_interface.get("id")
        connection["source_interface_id"] = from_interface.get("id")
        connection["target_interface_id"] = to_interface.get("id")
        connection["source_interface_explicit"] = bool(raw_source_hint)
        connection["target_interface_explicit"] = bool(raw_target_hint)
        connection["from_interface"] = from_interface.get("name")
        connection["to_interface"] = to_interface.get("name")
        connection["compatibility_status"] = infer_connection_status(connection, from_interface, to_interface, from_uncertain, to_uncertain)
        connection["confidence"] = normalize_confidence(connection.get("confidence"), min(
            normalize_confidence(from_interface.get("confidence"), 0.5),
            normalize_confidence(to_interface.get("confidence"), 0.5),
        ))
        connection["assumptions"] = [str(item) for item in as_list(connection.get("assumptions"))]
        if connection["compatibility_status"] == "compatible":
            connection["reason"] = str(connection.get("reason") or "Endpoint families, directions, and structured constraints do not conflict.")
        elif connection["compatibility_status"] == "incompatible":
            conflict = interface_constraints_conflict(kind, from_interface, to_interface)
            detail = f" {conflict[0]} differs ({conflict[1]} vs {conflict[2]})." if conflict else ""
            evidence = "; ".join(connection.get("compatibility_evidence") or [])
            connection["reason"] = str(connection.get("reason") or evidence or f"Interface constraints are incompatible.{detail}")
        else:
            evidence = "; ".join(connection.get("compatibility_evidence") or [])
            connection["reason"] = str(connection.get("reason") or evidence or "Endpoint interface compatibility is uncertain or unverified.")
        enriched.append(connection)
    return enriched

def coerce_mechanical_structure_edges(components, connections):
    by_id = {component.get("id"): component for component in components}

    for connection in connections:
        from_component = by_id.get(connection.get("from"))
        to_component = by_id.get(connection.get("to"))
        if not from_component or not to_component:
            continue

        from_kind = component_kind(from_component)
        to_kind = component_kind(to_component)
        text = connection_text(connection)
        explicit_edge_kinds = {
            str(connection.get(key) or "").strip().lower().replace(" ", "_")
            for key in ["kind", "primary_kind", "wire_kind", "connection_type"]
        }
        explicit_non_mechanical = bool(explicit_edge_kinds & {
            "resource", "power", "data", "signal", "control", "software_api",
            "human_interaction",
        })

        if not explicit_non_mechanical and "mechanical_structure" in {from_kind, to_kind} and has_any(text, [
            "mount", "mounted", "strap", "frame", "arm", "plate", "screw",
            "standoff", "bracket", "adapter", "mechanical", "center plate",
            "enclosure", "housing", "box", "speaker box", "speaker enclosure",
            "cutout", "panel", "jack hole", "acoustic", "baffle", "grill", "grille"
        ]):
            connection["wire_kind"] = "mechanical"
            connection["kind"] = "mechanical"
            connection["primary_kind"] = "mechanical"
            connection["connection_type"] = "mechanical"
            connection["direction"] = "structural"
            connection["from_pin"] = "mechanical mount"
            connection["to_pin"] = "mechanical mount"
            connection["source_pin"] = "mechanical mount"
            connection["target_pin"] = "mechanical mount"
            for key in (
                "from_interface_id", "to_interface_id", "source_interface_id", "target_interface_id",
                "from_interface", "to_interface", "source_interface", "target_interface",
            ):
                connection.pop(key, None)

    return connections

def connection_dedupe_key(connection):
    return tuple(str(connection.get(key) or "") for key in [
        "from", "to", "kind", "label", "interface", "wire_kind", "from_pin", "to_pin", "wire"
    ])


def component_group_key(component):
    return json.dumps({
        "label": normalize_short_text(component.get("label")),
        "type": normalize_short_text(component.get("type")),
        "part_id": clean_id(component.get("part_id"), ""),
        "role": normalize_short_text(component.get("role")),
        "voltage": normalize_short_text(component.get("voltage")),
        "interfaces": sorted(normalize_short_text(name) for name in legacy_interface_names(component.get("interfaces"))),
    }, sort_keys=True)


def connection_signature_for_component(connection, component_id):
    if connection.get("from") == component_id:
        other = connection.get("to")
        side = "from"
    elif connection.get("to") == component_id:
        other = connection.get("from")
        side = "to"
    else:
        return None
    return tuple(str(connection.get(key) or "") for key in ["kind", "wire_kind", "label", "interface"]) + (side, str(other or ""))


def group_repeated_components(components, connections):
    groups = {}
    for component in components:
        if component.get("quantity_expanded") or component.get("instance_index"):
            groups.setdefault(clean_id(component.get("id"), ""), [component])
        else:
            groups.setdefault(component_group_key(component), []).append(component)

    alias_map = {}
    kept = []
    for group in groups.values():
        if len(group) <= 1:
            kept.extend(group)
            continue
        signatures = []
        for component in group:
            cid = component.get("id")
            signatures.append(sorted(filter(None, [connection_signature_for_component(conn, cid) for conn in connections])))
        can_group = all(signature == signatures[0] for signature in signatures) or all(not signature for signature in signatures)
        if not can_group:
            for index, component in enumerate(group, start=1):
                component.setdefault("instance_index", index)
                kept.append(component)
            continue
        canonical = dict(group[0])
        canonical["quantity"] = sum(normalize_quantity_value(component.get("quantity"), 1) for component in group)
        canonical["grouped_component_ids"] = [component.get("id") for component in group if component.get("id")]
        canonical["grouped_instances"] = [component.get("label") or component.get("id") for component in group]
        canonical["label"] = strip_quantity_artifacts(canonical.get("label") or canonical.get("id"))
        canonical["graph_quantity"] = canonical["quantity"]
        canonical["active_quantity"] = canonical["quantity"]
        canonical["spare_quantity"] = 0
        canonical["aggregate_node"] = True
        canonical["quantity_role"] = "aggregate_active_units"
        kept.append(canonical)
        for component in group[1:]:
            if component.get("id"):
                alias_map[component["id"]] = canonical["id"]

    if alias_map:
        for connection in connections:
            if connection.get("from") in alias_map:
                connection["from"] = alias_map[connection.get("from")]
            if connection.get("to") in alias_map:
                connection["to"] = alias_map[connection.get("to")]
        deduped = []
        seen = set()
        for connection in connections:
            key = connection_dedupe_key(connection)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(connection)
        connections = deduped
    return kept, connections, alias_map

def connection_has_compatibility_evidence(connection):
    text = connection_text(connection)
    confidence = normalize_confidence(connection.get("confidence"), 0.7)

    if confidence < 0.7:
        return False

    if not connection.get("from_interface_id") or not connection.get("to_interface_id"):
        return False

    return has_any(text, [
        "compatible",
        "matches",
        "standard trs",
        "trs wiring",
        "tip",
        "ring",
        "sleeve",
        "line-level",
        "line level",
        "analog",
        "left",
        "right",
        "l-in",
        "r-in",
        "common ground",
        "ground reference",
        "requires 5v",
        "provides regulated 5v",
        "5v supply",
        "rated for 4ω",
        "rated for 4 ohm",
        "4ω loads",
        "4 ohm loads",
        "speakers are 4ω",
        "speakers are 4 ohm",
        "usb-a vbus",
        "vbus",
        "gnd",
        "sbus",
        "dshot",
        "pwm",
        "i2c",
        "spi",
        "uart",
    ])

def is_soft_inferred_interface(interface):
    if not isinstance(interface, dict):
        return False
    if not interface.get("inferred"):
        return False

    kind = str(interface.get("kind") or "").lower()
    confidence = normalize_confidence(interface.get("confidence"), 0.0)

    return kind in {
        "resource", "signal", "control", "data", "mechanical", "spatial"
    } and confidence >= 0.60

def component_uncertainty_has_validation_requirement(architecture, component_id, uncertainty):
    """Return True when a structured unresolved requirement already owns the issue.

    Component-level uncertainty is useful evidence, but surfacing it again when
    a validation requirement references the same component creates duplicate
    review cards.  The requirement is the better user-facing root cause because
    it includes the system-level constraint and the related parts.
    """
    uncertainty_text = str(
        uncertainty.get("issue") if isinstance(uncertainty, dict) else uncertainty
    ).lower()
    dimensions = {
        "voltage": ("voltage", "volt", "vbat", "5v", "3.3v", "rail"),
        "current": ("current", "amp", "rating", "bec", "regulator", "power budget"),
        "connector": ("connector", "sma", "rp-sma", "u.fl", "ufl", "mmcx", "pigtail"),
        "interface": ("interface", "protocol", "uart", "sbus", "can", "spi", "i2c", "pin", "pad"),
        "mechanical": ("mount", "clearance", "fit", "spacing", "mechanical"),
    }
    uncertainty_dimensions = {
        name for name, terms in dimensions.items()
        if any(term in uncertainty_text for term in terms)
    }

    for requirement in as_list(architecture.get("validation_requirements")):
        if not isinstance(requirement, dict):
            continue
        if str(requirement.get("status") or "").lower() not in {"missing", "failed", "needs_datasheet"}:
            continue
        if component_id not in set(as_list(requirement.get("related_component_ids"))):
            continue
        requirement_text = text_blob(requirement.get("requirement"), requirement.get("reason"))
        requirement_dimensions = {
            name for name, terms in dimensions.items()
            if any(term in requirement_text for term in terms)
        }
        if not uncertainty_dimensions or uncertainty_dimensions & requirement_dimensions:
            return True
    return False


def validate_interface_model(architecture):
    issues = []
    components = architecture.get("components", [])
    by_id = component_by_id(architecture)
    for component in components:
        label = component.get("label") or component.get("id") or "unnamed component"
        typed_interfaces = as_list(component.get("typed_interfaces"))
        if not typed_interfaces:
            issues.append(f"Interface model incomplete: {label} has no typed interfaces.")
        used_interface_ids = {
            connection.get("from_interface_id")
            for connection in architecture.get("connections", [])
            if connection.get("from") == component.get("id")
        } | {
            connection.get("to_interface_id")
            for connection in architecture.get("connections", [])
            if connection.get("to") == component.get("id")
        }
        for interface in typed_interfaces:
            if not isinstance(interface, dict):
                continue
            interface_id = interface.get("id")
            if interface_id not in used_interface_ids:
                continue
            confidence = normalize_confidence(interface.get("confidence"), 0.7)
            if interface.get("kind") == "unknown" or confidence < 0.55:
                issues.append(
                    f"Interface uncertainty unresolved: {label}:{interface.get('name') or interface_id} has unknown kind, direction, or low confidence. "
                    "Resolve by identifying the exact endpoint interface, direction, and compatible constraints."
                )
            for uncertainty in as_list(interface.get("uncertainty")):
                if uncertainty:
                    if is_soft_inferred_interface(interface):
                        continue
                    issue = uncertainty.get("issue") if isinstance(uncertainty, dict) else uncertainty
                    issues.append(f"Interface uncertainty unresolved: {label}:{interface.get('name') or interface_id} - {issue}")
        if component_kind(component) not in {"support", "passive", "external_tool"}:
            for capability in as_list(component.get("capabilities")):
                if not isinstance(capability, dict):
                    continue

                cap_name = normalize_short_text(capability.get("name") or capability.get("id"))
                cap_kind = normalize_short_text(capability.get("kind"))
                confidence = normalize_confidence(capability.get("confidence"), 0.7)

                # Do not let placeholder capability objects create structural failures.
                if cap_name in {"unknown", "n/a", "na", "unspecified", ""} or cap_kind == "unknown":
                    continue

                if confidence < 0.55:
                    issues.append(
                        f"Capability review needed: {label} has low-confidence capability {capability.get('name') or capability.get('id')}."
                    )
        for uncertainty in as_list(component.get("uncertainty")):
            if uncertainty and not component_uncertainty_has_validation_requirement(
                architecture,
                component.get("id"),
                uncertainty,
            ):
                issues.append(f"Component uncertainty unresolved: {label} - {uncertainty.get('issue') if isinstance(uncertainty, dict) else uncertainty}")

    for connection in architecture.get("connections", []):
        label = connection.get("label") or connection.get("id") or "connection"
        from_component = by_id.get(connection.get("from"))
        to_component = by_id.get(connection.get("to"))
        if not from_component or not to_component:
            continue

        kind = connection.get("kind") or "unknown"

        if isinstance(kind, list) or "/" in str(kind):
            issues.append(f"Connection kind invalid: {label} must have exactly one primary relationship kind.")

        if kind not in GENERIC_CONNECTION_KINDS:
            issues.append(f"Connection kind unknown: {label} does not declare a supported primary relationship kind.")

        if not connection.get("from_interface_id") or not connection.get("to_interface_id"):
            issues.append(f"Interface endpoint missing: {label} must connect specific component interfaces, not only component ids.")

        status = normalize_compatibility_status(connection.get("compatibility_status")) or "unverified"

        if status == "incompatible":
            issues.append(
                f"Interface compatibility {status}: {label} connects {from_component.get('label')}:{connection.get('from_interface') or connection.get('from_interface_id')} "
                f"to {to_component.get('label')}:{connection.get('to_interface') or connection.get('to_interface_id')}. "
                f"Why it matters: this relationship cannot be treated as verified until compatible endpoint data is known. "
                f"Resolve by checking interface kind, direction, and same-dimension constraints. {connection.get('reason') or ''}".strip()
            )
        elif status in {"unverified", "uncertain"}:
            interface_ids = normalize_short_text(
                f"{connection.get('from_interface_id') or ''} {connection.get('to_interface_id') or ''}"
            )
            # A deliberately inferred placeholder is useful for drawing the
            # graph, but it is not evidence that the physical endpoints are
            # compatible.  Keep this as verification rather than a blocker.
            if has_any(interface_ids, ["unknown", "unspecified", "placeholder"]):
                issues.append(
                    f"Interface compatibility unverified: {label} uses one or more inferred endpoint interfaces; confirm the exact pinout and electrical constraints."
                )
    return list(dict.fromkeys(issues))

def parse_material_quantity(value, default=1):
    if isinstance(value, bool):
        return default

    if isinstance(value, (int, float)):
        return max(int(value), 1)

    text = str(value or "").strip().lower()

    if not text:
        return default

    # Do not parse dimensions as quantities.
    if re.match(
        r"^\d+(?:\.\d+)?\s*[x×]\s*\d+(?:\.\d+)?",
        text,
    ):
        return default

    # Prefer an explicitly stated total.
    total_match = re.search(
        r"\b(\d+)\s*"
        r"(?:pcs?|pieces?|units?|props?|motors?|speakers?|cells?)"
        r"\s+total\b",
        text,
    )

    if total_match:
        return max(int(total_match.group(1)), 1)

    parenthetical_count = re.search(
        r"\(\s*(\d+)\s*"
        r"(?:pcs?|pieces?|units?|props?|motors?|speakers?|cells?)\b",
        text,
    )

    if parenthetical_count:
        return max(int(parenthetical_count.group(1)), 1)

    leading_match = re.match(
        r"^\s*(\d+)\s*"
        r"(?:x|sets?|packs?|pairs?|pcs?|pieces?|units?)?\b",
        text,
    )

    if leading_match:
        return max(int(leading_match.group(1)), 1)

    return default


def parse_material_quantity_semantics(value, context="", default=1):
    """Return purchase/package quantity separately from physical unit count.

    Examples:
      ``2 sets (4 CW and 4 CCW propellers)`` -> two purchased sets, eight
      physical propellers, four per set.
      ``1 pack of 10 headers`` -> one purchased pack, ten physical headers.
    """
    value_text = str(value or "").strip().lower()
    context_text = str(context or "").strip().lower()
    # material_text(...) usually already contains the quantity string.  Avoid
    # concatenating the same phrase twice, which would turn "4 CW and 4 CCW"
    # into a false total of sixteen pieces.
    text = value_text
    if context_text and value_text not in context_text:
        text = f"{value_text} {context_text}".strip()
    elif context_text:
        text = context_text

    purchase_quantity = parse_material_quantity(value, default=default)
    quantity_unit = "unit"

    leading = re.match(r"^\s*\d+\s*(sets?|packs?|pairs?|pcs?|pieces?|units?)\b", str(value or "").strip(), flags=re.IGNORECASE)
    if leading:
        raw_unit = leading.group(1).lower()
        quantity_unit = {
            "set": "set", "sets": "set",
            "pack": "pack", "packs": "pack",
            "pair": "pair", "pairs": "pair",
            "pc": "piece", "pcs": "piece",
            "piece": "piece", "pieces": "piece",
            "unit": "unit", "units": "unit",
        }.get(raw_unit, "unit")
    elif re.search(r"\b(?:complete|full|matched)?\s*sets?\b", context_text, flags=re.IGNORECASE):
        # The numeric quantity is often emitted separately from the package
        # noun, for example quantity=2 with notes="Two complete sets" or an
        # exact part ending in "Propeller Set".  Preserve purchase-package
        # semantics instead of treating the two packages as two propellers.
        quantity_unit = "set"
    elif re.search(r"\bpacks?\b", context_text, flags=re.IGNORECASE):
        quantity_unit = "pack"
    elif re.search(r"\bpairs?\b", context_text, flags=re.IGNORECASE):
        quantity_unit = "pair"

    total_unit_quantity = 0

    # Directional pairs are often written as "4 CW and 4 CCW".  Sum both
    # counts because they describe physical pieces, not package count.
    directional_source = value_text or text
    directional_counts = [
        int(match.group(1))
        for match in re.finditer(r"\b(\d+)\s*(?:cw|ccw)\b", directional_source, flags=re.IGNORECASE)
    ]
    if len(directional_counts) < 2 and context_text:
        directional_counts = [
            int(match.group(1))
            for match in re.finditer(r"\b(\d+)\s*(?:cw|ccw)\b", context_text, flags=re.IGNORECASE)
        ]
    if len(directional_counts) >= 2:
        total_unit_quantity = sum(directional_counts[:2])

    if not total_unit_quantity:
        total_match = re.search(
            r"\b(?:total|contains?|includes?|pack of|set of)\s*(\d+)\s*"
            r"(?:pcs?|pieces?|units?|props?|propellers?|motors?|headers?|cells?)\b",
            text,
            flags=re.IGNORECASE,
        ) or re.search(
            r"\b(\d+)\s*(?:pcs?|pieces?|units?|props?|propellers?|motors?|headers?|cells?)\s+total\b",
            text,
            flags=re.IGNORECASE,
        ) or re.search(
            r"\(\s*(\d+)\s*(?:pcs?|pieces?|units?|props?|propellers?|motors?|headers?|cells?)\s*\)",
            text,
            flags=re.IGNORECASE,
        )
        if total_match:
            total_unit_quantity = int(total_match.group(1))

    if not total_unit_quantity:
        number_words = {
            "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
            "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
        }
        word_total = re.search(
            r"\b(?:contains?|includes?|provides?|total(?: of)?)\s+"
            r"(one|two|three|four|five|six|seven|eight|nine|ten|twelve)\s+"
            r"(?:pcs?|pieces?|units?|props?|propellers?|motors?|speakers?|cells?)\b",
            text,
            flags=re.IGNORECASE,
        )
        if word_total:
            total_unit_quantity = number_words.get(word_total.group(1).lower(), 0)

    if quantity_unit == "pair" and not total_unit_quantity:
        total_unit_quantity = purchase_quantity * 2
    elif quantity_unit in {"piece", "unit"} and not total_unit_quantity:
        total_unit_quantity = purchase_quantity

    units_per_package = 1
    if total_unit_quantity and purchase_quantity:
        units_per_package = max(int((total_unit_quantity + purchase_quantity - 1) / purchase_quantity), 1)
    elif quantity_unit in {"set", "pack"}:
        units_per_package = 1

    return {
        "purchase_quantity": max(purchase_quantity, 1),
        "quantity_unit": quantity_unit,
        "units_per_package": max(units_per_package, 1),
        "total_unit_quantity": max(total_unit_quantity, purchase_quantity),
    }

def parse_functional_capacity(*values):
    """Return channel/port/position capacity without confusing it with units."""
    text = " ".join(str(value or "") for value in values)
    candidates = []
    for match in re.finditer(
        r"\b(\d+)\s*(?:-| )?(?:channel|port|position|way|zone|input|output)s?\b|"
        r"\b(?:channel|port|position|way|zone|input|output)s?\s*(?:count|capacity)?\s*[:=]?\s*(\d+)\b",
        text,
        flags=re.IGNORECASE,
    ):
        raw = match.group(1) or match.group(2)
        try:
            candidates.append(int(raw))
        except (TypeError, ValueError):
            pass
    number_words = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
        "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
    }
    for match in re.finditer(
        r"\b(one|two|three|four|five|six|seven|eight|nine|ten|twelve)[ -]"
        r"(?:channel|port|position|way|zone|input|output)s?\b",
        text,
        flags=re.IGNORECASE,
    ):
        candidates.append(number_words[match.group(1).lower()])
    return max(candidates) if candidates else 0


def normalize_material(material, index):
    if not isinstance(material, dict):
        material = {"name": str(material)}
    else:
        material = salvage_legacy_material_evidence(dict(material))

    material_id = clean_id(material.get("id") or material.get("name") or f"material_{index + 1}")
    quantity_semantics = parse_material_quantity_semantics(
        material.get("quantity"),
        material_text(material),
        default=1,
    )
    quantity = quantity_semantics["purchase_quantity"]
    functional_capacity = max(
        normalize_nonnegative_quantity(material.get("functional_capacity"), 0),
        normalize_nonnegative_quantity(material.get("channel_count"), 0),
        normalize_nonnegative_quantity(material.get("port_count"), 0),
        normalize_nonnegative_quantity(material.get("position_count"), 0),
        parse_functional_capacity(
            material.get("name"), material.get("exact_part"), material.get("notes"), material.get("why")
        ),
    )

    text_quantity = max(
        quantity_artifact_value(material.get("name")) or 0,
        quantity_artifact_value(material.get("exact_part")) or 0,
        quantity_artifact_value(material.get("notes")) or 0,
    )
    if text_quantity > quantity:
        quantity = text_quantity
    spare_quantity = normalize_nonnegative_quantity(material.get("spare_quantity"), 0)
    active_quantity = normalize_nonnegative_quantity(
        material.get("active_quantity"),
        max(quantity - spare_quantity, 0),
    )

    if material.get("exact_part"):
        material["exact_part"] = strip_noncritical_equivalent_language(material.get("exact_part"))

    if material.get("name"):
        material["name"] = strip_noncritical_equivalent_language(material.get("name"))

    if normalize_selected_status(material.get("selected_status"), material, []) in {"", "selected"}:
        material["name"] = sanitize_selected_exact_part_text(material.get("name"))
        material["exact_part"] = sanitize_selected_exact_part_text(material.get("exact_part"))

    alternatives = material_alternative_options(material)
    selected_status = normalize_selected_status(material.get("selected_status"), material, alternatives)
    uncertainty = [item for item in as_list(material.get("uncertainty")) if item]
    if alternatives and not uncertainty:
        uncertainty.append({
            "field": "bom_item",
            "issue": "Material line contains mutually exclusive or non-exact alternatives.",
            "evidence": str(material.get("exact_part") or material.get("name") or "")[:240],
        })
    if selected_status == "uncertain" and not uncertainty:
        uncertainty.append({
            "field": "bom_item",
            "issue": "Selected material is unresolved and must be chosen before buildability is verified.",
            "evidence": material_text_for_bom(material)[:240],
        })

    part_search_query = str(material.get("part_search_query") or "").strip()
    # A selection requirement is intentionally not an exact physical product.
    # Preserve that distinction through compatibility normalization instead of
    # silently replacing an empty exact_part with the display name.
    if part_search_query and not str(material.get("exact_part") or "").strip():
        normalized_exact_part = ""
    else:
        normalized_exact_part = strip_quantity_artifacts(
            strip_noncritical_equivalent_language(material.get("exact_part") or material.get("name") or "")
        )

    verification_status = str(material.get("verification_status") or "").strip().lower().replace(" ", "_")
    if verification_status not in {"verified", "unverified", "uncertain", "rejected", "external"}:
        if selected_status == "external":
            verification_status = "external"
        else:
            verification_status = "uncertain" if uncertainty or selected_status in {"uncertain", "alternative"} else "unverified"

    return {
        "id": material_id,
        # Canonical compiler identity and causal traceability are authority
        # fields, not presentation metadata. The compatibility normalizer must
        # preserve them instead of reconstructing identity or intent from text.
        "canonical_bom_item_id": clean_id(material.get("canonical_bom_item_id"), ""),
        "physical_identity_id": clean_id(material.get("physical_identity_id"), ""),
        "traceability_paths": deepcopy([
            item for item in as_list(material.get("traceability_paths"))
            if isinstance(item, dict)
        ]),
        "physical_component_ids": list(dict.fromkeys(
            clean_id(value, "")
            for value in as_list(material.get("physical_component_ids"))
            if clean_id(value, "")
        )),
        "name": strip_quantity_artifacts(material.get("name") or material_id),
        "category": str(material.get("category") or "Other"),
        "quantity": max(quantity, 1),
        "quantity_unit": str(material.get("quantity_unit") or quantity_semantics["quantity_unit"]),
        "units_per_package": normalize_quantity_value(
            material.get("units_per_package") or material.get("units_per_set") or quantity_semantics["units_per_package"],
            quantity_semantics["units_per_package"],
        ),
        "total_unit_quantity": normalize_quantity_value(
            material.get("total_unit_quantity") or quantity_semantics["total_unit_quantity"],
            quantity_semantics["total_unit_quantity"],
        ),
        "bom_quantity": max(normalize_quantity_value(material.get("bom_quantity") or quantity, quantity), 1),
        "active_quantity": active_quantity,
        "graph_quantity": normalize_quantity_value(material.get("graph_quantity") or active_quantity or quantity, 1),
        "spare_quantity": spare_quantity,
        "aggregate_node": bool(material.get("aggregate_node", active_quantity > 1 or functional_capacity > 1)),
        "functional_capacity": functional_capacity,
        "channel_count": normalize_nonnegative_quantity(material.get("channel_count"), 0),
        "port_count": normalize_nonnegative_quantity(material.get("port_count"), 0),
        "position_count": normalize_nonnegative_quantity(material.get("position_count"), 0),
        "quantity_role": str(material.get("quantity_role") or ("functional_channels" if functional_capacity > 1 and quantity == 1 else "spares_included" if spare_quantity else "active_units")),
        "required": bool(material.get("required", selected_status in {"selected", "external"})),
        "exact_part": normalized_exact_part,
        "part_search_query": part_search_query,
        "selection_policy": str(material.get("selection_policy") or ((material.get("component_requirement") or {}).get("selection_policy") if isinstance(material.get("component_requirement"), dict) else "")).strip(),
        "preferred_candidates": deepcopy([item for item in as_list(material.get("preferred_candidates")) if isinstance(item, dict)]),
        "hard_constraints": deepcopy(material.get("hard_constraints") if isinstance(material.get("hard_constraints"), (dict, list)) else []),
        "soft_constraints": deepcopy(material.get("soft_constraints") if isinstance(material.get("soft_constraints"), (dict, list)) else []),
        "required_proof": deepcopy([item for item in as_list(material.get("required_proof") or material.get("proof_requirements")) if isinstance(item, (dict, str))]),
        "proof_requirements": deepcopy([item for item in as_list(material.get("proof_requirements") or material.get("required_proof")) if isinstance(item, (dict, str))]),
        "taxonomy": str(material.get("taxonomy") or material.get("component_class") or material.get("category") or "").strip(),
        "component_class": str(material.get("component_class") or material.get("taxonomy") or material.get("category") or "").strip(),
        "component_requirement": deepcopy(dict(material.get("component_requirement"))) if isinstance(material.get("component_requirement"), dict) else {},
        "manufacturer": str(material.get("manufacturer") or "").strip(),
        "mpn": str(material.get("mpn") or material.get("manufacturer_part_number") or material.get("part_number") or "").strip(),
        "manufacturer_part_number": str(material.get("manufacturer_part_number") or material.get("mpn") or material.get("part_number") or "").strip(),
        "model": str(material.get("model") or material.get("model_number") or "").strip(),
        "model_number": str(material.get("model_number") or material.get("model") or "").strip(),
        "part_number": str(material.get("part_number") or material.get("mpn") or material.get("manufacturer_part_number") or "").strip(),
        "product": str(material.get("product") or "").strip(),
        "product_name": str(material.get("product_name") or "").strip(),
        "product_family": str(material.get("product_family") or "").strip(),
        "package_variant": str(material.get("package_variant") or "").strip(),
        "orderable_variant": str(material.get("orderable_variant") or "").strip(),
        "implementation_level": str(material.get("implementation_level") or "").strip(),
        "user_locked_identity": bool(material.get("user_locked_identity")),
        "display_description": str(material.get("display_description") or material.get("why") or "").strip(),
        "normalized_identity": normalize_architecture_identity({
            **material,
            "exact_part": normalized_exact_part,
            "part_search_query": part_search_query,
        }),
        # Budget fields are architecture evidence, not display-only prose.
        # Preserve them through normalization so mass/cost constraints can be
        # evaluated without pretending that a budget is a physical component.
        "unit_mass_g": property_numeric_value(
            material.get("unit_mass_g")
            if material.get("unit_mass_g") not in (None, "")
            else material.get("mass_g") or material.get("weight_g")
        ),
        "extended_mass_g": property_numeric_value(
            material.get("extended_mass_g")
            if material.get("extended_mass_g") not in (None, "")
            else material.get("total_mass_g")
        ),
        "unit_cost_usd": property_numeric_value(
            material.get("unit_cost_usd")
            if material.get("unit_cost_usd") not in (None, "")
            else material.get("cost_usd") or material.get("unit_price_usd")
        ),
        "extended_cost_usd": property_numeric_value(
            material.get("extended_cost_usd")
            if material.get("extended_cost_usd") not in (None, "")
            else material.get("total_cost_usd")
        ),
        "why": str(material.get("why") or ""),
        "notes": str(material.get("notes") or ""),
        "selected_status": selected_status,
        "alternatives": alternatives,
        "uncertainty": uncertainty,
        "verification_status": verification_status,
        "selection_options": deepcopy(as_list(material.get("selection_options"))),
        "selection_basis": str(material.get("selection_basis") or ""),
        "provisional_selection": bool(material.get("provisional_selection")),
        "generic_topology_valid": bool(material.get("generic_topology_valid")),
        "safe_generic_graph": bool(material.get("safe_generic_graph")),
        "alternatives_require_different_topologies": bool(material.get("alternatives_require_different_topologies")),
        "mutually_exclusive_topology": bool(material.get("mutually_exclusive_topology")),
        "topology_compatibility": str(material.get("topology_compatibility") or ""),
        "normalized_specs": normalized_specs_from_text(material_text(material), material.get("normalized_specs") if isinstance(material, dict) else None),
        "requirement_ids": list(dict.fromkeys(
            clean_id(value, "")
            for value in as_list(material.get("requirement_ids"))
            if clean_id(value, "")
        )),
        **normalized_material_evidence_contract(material),
    }


def normalize_component(component, index, material_aliases):
    if not isinstance(component, dict):
        component = {"label": str(component)}

    raw_id = component.get("id") or component.get("label") or component.get("name") or f"component_{index + 1}"
    component_id = clean_id(raw_id)

    raw_part_id = clean_id(
        component.get("canonical_bom_item_id")
        or component.get("part_id")
        or component.get("bom_part_id")
        or component.get("bom_item_id")
        or component.get("_source_material_id"),
        "",
    )
    part_id = material_aliases.get(raw_part_id, raw_part_id)

    if not part_id:
        # The typed schema requires component -> BOM identity, but a long model
        # response may omit part_id while repeating the exact selected part as
        # the component label/name. Recover only a unique deterministic match;
        # ambiguous matches remain visible for review rather than being guessed.
        identity_candidates = {
            clean_id(component.get(field), "")
            for field in ("label", "name", "exact_part", "part_number", "model")
            if clean_id(component.get(field), "")
        }
        exact_matches = {
            material_aliases[candidate]
            for candidate in identity_candidates
            if candidate in material_aliases
        }
        if len(exact_matches) == 1:
            part_id = next(iter(exact_matches))
        else:
            fuzzy_matches = {
                material_id
                for alias, material_id in material_aliases.items()
                if len(alias) >= 7
                and any(len(candidate) >= 7 and (alias in candidate or candidate in alias) for candidate in identity_candidates)
            }
            if len(fuzzy_matches) == 1:
                part_id = next(iter(fuzzy_matches))

    quantity_expanded = bool(component.get("quantity_expanded") or component.get("is_instance"))
    raw_bom_part_id = component.get("canonical_bom_item_id") or component.get("bom_part_id") or component.get("bom_item_id") or component.get("_source_material_id") or part_id or raw_part_id
    source_material_id = material_aliases.get(clean_id(raw_bom_part_id, ""), clean_id(raw_bom_part_id, ""))
    bom_part_id = source_material_id

    graph_represents_material = bool(
        component.get("graph_represents_material")
        or component.get("represents_bom_material")
        or component.get("represents_material")
    )

    if quantity_expanded and not graph_represents_material:
        part_id = component_id
        bom_part_id = component_id

    legacy_interfaces = legacy_interface_names(component.get("interfaces"))
    component_quantity = normalize_quantity_value(component.get("quantity"), 1)
    spare_quantity = normalize_nonnegative_quantity(component.get("spare_quantity"), 0)
    raw_graph_quantity = component.get("graph_quantity")
    active_quantity = normalize_nonnegative_quantity(
        component.get("active_quantity"),
        normalize_quantity_value(raw_graph_quantity, 1) if raw_graph_quantity is not None else max(component_quantity - spare_quantity, 0),
    )
    graph_quantity = normalize_quantity_value(raw_graph_quantity or active_quantity or component_quantity, 1)
    normalized = {
        "id": component_id,
        "label": strip_quantity_artifacts(component.get("label") or component.get("name") or component_id),
        "name": strip_quantity_artifacts(component.get("name") or component.get("label") or component_id),
        "type": str(component.get("type") or "Other"),
        "category": str(component.get("category") or component.get("type") or "Other"),
        "layer": str(component.get("layer") or "other"),
        "role": str(component.get("role") or ""),
        "description": str(component.get("description") or component.get("role") or ""),
        "exact_part": str(component.get("exact_part") or "").strip(),
        "part_search_query": str(component.get("part_search_query") or "").strip(),
        "selection_policy": str(component.get("selection_policy") or ((component.get("component_requirement") or {}).get("selection_policy") if isinstance(component.get("component_requirement"), dict) else "")).strip(),
        "preferred_candidates": deepcopy([item for item in as_list(component.get("preferred_candidates")) if isinstance(item, dict)]),
        "selection_constraints": deepcopy(dict(component.get("selection_constraints"))) if isinstance(component.get("selection_constraints"), dict) else {},
        "hard_constraints": deepcopy(component.get("hard_constraints") if isinstance(component.get("hard_constraints"), (dict, list)) else []),
        "soft_constraints": deepcopy(component.get("soft_constraints") if isinstance(component.get("soft_constraints"), (dict, list)) else []),
        "required_proof": deepcopy([item for item in as_list(component.get("required_proof") or component.get("proof_requirements")) if isinstance(item, (dict, str))]),
        "proof_requirements": deepcopy([item for item in as_list(component.get("proof_requirements") or component.get("required_proof")) if isinstance(item, (dict, str))]),
        "taxonomy": str(component.get("taxonomy") or component.get("component_class") or component.get("type") or "").strip(),
        "component_class": str(component.get("component_class") or component.get("taxonomy") or component.get("type") or "").strip(),
        "component_requirement": deepcopy(dict(component.get("component_requirement"))) if isinstance(component.get("component_requirement"), dict) else {},
        "manufacturer": str(component.get("manufacturer") or "").strip(),
        "mpn": str(component.get("mpn") or component.get("manufacturer_part_number") or component.get("part_number") or "").strip(),
        "manufacturer_part_number": str(component.get("manufacturer_part_number") or component.get("mpn") or component.get("part_number") or "").strip(),
        "model": str(component.get("model") or component.get("model_number") or "").strip(),
        "model_number": str(component.get("model_number") or component.get("model") or "").strip(),
        "part_number": str(component.get("part_number") or component.get("mpn") or component.get("manufacturer_part_number") or "").strip(),
        "product": str(component.get("product") or "").strip(),
        "product_name": str(component.get("product_name") or "").strip(),
        "product_family": str(component.get("product_family") or "").strip(),
        "package_variant": str(component.get("package_variant") or "").strip(),
        "orderable_variant": str(component.get("orderable_variant") or "").strip(),
        "implementation_level": str(component.get("implementation_level") or "").strip(),
        "user_locked_identity": bool(component.get("user_locked_identity")),
        "display_description": str(component.get("display_description") or component.get("description") or component.get("role") or "").strip(),
        "normalized_identity": normalize_architecture_identity(component),
        "quantity": component_quantity,
        "bom_quantity": normalize_quantity_value(component.get("bom_quantity") or component_quantity, component_quantity),
        "active_quantity": active_quantity,
        "spare_quantity": spare_quantity,
        "aggregate_node": bool(component.get("aggregate_node", graph_quantity > 1 or active_quantity > 1 or normalize_nonnegative_quantity(component.get("channel_count"), 0) > 1 or normalize_nonnegative_quantity(component.get("port_count"), 0) > 1)),
        "functional_multiplicity": max(
            normalize_nonnegative_quantity(component.get("functional_multiplicity"), 0),
            normalize_nonnegative_quantity(component.get("channel_count"), 0),
            normalize_nonnegative_quantity(component.get("port_count"), 0),
            parse_functional_capacity(component.get("label"), component.get("name"), component.get("description")),
        ),
        "channel_count": normalize_nonnegative_quantity(component.get("channel_count"), 0),
        "port_count": normalize_nonnegative_quantity(component.get("port_count"), 0),
        "quantity_role": str(component.get("quantity_role") or ("functional_channels" if max(normalize_nonnegative_quantity(component.get("channel_count"), 0), normalize_nonnegative_quantity(component.get("port_count"), 0)) > 1 else "spares_included" if spare_quantity else "active_units")),
        "selected_status": normalize_selected_status(component.get("selected_status"), component),
        "part_id": part_id,
        "bom_part_id": bom_part_id,
        "canonical_bom_item_id": clean_id(component.get("canonical_bom_item_id"), ""),
        "canonical_role": str(component.get("canonical_role") or ""),
        "canonical_role_evidence": deepcopy(component.get("canonical_role_evidence"))
        if isinstance(component.get("canonical_role_evidence"), dict)
        else {},
        "traceability_paths": deepcopy([
            item for item in as_list(component.get("traceability_paths"))
            if isinstance(item, dict)
        ]),
        "physical_instance_representation": deepcopy(component.get("physical_instance_representation"))
        if isinstance(component.get("physical_instance_representation"), dict)
        else {},
        "_source_material_id": source_material_id,
        "quantity_expanded": quantity_expanded,
        "graph_represents_material": graph_represents_material,
        "graph_quantity": graph_quantity,
        "instance_index": component.get("instance_index"),
        "direction": component.get("direction"),
        "voltage": str(component.get("voltage") or ""),
        "interfaces": legacy_interfaces,
        "pins": [str(item) for item in as_list(component.get("pins"))],
        "constraints": normalize_constraint_list(component.get("constraints")),
        "assumptions": [str(item) for item in as_list(component.get("assumptions"))],
        "uncertainty": [item for item in as_list(component.get("uncertainty")) if item],
        "capability_details": [
            dict(item)
            for item in (
                as_list(component.get("capability_details"))
                + as_list(component.get("capabilities"))
            )
            if isinstance(item, dict)
        ],
        "electrical_capabilities": [
            str(item)
            for item in as_list(component.get("capabilities"))
            if isinstance(item, str) and str(item).strip()
        ] + [
            str(item)
            for item in as_list(component.get("electrical_capabilities"))
            if isinstance(item, str) and str(item).strip()
        ],
        "normalized_specs": normalized_specs_from_text(component_text(component), component.get("normalized_specs") if isinstance(component, dict) else None),
        "requirement_ids": list(dict.fromkeys(
            clean_id(value, "")
            for value in as_list(component.get("requirement_ids"))
            if clean_id(value, "")
        )),
        "requirement_quantities": deepcopy(component.get("requirement_quantities"))
        if isinstance(component.get("requirement_quantities"), dict)
        else {},
    }

    # The compatibility adapter must not erase explicit electrical evidence
    # before the typed engine sees it.  These values remain authoritative over
    # text-derived fallbacks and are deep-copied so normalization is isolated
    # from the model-response object.
    for field in (
        "normalized_category", "functional_role", "electrical_role",
        "voltage_domains", "power_requirements", "current_requirements",
        "nominal_voltage_v", "input_voltage_v", "output_voltage_v",
        "logic_voltage_v", "logic_level", "continuous_rating_a",
        "peak_rating_a", "continuous_current_a", "peak_current_a",
        "output_current_a", "input_current_a", "load_current_a",
        "estimated_current_a", "typical_current_a", "stall_current_a",
        "active", "live", "passive", "optional", "support_only",
        "tool_only", "mechanical_only", "self_powered", "render_in_graph",
        "requires_positive", "requires_return", "requires_positive_supply",
        "requires_ground", "requires_current_limiting", "usb_data_only",
        "requires_direction_control", "across_nets", "tool",
        "verification_status", "repair_provenance",
        "metadata", "fixture_metadata",
        "physical_part_id", "host_component_id", "internal_subcomponent",
        "embedded", "onboard", "connection_scope", "internal_powered",
        "pullups_provided", "provisional_selection", "battery_capacity_ah",
        "runtime_target_h", "design_target_continuous_rating_a",
        "design_target_peak_rating_a", "power_budget_assumption",
    ):
        if field in component:
            normalized[field] = deepcopy(component[field])

    semantic_kind = semantic_kind_override_from_text(component_text(normalized))

    # Keep concrete loads separate from the power stages that drive them.  A
    # motor commonly describes its operating voltage as "via H-bridge output"
    # or "from ESC channel 1".  Those neighboring-driver words are connection
    # evidence, not component identity, and must not turn the physical motor
    # into a Driver before the quality gate runs.  component_kind() already
    # performs the bounded identity-first check (id/label/name/part_id) and still
    # recognizes a real motor-driver/H-bridge whose own identity says so.
    identity_kind = component_kind(normalized)
    if semantic_kind == "driver" and identity_kind == "actuator":
        semantic_kind = "actuator"

    if semantic_kind:
        normalized["type"] = canonical_type_for_kind(semantic_kind)
        normalized["category"] = normalized["type"]
        normalized["layer"] = canonical_layer_for_kind(semantic_kind)

    normalized["typed_interfaces"] = normalize_component_interfaces({**component, **normalized})
    raw_capability_evidence = deepcopy(as_list(component.get("capabilities")))
    capability_details = normalize_component_capabilities({
        **normalized,
        "capabilities": raw_capability_evidence,
    })
    normalized["capability_details"] = capability_details
    # Keep the public compatibility field as the stable string vocabulary used
    # by both legacy callers and the typed engine.  Rich records remain in the
    # lossless capability_details field.
    normalized["capabilities"] = infer_capabilities({
        **normalized,
        "capabilities": raw_capability_evidence or capability_details,
    })
    if not normalized["uncertainty"]:
        normalized["uncertainty"].extend(
            uncertainty_entries_from_text(
                text_blob(
                    normalized.get("role"),
                    normalized.get("description"),
                    normalized.get("voltage"),
                    " ".join(normalized.get("interfaces", [])),
                ),
                "component",
            )
        )
    min_confidence = min([normalize_confidence(interface.get("confidence"), 0.72) for interface in normalized.get("typed_interfaces", [])] or [0.72])
    normalized["verification_status"] = normalize_verification_status(
        component.get("verification_status"),
        min_confidence,
        normalized.get("uncertainty"),
    )

    return normalized


def annotate_integrated_physical_components(components, connections):
    """Annotate functional blocks that live on one purchased physical part.

    The architecture graph may retain separate controller, regulator, radio,
    and driver roles for reasoning.  When those roles share one BoM part and
    the model explicitly describes them as internal/onboard/integrated, they
    are not separate externally wired devices.  Recording that fact prevents
    generic power/protocol rules and schematic conversion from demanding
    fictional external conductors.
    """
    by_part = {}
    for component in components:
        part_id = clean_id(
            component.get("physical_part_id")
            or component.get("part_id")
            or component.get("bom_part_id")
            or component.get("_source_material_id"),
            "",
        )
        if part_id:
            by_part.setdefault(part_id, []).append(component)

    connection_by_component = {}
    for connection in connections:
        for endpoint in (connection.get("from"), connection.get("to")):
            if endpoint:
                connection_by_component.setdefault(str(endpoint), []).append(connection)

    integrated_pattern = re.compile(
        r"\b(?:integrated|internal|on[ -]?board|embedded|same (?:pcb|board|module)|"
        r"all[ -]?in[ -]?one|aio|internal (?:trace|plane|copper|link|rail))\b",
        flags=re.IGNORECASE,
    )

    for part_id, group in by_part.items():
        if len(group) < 2:
            continue
        ids = {str(component.get("id") or "") for component in group}
        group_text = " ".join(component_text(component) for component in group)
        internal_edges = [
            connection for connection in connections
            if str(connection.get("from") or "") in ids
            and str(connection.get("to") or "") in ids
        ]
        edge_text = " ".join(connection_text(connection) for connection in internal_edges)
        explicit = any(
            component.get("internal_subcomponent") is True
            or component.get("embedded") is True
            or component.get("host_component_id")
            for component in group
        )
        if not (explicit or integrated_pattern.search(group_text) or integrated_pattern.search(edge_text)):
            continue

        def host_score(component):
            text = component_text(component)
            kind = component_kind(component)
            external_incident = sum(
                1 for connection in connection_by_component.get(str(component.get("id") or ""), [])
                if not ({str(connection.get("from") or ""), str(connection.get("to") or "")} <= ids)
            )
            return (
                8 if kind in {"controller", "computer"} else 0,
                5 if re.search(r"\b(?:board|module|controller|aio|system)\b", text, flags=re.IGNORECASE) else 0,
                external_incident,
                len(as_list(component.get("pins"))),
            )

        host = max(group, key=host_score)
        host_id = str(host.get("id") or "")
        member_ids = sorted(ids)
        host["physical_part_id"] = part_id
        host["integrated_member_ids"] = member_ids
        host["physical_component"] = True
        for component in group:
            component["physical_part_id"] = part_id
            if component is host:
                continue
            component["internal_subcomponent"] = True
            component["embedded"] = True
            component["host_component_id"] = host_id
            component["internal_powered"] = True

        for connection in internal_edges:
            connection["internal"] = True
            connection["connection_scope"] = "internal"
            connection.setdefault("render_in_schematic", False)

    return components, connections


def build_component_aliases(components):
    aliases = {}

    for component in components:
        for value in [
            component.get("id"),
            component.get("label"),
            component.get("part_id"),
            component.get("bom_part_id"),
            component.get("_source_material_id"),
        ]:
            cleaned = clean_id(value, "")
            if cleaned:
                aliases[cleaned] = component["id"]

    components_by_kind = {}

    for component in components:
        kind = component_kind(component)
        components_by_kind.setdefault(kind, []).append(component)

    # Only register generic aliases when there is exactly one candidate.
    # This prevents silently mapping an endpoint to the wrong source in
    # architectures containing multiple batteries or power inputs.
    power_sources = (
        components_by_kind.get("power_source", [])
        + components_by_kind.get("external_power_source", [])
    )

    if len(power_sources) == 1:
        source_id = power_sources[0]["id"]

        for alias in [
            "battery",
            "comp_battery",
            "c_battery",
            "battery_source",
            "main_battery",
            "lipo",
            "power_source",
            "main_power_source",
        ]:
            aliases[alias] = source_id

    power_modules = (
        components_by_kind.get("power_distribution", [])
        + components_by_kind.get("regulator", [])
    )

    if len(power_modules) == 1:
        module_id = power_modules[0]["id"]

        for alias in [
            "pdb",
            "power_module",
            "power_distribution",
            "bec",
            "regulator",
        ]:
            aliases[alias] = module_id

    controllers = components_by_kind.get("controller", [])

    if len(controllers) == 1:
        controller_id = controllers[0]["id"]

        for alias in [
            "fc",
            "comp_fc",
            "flight_controller",
            "controller",
            "pixhawk",
        ]:
            aliases[alias] = controller_id

    return aliases

def normalize_connection(connection, index, component_aliases):
    if not isinstance(connection, dict):
        connection = {"description": str(connection)}

    raw_from = connection.get("from") or connection.get("source") or connection.get("from_id") or connection.get("fromId") or connection.get("from_component_id")
    raw_to = connection.get("to") or connection.get("target") or connection.get("to_id") or connection.get("toId") or connection.get("to_component_id")

    from_id = component_aliases.get(clean_id(raw_from, ""), clean_id(raw_from, ""))
    to_id = component_aliases.get(clean_id(raw_to, ""), clean_id(raw_to, ""))
    kind = normalize_connection_kind_from_text(
        connection.get("kind") or connection.get("relationship_kind") or connection.get("wire_kind") or connection.get("wireKind") or connection.get("connection_type") or connection.get("edge_type") or connection.get("interface"),
        connection,
    )
    raw_protocol = connection.get("protocol") if "protocol" in connection else None
    raw_protocol_text = str(raw_protocol).strip() if raw_protocol not in (None, "") else ""
    # Canonicalize known protocol families while preserving genuinely custom
    # protocol names. This lets generated aliases such as "CRSF UART" retain
    # their domain detail in prose while the typed validator sees UART.
    protocol = (infer_protocol(raw_protocol_text) or raw_protocol_text or None)
    # Preserve explicit protocol metadata, but recover it from exact pins/nets
    # for data/control edges when the model omitted the field.  The previous
    # adapter intentionally kept protocol=None and thereby erased explicit
    # I2C_SCL/SDA, SPI, UART, and CAN evidence before the typed engine ran.
    preliminary_wire_kind = str(connection.get("wire_kind") or connection.get("wireKind") or "").lower()
    if protocol is None and kind not in {"resource", "mechanical", "spatial", "material"} and preliminary_wire_kind != "power":
        inferred_protocol = infer_protocol(
            connection.get("interface"), connection.get("label"), connection.get("wire"),
            connection.get("description"), connection.get("from_pin"), connection.get("to_pin"),
            connection.get("member_wires"),
        )
        protocol = inferred_protocol or None
    inferred_signal_roles = extract_signal_roles(
        connection.get("signal_role"), connection.get("label"), connection.get("interface"),
        connection.get("from_pin"), connection.get("to_pin"), connection.get("member_wires"),
        protocol=protocol or "",
    )

    normalized = {
        "id": clean_id(connection.get("id") or f"connection_{index + 1}"),
        "from": from_id,
        "to": to_id,
        "from_component_id": from_id,
        "to_component_id": to_id,
        "from_interface_id": str(connection.get("from_interface_id") or connection.get("fromInterfaceId") or ""),
        "to_interface_id": str(connection.get("to_interface_id") or connection.get("toInterfaceId") or ""),
        "source_interface_id": str(connection.get("source_interface_id") or connection.get("from_interface_id") or connection.get("fromInterfaceId") or ""),
        "target_interface_id": str(connection.get("target_interface_id") or connection.get("to_interface_id") or connection.get("toInterfaceId") or ""),
        "label": str(connection.get("label") or connection.get("interface") or kind.replace("_", " ").title() or "Connection"),
        "interface": str(connection.get("interface") or connection.get("label") or kind.replace("_", " ").title() or "Connection"),
        "kind": kind,
        "primary_kind": kind,
        "direction": normalize_direction_value(connection.get("direction"), "output"),
        "wire_kind": str(connection.get("wire_kind") or connection.get("wireKind") or ""),
        "connection_type": str(connection.get("connection_type") or connection.get("connectionType") or connection.get("edge_type") or connection.get("edgeType") or kind),
        "edge_style": str(connection.get("edge_style") or connection.get("edgeStyle") or ""),
        "from_pin": str(connection.get("from_pin") or connection.get("fromPin") or ""),
        "to_pin": str(connection.get("to_pin") or connection.get("toPin") or ""),
        "wire": str(connection.get("wire") or ""),
        "description": str(connection.get("description") or ""),
        "net_id": str(connection.get("net_id") or connection.get("netId") or ""),
        "bus_id": str(connection.get("bus_id") or connection.get("busId") or ""),
        "chip_select_id": str(connection.get("chip_select_id") or connection.get("chipSelectId") or connection.get("cs_id") or ""),
        "inactive_chip_select_state": str(connection.get("inactive_chip_select_state") or connection.get("inactiveChipSelectState") or ""),
        "compiler_owned_bus": bool(connection.get("compiler_owned_bus")),
        "net_name": str(connection.get("net_name") or connection.get("netName") or ""),
        "wire_label": str(connection.get("wire_label") or connection.get("wireLabel") or ""),
        "wire_role": str(connection.get("wire_role") or connection.get("wireRole") or ""),
        "from_terminal": str(connection.get("from_terminal") or connection.get("fromTerminal") or ""),
        "to_terminal": str(connection.get("to_terminal") or connection.get("toTerminal") or ""),
        "conductor_count": connection.get("conductor_count") or connection.get("conductorCount") or "",
        "physical_wire": str(connection.get("physical_wire") or connection.get("physicalWire") or ""),
        "color_hint": str(connection.get("color_hint") or connection.get("colorHint") or ""),
        "belongs_to_harness": str(connection.get("belongs_to_harness") or connection.get("belongsToHarness") or ""),
        "debug_trace": str(connection.get("debug_trace") or connection.get("debugTrace") or ""),
        "member_wires": as_list(connection.get("member_wires") or connection.get("memberWires") or connection.get("harness_members") or connection.get("harnessMembers")),
        "classification": str(connection.get("classification") or connection.get("connection_kind") or ""),
        "connection_kind": str(connection.get("connection_kind") or connection.get("classification") or ""),
        # Keep an explicitly absent protocol absent. Resource, mechanical, and
        # support edges must not acquire a bus protocol merely from prose.
        "protocol": protocol,
        "wire_class": str(connection.get("wire_class") or connection.get("wireClass") or ""),
        "signal_role": str(connection.get("signal_role") or connection.get("signalRole") or ""),
        "signal_roles": list(dict.fromkeys(
            [str(item) for item in as_list(connection.get("signal_roles") or connection.get("signalRoles"))]
            + [str(item) for item in inferred_signal_roles]
        )),
        "source_pin": str(connection.get("source_pin") or connection.get("from_pin") or connection.get("fromPin") or ""),
        "target_pin": str(connection.get("target_pin") or connection.get("to_pin") or connection.get("toPin") or ""),
        "optional": bool(connection.get("optional") or connection.get("required") is False),
        "repair_provenance": [
            dict(item)
            for item in as_list(connection.get("repair_provenance"))
            if isinstance(item, dict)
        ],
        "compatibility_status": normalize_compatibility_status(connection.get("compatibility_status") or connection.get("compatibility")),
        "reason": str(connection.get("reason") or ""),
        "assumptions": [str(item) for item in as_list(connection.get("assumptions"))],
        "confidence": normalize_confidence(connection.get("confidence"), 0.72),
        "relationship_ids": list(dict.fromkeys(
            clean_id(value, "")
            for value in as_list(connection.get("relationship_ids"))
            if clean_id(value, "")
        )),
        "relationship_type": str(connection.get("relationship_type") or ""),
        "traceability_paths": deepcopy([
            item for item in as_list(connection.get("traceability_paths"))
            if isinstance(item, dict)
        ]),
        "selected_decision_id": str(connection.get("selected_decision_id") or ""),
    }

    for field in (
        "voltage_domain", "logic_level", "source_voltage_domain",
        "target_voltage_domain", "source_logic_level", "target_logic_level",
        "current_role", "voltage_role", "required", "source_signal_role",
        "target_signal_role", "compatibility", "conductive", "metadata",
    ):
        if field in connection:
            normalized[field] = deepcopy(connection[field])

    if not normalized["classification"] and kind != "resource":
        normalized["classification"] = {
            "spatial": "mechanical",
            "software_api": "data",
        }.get(kind, kind)
    if not normalized["connection_kind"]:
        normalized["connection_kind"] = normalized["classification"]

    normalized["wire_kind"] = wire_kind_for_connection_kind(kind, normalized) or infer_wire_kind(normalized)
    return normalized


def connection_self_reference_is_internal(connection):
    text = connection_text(connection)
    return has_any(text, [
        "internal", "within the module", "onboard", "same board", "built-in",
        "jumper", "bridge", "test point", "loopback",
    ])


def source_kinds_for_connection_kind(kind):
    if kind == "resource":
        return {"power_source", "external_power_source", "power_distribution", "regulator", "connector", "external_interface"}
    if kind in {"signal", "control", "data", "software_api"}:
        return {"sensor", "controller", "computer", "communication", "connector", "external_interface"}
    if kind in {"mechanical", "spatial"}:
        return {"mechanical_structure", "connector"}
    return {"connector", "controller", "computer"}


def score_source_candidate_for_connection(component, connection, source_kinds):
    candidate_kind = component_kind(component)
    score = 0
    if candidate_kind in source_kinds:
        score += 4
    candidate_text = component_text(component)
    connection_hint = text_blob(
        connection.get("label"),
        connection.get("interface"),
        connection.get("from_pin"),
        connection.get("wire"),
        connection.get("description"),
    )
    candidate_tokens = set(re.findall(r"[a-z0-9+.#-]{3,}", candidate_text))
    hint_tokens = set(re.findall(r"[a-z0-9+.#-]{3,}", connection_hint))
    score += min(len(candidate_tokens & hint_tokens), 4)
    if connection.get("kind") == "resource" and has_any(candidate_text, ["source", "supply", "battery", "input power", "upstream"]):
        score += 2
    if candidate_kind in {"support", "passive", "mechanical_load"}:
        score -= 3
    return score


def connection_implies_missing_upstream_source(connection):
    text = connection_text(connection)
    return has_any(text, [
        "from source", "from supply", "from upstream", "external source",
        "input power", "power input", "source input", "supply input",
        "upstream input", "external input",
    ])


def make_inferred_source_component(target_component, connection, index):
    kind = connection.get("kind") or normalize_connection_kind_from_text(connection.get("interface"), connection)
    source_kind = "power_source" if kind == "resource" else "connector"
    label = "Inferred upstream source" if source_kind == "power_source" else "Inferred external interface"
    component_id = clean_id(f"inferred_{source_kind}_for_{target_component.get('id')}_{index + 1}")
    interface_name = "Power output" if kind == "resource" else "Signal output"
    component = {
        "id": component_id,
        "label": label,
        "name": label,
        "type": canonical_type_for_kind(source_kind),
        "category": canonical_type_for_kind(source_kind),
        "layer": canonical_layer_for_kind(source_kind),
        "role": "Placeholder for an upstream source implied by a generated self-connection.",
        "description": "Backend normalization added this unverified placeholder so the graph can show the implied upstream dependency.",
        "quantity": 1,
        "selected_status": "uncertain",
        "part_id": "",
        "bom_part_id": "",
        "_source_material_id": "",
        "quantity_expanded": False,
        "graph_represents_material": False,
        "graph_quantity": 1,
        "instance_index": None,
        "direction": None,
        "voltage": str(connection.get("interface") or ""),
        "interfaces": [interface_name],
        "pins": [str(connection.get("from_pin") or "")] if str(connection.get("from_pin") or "").strip() else [],
        "constraints": [],
        "assumptions": ["Confirm the actual upstream source before treating this draft as build-ready."],
        "uncertainty": [{
            "field": "component",
            "issue": "Generated connection implied an upstream source, but no explicit source component was present.",
            "evidence": connection_text(connection)[:240],
        }],
        "verification_status": "unverified",
    }
    component["typed_interfaces"] = normalize_component_interfaces(component)
    component["capabilities"] = normalize_component_capabilities(component)
    return component


def repair_self_connections(components, connections):
    by_id = {component.get("id"): component for component in components if component.get("id")}
    repaired_components = list(components)
    for index, connection in enumerate(connections):
        if not connection.get("from") or connection.get("from") != connection.get("to"):
            continue
        if connection_self_reference_is_internal(connection) and not connection_implies_missing_upstream_source(connection):
            continue
        target_component = by_id.get(connection.get("to"))
        if not target_component:
            continue
        kind = connection.get("kind") or normalize_connection_kind_from_text(connection.get("interface"), connection)
        source_kinds = source_kinds_for_connection_kind(kind)
        candidates = []
        for component in repaired_components:
            if component.get("id") == target_component.get("id"):
                continue
            score = score_source_candidate_for_connection(component, connection, source_kinds)
            if score >= 4:
                candidates.append((score, component))
        candidates.sort(key=lambda item: (-item[0], str(item[1].get("id") or "")))

        if candidates:
            source_component = candidates[0][1]
        elif connection_implies_missing_upstream_source(connection):
            source_component = make_inferred_source_component(target_component, connection, index)
            repaired_components.append(source_component)
            by_id[source_component["id"]] = source_component
        else:
            continue

        original_source = connection.get("from")
        repaired_source = source_component.get("id")
        connection["from"] = repaired_source
        connection["from_component_id"] = repaired_source
        connection["source_component_id"] = repaired_source
        # Any interface owned by the old self endpoint is now stale. Clearing
        # it lets the typed deterministic repair select an interface owned by
        # the actual upstream source instead of reversing this component fix.
        connection["from_interface_id"] = ""
        connection["source_interface_id"] = ""
        connection.setdefault("repair_provenance", []).append({
            "rule": "REPAIR.SELF_CONNECTION_SOURCE",
            "subject_type": "connection",
            "subject_id": connection.get("id"),
            "field": "source_component_id",
            "original_value": original_source,
            "repaired_value": repaired_source,
            "confidence": 0.9,
            "buildability_changed": True,
        })
        connection.setdefault("assumptions", [])
        connection["assumptions"].append(
            "Backend normalization repaired a generated self-connection by assigning the implied upstream source endpoint."
        )
        connection["confidence"] = min(normalize_confidence(connection.get("confidence"), 0.72), 0.72)
    return repaired_components, connections


def split_indexed_component_id(value):
    text = str(value or "")
    match = re.match(r"^(.+?)[_-]?(\d+)$", text)
    if not match:
        return None
    base = match.group(1).rstrip("_-")
    if not base:
        return None
    return base, int(match.group(2))


def indexed_component_groups(components):
    groups = {}
    for component in components:
        parsed = split_indexed_component_id(component.get("id"))
        if not parsed:
            continue
        base, index = parsed
        groups.setdefault(base, {})[index] = component.get("id")
    return {base: ids for base, ids in groups.items() if len(ids) > 1}


def repeated_connection_exists(connections, candidate):
    for connection in connections:
        if all(str(connection.get(key) or "") == str(candidate.get(key) or "") for key in ["from", "to", "kind", "wire_kind", "interface", "label"]):
            return True
    return False


def repeated_pattern_member_already_connected(connections, original, candidate):
    """Return True when an indexed peer already has its own explicit edge.

    The model may emit motor_1..motor_4 and one ESC-to-motor connection for
    each instance.  Pattern propagation must not turn those four explicit
    edges into a 4x4 cross product.  Match by endpoints plus broad edge role,
    while still allowing separate positive/ground/data edges between the same
    pair.
    """
    candidate_from = str(candidate.get("from") or "")
    candidate_to = str(candidate.get("to") or "")
    candidate_kind = edge_operating_kind(candidate)
    candidate_text = normalize_short_text(connection_text(candidate))

    def role_bucket(value):
        text = normalize_short_text(connection_text(value))
        if has_any(text, ["ground", "gnd", "return", "negative", "minus"]):
            return "ground"
        if has_any(text, ["phase", "motor output", "m1", "m2", "m3", "m4"]):
            return "motor_phase"
        if has_any(text, ["positive", "vbat", "vin", "vcc", "5v", "12v", "power"]):
            return "positive"
        if edge_operating_kind(value) == "mechanical":
            return "mechanical"
        if edge_operating_kind(value) == "data":
            return "data"
        return edge_operating_kind(value)

    candidate_role = role_bucket(candidate)

    for connection in connections:
        if str(connection.get("from") or "") != candidate_from:
            continue
        if str(connection.get("to") or "") != candidate_to:
            continue
        if edge_operating_kind(connection) != candidate_kind:
            continue
        if role_bucket(connection) == candidate_role:
            return True
    return False


def clone_connection_for_repeated_components(connection, replacements):
    clone = json.loads(json.dumps(connection))
    for key, value in list(clone.items()):
        if isinstance(value, str):
            updated = value
            for old, new in replacements.items():
                updated = updated.replace(old, new)
            clone[key] = updated
    clone["from"] = replacements.get(connection.get("from"), connection.get("from"))
    clone["to"] = replacements.get(connection.get("to"), connection.get("to"))
    clone["from_component_id"] = clone["from"]
    clone["to_component_id"] = clone["to"]
    clone["id"] = clean_id(f"{connection.get('id')}_{clone['from']}_{clone['to']}")
    clone["confidence"] = min(normalize_confidence(connection.get("confidence"), 0.72), 0.68)
    clone.setdefault("assumptions", [])
    clone["assumptions"].append("Backend normalization propagated this repeated connection pattern from a matching indexed component instance.")
    return clone


def propagate_repeated_connection_patterns(components, connections):
    groups = indexed_component_groups(components)
    if not groups:
        return connections

    propagated = list(connections)
    for connection in list(connections):
        parsed_from = split_indexed_component_id(connection.get("from"))
        parsed_to = split_indexed_component_id(connection.get("to"))
        targets = []

        if parsed_from and parsed_to and parsed_from[0] in groups and parsed_to[0] in groups:
            from_base, from_index = parsed_from
            to_base, to_index = parsed_to
            if from_index == to_index:
                for index in sorted(set(groups[from_base]) & set(groups[to_base])):
                    if index != from_index:
                        targets.append({connection.get("from"): groups[from_base][index], connection.get("to"): groups[to_base][index]})
        elif parsed_from and parsed_from[0] in groups:
            from_base, from_index = parsed_from
            for index, component_id in sorted(groups[from_base].items()):
                if index != from_index:
                    targets.append({connection.get("from"): component_id})
        elif parsed_to and parsed_to[0] in groups:
            to_base, to_index = parsed_to
            for index, component_id in sorted(groups[to_base].items()):
                if index != to_index:
                    targets.append({connection.get("to"): component_id})

        for replacements in targets:
            clone = clone_connection_for_repeated_components(connection, replacements)
            if repeated_pattern_member_already_connected(connections, connection, clone):
                continue
            if not repeated_connection_exists(propagated, clone):
                propagated.append(clone)

    return propagated



def integration_stage_for_component(component):
    kind = component_kind(component)
    if kind in {"controller", "computer"}:
        return "coordinator"
    if kind in {"sensor", "connector"}:
        return "inputs"
    if kind in {"power_source", "external_power_source", "power_distribution", "regulator"}:
        return "resources"
    if kind in {"driver", "passive"}:
        return "interfaces"
    if kind in {"actuator", "mechanical_load", "display"}:
        return "outputs"
    if kind == "communication":
        return "communications"
    if kind == "mechanical_structure":
        return "structure"
    return "support"


def choose_integration_coordinator_id(components, connections):
    if not components:
        return ""
    degree = {component.get("id"): 0 for component in components}
    for connection in connections:
        if connection.get("from") in degree:
            degree[connection.get("from")] += 1
        if connection.get("to") in degree:
            degree[connection.get("to")] += 1

    def score(component):
        kind = component_kind(component)
        value = degree.get(component.get("id"), 0)
        if kind in {"controller", "computer"}:
            value += 8
        elif kind in {"driver", "communication"}:
            value += 3
        elif kind in {"power_source", "external_power_source", "mechanical_structure", "support", "passive"}:
            value -= 4
        text = component_text(component)
        if has_any(text, ["coordinator", "controller", "processor", "computer", "hub", "gateway", "control unit"]):
            value += 4
        return value

    ranked = sorted(components, key=lambda component: (-score(component), str(component.get("label") or component.get("id") or "")))
    return ranked[0].get("id") or ""


def material_ids_for_workflow(component_ids, components_by_id, material_ids):
    ids = []
    for component_id in component_ids:
        component = components_by_id.get(component_id) or {}
        for key in ("part_id", "bom_part_id", "_source_material_id"):
            value = component.get(key)
            if value in material_ids and value not in ids:
                ids.append(value)
    return ids


def connection_actions_for_workflow(component_ids, connections):
    ids = set(component_ids)
    actions = []
    for connection in connections:
        if connection.get("from") in ids or connection.get("to") in ids:
            label = connection.get("short_label") or connection.get("label") or connection.get("kind") or "connection"
            action = f"{label}: {connection.get('from')} -> {connection.get('to')}"
            if action not in actions:
                actions.append(action)
    if not actions and component_ids:
        actions.append("Place, mount, or configure these components before continuing.")
    return actions[:8]


def workflow_step_from_group(order, title, goal, component_ids, components_by_id, material_ids, connections, test):
    component_ids = [component_id for component_id in component_ids if component_id in components_by_id]
    return {
        "order": order,
        "title": title,
        "goal": goal,
        "description": goal,
        "component_ids": component_ids,
        "material_ids": material_ids_for_workflow(component_ids, components_by_id, material_ids),
        "connections_to_make": connection_actions_for_workflow(component_ids, connections),
        "test": test,
    }


def derive_integration_workflow(components, connections, materials):
    if not components:
        return []

    components_by_id = {component.get("id"): component for component in components if component.get("id")}
    material_ids = {material.get("id") for material in materials if material.get("id")}
    coordinator_id = choose_integration_coordinator_id(components, connections)
    groups = {
        "coordinator": [coordinator_id] if coordinator_id else [],
        "inputs": [],
        "resources": [],
        "interfaces": [],
        "outputs": [],
        "communications": [],
        "structure": [],
        "support": [],
    }

    for component in components:
        component_id = component.get("id")
        if not component_id or component_id == coordinator_id:
            continue
        groups.setdefault(integration_stage_for_component(component), []).append(component_id)

    stage_plan = [
        ("coordinator", "Establish central subsystem", "Place and identify the subsystem that coordinates, processes, drives, or otherwise anchors the build.", "Confirm the central subsystem is identified and accessible before adding dependent subsystems."),
        ("inputs", "Add inputs and upstream sources", "Connect required sensors, user inputs, connectors, or upstream source interfaces to the central path.", "Verify each input/source can be observed or simulated safely."),
        ("resources", "Add resources and infrastructure", "Connect power, energy, distribution, regulation, or other resource dependencies in a staged order.", "Verify resource polarity, range, current capacity, and safe disconnect before applying full load."),
        ("interfaces", "Add drivers and adapters", "Install conversion, driver, adapter, or interface stages between the central subsystem and the loads or endpoints.", "Verify each interface stage with the load disconnected or limited where practical."),
        ("outputs", "Add outputs and downstream loads", "Connect actuators, displays, mechanical loads, or delivered-result subsystems after their resources and interfaces are ready.", "Verify the output responds correctly at low energy or a conservative setting first."),
        ("communications", "Add communication or external integrations", "Connect communication, network, remote, display, or external integration subsystems after the core path is stable.", "Verify data/control exchange without enabling unsafe output behavior."),
        ("structure", "Add structure and mounting", "Install the enclosure, frame, mounts, strain relief, or physical supports around the verified subsystem layout.", "Check clearances, strain relief, airflow, isolation, and access to service points."),
        ("support", "Add support materials", "Add remaining support, interconnect, passive, or finishing materials that do not change the core functional chain.", "Inspect for loose conductors, stressed connectors, and unsecured parts."),
    ]

    steps = []
    order = 1
    for stage, title, goal, test in stage_plan:
        component_ids = groups.get(stage, [])
        if not component_ids:
            continue
        steps.append(workflow_step_from_group(order, title, goal, component_ids, components_by_id, material_ids, connections, test))
        order += 1

    all_component_ids = [component.get("id") for component in components if component.get("id")]
    all_material_ids = [material.get("id") for material in materials if material.get("id")]
    steps.append({
        "order": order,
        "title": "Validate before build/use",
        "goal": "Resolve uncertainties, verify interface compatibility, and perform a staged bring-up before treating the architecture as build-ready.",
        "description": "Review warnings, datasheet checks, interface constraints, and safety notes before full operation.",
        "component_ids": all_component_ids,
        "material_ids": all_material_ids,
        "connections_to_make": [connection.get("id") or f"{connection.get('from')} -> {connection.get('to')}" for connection in connections[:10]],
        "test": "Confirm every required interface is compatible or explicitly documented as unresolved before continuing.",
    })
    return steps

def finalize_material_component(component):
    category = component.get("category") or component.get("type") or "Other"

    component.setdefault("category", category)
    component.setdefault("type", category)
    component.setdefault(
        "layer",
        canonical_layer_for_kind(
            explicit_kind_from_category(category) or "other"
        ),
    )

    component.setdefault(
        "typed_interfaces",
        normalize_component_interfaces(component),
    )
    component.setdefault(
        "capabilities",
        normalize_component_capabilities(component),
    )
    component.setdefault(
        "normalized_specs",
        normalized_specs_from_text(component_text(component)),
    )

    return component

_CANONICAL_LIVE_MATERIAL_KINDS = {
    "power_source", "external_power_source", "power_distribution", "regulator",
    "controller", "computer", "driver", "sensor", "actuator", "display",
    "communication", "connector", "external_interface",
}

_MATERIAL_IDENTITY_STOPWORDS = {
    "a", "an", "and", "the", "for", "with", "module", "board", "component",
    "device", "assembly", "system", "selected", "required", "main", "primary",
    "front", "rear", "left", "right", "of", "to", "from",
}


def _material_identity_tokens(value):
    return {
        item
        for item in re.findall(r"[a-z0-9]+", str(value or "").lower())
        if len(item) > 1 and item not in _MATERIAL_IDENTITY_STOPWORDS
    }


def _material_is_required_live_node(material, material_kind):
    """Return whether a BOM row must exist in the canonical live graph.

    Materials are procurement records, but every required active item still
    needs one canonical component instance.  Support hardware, tools, loose
    passives, mechanical structures, and charging-only accessories remain in
    the BOM/workflow unless an explicit connection promotes them elsewhere.
    """
    if material_kind not in _CANONICAL_LIVE_MATERIAL_KINDS:
        return False
    if material.get("required") is False:
        return False
    selected_status = clean_id(material.get("selected_status") or "selected", "selected")
    if selected_status in {"optional", "excluded", "not selected", "not_selected"}:
        return False
    identity = material_text(material)
    if is_temporary_support_text(identity):
        return False
    if material_kind in {"external_power_source", "external_interface"}:
        return True
    return not bool(re.search(
        r"\b(?:charger|charging dock|charge contacts?|bench supply|lab supply|"
        r"programmer|debug probe|test fixture|smoke stopper)\b",
        identity,
        flags=re.IGNORECASE,
    ))


def _unique_existing_component_for_material(material, material_kind, components):
    """Match one BOM row to one existing component without guessing.

    Generated candidates frequently contain the correct battery/controller but
    omit ``part_id``.  Exact IDs, a unique same-kind component, or a decisive
    identity-token match are strong enough to repair provenance.  Ambiguous
    matches remain untouched so the auditor can request a bounded redesign.
    """
    material_id = str(material.get("id") or "")
    identity = text_blob(
        material_id, material.get("name"), material.get("exact_part"),
        material.get("category"), material.get("why"),
    )
    wanted_tokens = _material_identity_tokens(identity)
    material_key = clean_id(material_id, "")
    candidates = []
    for component in components:
        if component_kind(component) != material_kind:
            continue
        component_id = str(component.get("id") or "")
        component_identity = component_text(component)
        component_tokens = _material_identity_tokens(component_identity)
        overlap = wanted_tokens & component_tokens
        component_key = clean_id(component_id, "")
        score = 4 * len(overlap)
        if material_key and component_key:
            if material_key == component_key:
                score += 20
            elif material_key in component_key or component_key in material_key:
                score += 8
        exact_part = clean_id(material.get("exact_part"), "")
        if exact_part and exact_part in clean_id(component_identity, ""):
            score += 12
        candidates.append((score, component))

    if not candidates:
        return None
    candidates.sort(key=lambda pair: (-pair[0], str(pair[1].get("id") or "")))
    if len(candidates) == 1:
        only_score, only = candidates[0]
        # A sole operating source is safe to bind even when the only shared
        # identity token is "battery"; other active kinds still need evidence.
        if only_score >= 4 or material_kind in {"power_source", "external_power_source"}:
            return only
        return None
    if candidates[0][0] >= 8 and candidates[0][0] > candidates[1][0]:
        return candidates[0][1]
    return None


def _promoted_component_from_required_material(material, material_kind):
    identity = material_text(material)
    component = component_from_material(material)
    declared_interfaces = list(dict.fromkeys(
        as_list(material.get("interfaces"))
        + as_list(material.get("interface"))
        + as_list(material.get("connectivity"))
        + as_list(material.get("protocols"))
    ))
    declared_pins = list(dict.fromkeys(
        as_list(material.get("pins"))
        + as_list(material.get("terminals"))
        + as_list(material.get("pinout"))
    ))
    component.update({
        "type": canonical_type_for_kind(material_kind),
        "category": canonical_type_for_kind(material_kind),
        "layer": canonical_layer_for_kind(material_kind),
        "part_id": material.get("id"),
        "bom_part_id": material.get("id"),
        "_source_material_id": material.get("id"),
        "selected_status": material.get("selected_status") or (
            "external" if material_kind in {"external_power_source", "external_interface"} else "selected"
        ),
        "required": material.get("required") is not False,
        "live": True,
        "active": True,
        "support_only": False,
        "render_in_graph": True,
        "recovered_from_required_material": True,
        "requirement_ids": list(dict.fromkeys(as_list(material.get("requirement_ids")))),
        "voltage": first_nonempty(
            material.get("voltage"), material.get("notes"), material.get("exact_part"),
        ),
        "interfaces": declared_interfaces,
        "pins": declared_pins,
        "active_protocols": list(dict.fromkeys(as_list(material.get("active_protocols")) + as_list(material.get("protocols")))),
        "operating_protocol": material.get("operating_protocol") or material.get("selected_protocol") or "",
        "power_requirements": deepcopy(material.get("power_requirements") or {}),
    })

    if material_kind in {"power_source", "external_power_source"}:
        component.update({
            "role": material.get("why") or "Primary operating energy source.",
            "interfaces": declared_interfaces or ["Operating positive output", "Operating return"],
            "pins": declared_pins or ["BAT+", "BAT-"],
            "power_stage_order": 0,
        })
    elif material_kind == "regulator":
        component.update({
            "role": material.get("why") or "Converts one operating voltage domain into another.",
            "interfaces": declared_interfaces or ["Raw power input", "Regulated power output", "Common return"],
            "pins": declared_pins or ["VIN+", "VIN-", "VOUT+", "VOUT-"],
            "power_stage_order": 40,
        })
    elif material_kind == "power_distribution":
        if re.search(r"\b(?:fuse|circuit breaker|overcurrent)\b", identity, flags=re.IGNORECASE):
            pins = ["LINE+", "LOAD+"]
            interfaces = ["Protected power input", "Protected power output"]
            order = 10
        elif re.search(r"\b(?:contactor|power relay|main relay)\b", identity, flags=re.IGNORECASE):
            pins = ["LINE+", "LOAD+", "COIL+", "COIL-"]
            interfaces = ["Switched power input", "Switched power output", "Contactor coil"]
            order = 20
        else:
            pins = ["VIN+", "VIN-", "VOUT+", "VOUT-"]
            interfaces = ["Power input", "Distributed power output", "Common return"]
            order = 30
        component.update({
            "role": material.get("why") or "Protects, switches, or distributes operating power.",
            "interfaces": declared_interfaces or interfaces,
            "pins": declared_pins or pins,
            "power_stage_order": order,
        })
    elif material_kind == "external_interface":
        component.update({
            "role": material.get("why") or "External user or building interface.",
            "selected_status": "external",
            "self_powered": True,
        })

    return finalize_material_component(component)


def ensure_required_power_components_from_materials(components, materials):
    """Restore every required active BOM item to the canonical component graph.

    This compatibility boundary is intentionally product-agnostic.  The model
    may describe an active part in ``materials`` and forget the corresponding
    ``components`` entry.  Previously, an unconditional ``continue`` made the
    power-source promotion branch unreachable, which turned one omitted battery
    node into dozens of cascading missing-positive/return findings.

    The repair now binds an unlinked material to one decisive existing component
    or creates one provenance-linked canonical component.  It never promotes
    tools, support hardware, loose passives, or optional items.
    """
    components = list(components or [])
    existing_ids = {str(component.get("id") or "") for component in components}
    existing_part_ids = {
        str(component.get(key) or "")
        for component in components
        for key in ("part_id", "bom_part_id", "_source_material_id")
        if component.get(key)
    }
    repairs = []

    for material in materials or []:
        if not isinstance(material, dict) or not material.get("id"):
            continue
        material_kind = kind_from_material(material)
        if not _material_is_required_live_node(material, material_kind):
            continue
        material_id = str(material.get("id"))
        if material_id in existing_part_ids:
            continue

        existing = _unique_existing_component_for_material(material, material_kind, components)
        if existing is not None:
            existing.setdefault("part_id", material_id)
            existing.setdefault("bom_part_id", material_id)
            existing.setdefault("_source_material_id", material_id)
            existing.setdefault("material_evidence", material_text_for_bom(material))
            existing["requirement_ids"] = list(dict.fromkeys(
                as_list(existing.get("requirement_ids")) + as_list(material.get("requirement_ids"))
            ))
            # Preserve any structured endpoint evidence supplied on the BOM row
            # when the generated component forgot it. This is provenance
            # recovery, not invention: exact material fields remain the source.
            for field, material_fields in {
                "interfaces": ("interfaces", "interface", "connectivity", "protocols"),
                "pins": ("pins", "terminals", "pinout"),
                "active_protocols": ("active_protocols", "protocols"),
            }.items():
                recovered = []
                for material_field in material_fields:
                    recovered.extend(as_list(material.get(material_field)))
                if recovered:
                    existing[field] = list(dict.fromkeys(as_list(existing.get(field)) + recovered))
            if not existing.get("operating_protocol"):
                existing["operating_protocol"] = material.get("operating_protocol") or material.get("selected_protocol") or ""
            if material.get("power_requirements") and not existing.get("power_requirements"):
                existing["power_requirements"] = deepcopy(material.get("power_requirements"))
            existing_part_ids.add(material_id)
            repairs.append({
                "material_id": material_id,
                "component_id": existing.get("id"),
                "action": "bound_existing_component",
                "kind": material_kind,
            })
            continue

        component = _promoted_component_from_required_material(material, material_kind)
        base_id = clean_id(
            str(material_id).replace("mat_", "").replace("m_", ""),
            material_kind,
        )
        component_id = base_id
        suffix = 2
        while component_id in existing_ids:
            component_id = f"{base_id}_{suffix}"
            suffix += 1
        component["id"] = component_id
        components.append(component)
        existing_ids.add(component_id)
        existing_part_ids.add(material_id)
        repairs.append({
            "material_id": material_id,
            "component_id": component_id,
            "action": "promoted_required_material",
            "kind": material_kind,
        })

    if repairs:
        # The result is copied into the architecture later; keep the provenance
        # on the component records themselves and expose a compact normalization
        # trace for tests/debugging through a module-local side channel.
        for component in components:
            related = [item for item in repairs if item["component_id"] == component.get("id")]
            if related:
                component.setdefault("normalization_repairs", []).extend(related)
    return components

def normalize_declared_series_battery_voltage(component):
    """Canonicalize a battery pack's operating domain from explicit series count.

    Cell count and chemistry describe the pack, while 3.7 V/3.2 V values often
    describe one cell.  Keep those concepts separate and propagate the pack
    domain into compiler/model-authored power-source interfaces so validation
    does not compare a one-cell nominal against a multi-cell load.  Evidence-
    backed interfaces are not overwritten here.
    """
    if not isinstance(component, dict):
        return component
    identity = text_blob(
        component.get("id"), component.get("label"), component.get("name"),
        component.get("exact_part"), component.get("material_evidence"),
        component.get("type"), component.get("category"), component.get("role"),
        component.get("voltage"),
    )
    if not re.search(r"\b(?:battery|lipo|li[- ]?po|li-ion|lithium ion|lithium[- ]?polymer|lifepo4|cell pack)\b", identity, re.IGNORECASE):
        return component
    series = sorted({int(value) for value in re.findall(r"\b(\d{1,2})\s*s\b", identity, re.IGNORECASE) if 1 <= int(value) <= 24})
    if len(series) != 1:
        return component
    cell_count = series[0]
    if re.search(r"\blifepo4\b|\blfp\b", identity, re.IGNORECASE):
        minimum_cell, nominal_cell, full_cell, chemistry = 2.5, 3.2, 3.65, "LiFePO4"
    else:
        minimum_cell, nominal_cell, full_cell, chemistry = 3.0, 3.7, 4.2, "LiPo/Li-ion"
    minimum = round(cell_count * minimum_cell, 2)
    nominal = round(cell_count * nominal_cell, 2)
    full = round(cell_count * full_cell, 2)
    existing = str(component.get("voltage") or "")
    values = [float(value) for value in re.findall(r"(?<![A-Za-z0-9])([0-9]+(?:\.[0-9]+)?)\s*[Vv]", existing)]
    compatible = any(abs(value - nominal) <= max(0.5, nominal * 0.08) for value in values) and any(
        abs(value - full) <= max(0.5, full * 0.08) for value in values
    )
    if not compatible:
        component["voltage"] = f"{nominal:g} V nominal, {full:g} V fully charged ({cell_count}S {chemistry})"
        component.setdefault("normalization_notes", []).append(
            "Pack voltage normalized from explicit series-cell count and chemistry; verify the selected pack datasheet."
        )

    # Persist pack-level fields independently from any cell-level metadata.
    component["pack_series_cells"] = cell_count
    component["pack_nominal_voltage_v"] = nominal
    component["pack_min_voltage_v"] = minimum
    component["pack_max_voltage_v"] = full
    component.setdefault("cell_nominal_voltage_v", nominal_cell)

    operating_domain = {"min_v": minimum, "nominal_v": nominal, "max_v": full}
    for interface in component.get("typed_interfaces") or []:
        if not isinstance(interface, dict):
            continue
        kind = str(interface.get("interface_kind") or interface.get("kind") or "").strip().lower()
        direction = str(interface.get("direction") or "").strip().lower()
        name = text_blob(interface.get("name"), interface.get("pin"), interface.get("interface_role"))
        # Ground/reference outputs remain 0 V.
        if re.search(r"\b(?:gnd|ground|return|negative|0v|bat[-_ ]?minus)\b", name, re.IGNORECASE):
            continue
        positive_pack_terminal = bool(
            kind in {"power_source", "power source", "power_output", "power output"}
            or direction == "output"
            or re.search(r"(?:\bbat\s*\+|\bvbat\b|\bsource[_ -]?pos(?:itive)?\b|\bbattery[_ -]?positive\b)", name, re.IGNORECASE)
        )
        if not positive_pack_terminal:
            continue
        source = str(interface.get("source") or "").strip().lower()
        has_authoritative_evidence = bool(interface.get("evidence") or interface.get("evidence_ids"))
        if has_authoritative_evidence and source not in {"pattern_compiler", "deterministic", "model", ""}:
            continue
        interface["voltage_domain"] = deepcopy(operating_domain)
        interface["operating_voltage_domain"] = deepcopy(operating_domain)
        interface["power_output_range_v"] = [minimum, full]
        provided = interface.get("provided_properties") if isinstance(interface.get("provided_properties"), dict) else {}
        provided["voltage_v"] = nominal
        provided["voltage_min_v"] = minimum
        provided["voltage_max_v"] = full
        interface["provided_properties"] = provided

    requirements = component.get("power_requirements") if isinstance(component.get("power_requirements"), dict) else {}
    if requirements:
        requirements.setdefault("output_voltage_v", nominal)
        requirements.setdefault("output_voltage_min_v", minimum)
        requirements.setdefault("output_voltage_max_v", full)
        component["power_requirements"] = requirements
    return component


def normalize_architecture_response(result):
    if not isinstance(result, dict):
        raise ValueError("LLM did not return a JSON object")

    result.setdefault("mode", "architecture")
    result.setdefault("message", "I created a starter hardware architecture.")
    result.setdefault("questions", [])
    question_details = [normalize_question_entry(question) for question in as_list(result.get("questions")) if question_text(question).strip()]
    result["question_details"] = question_details
    result["optional_questions"] = [
        question for question in question_details
        if question.get("question_type") in {"optional_preference_question", "configuration_question", "post_build_question"}
    ]

    architecture = result.get("architecture") or {}
    architecture["schema_version"] = str(architecture.get("schema_version") or "2")
    architecture.setdefault("title", "Hardware Architecture")
    architecture.setdefault("summary", "")
    architecture.setdefault("difficulty", "Beginner")
    architecture.setdefault("estimated_build_time", "1-2 hours")
    architecture.setdefault("assumptions", [])
    architecture.setdefault("materials", [])
    architecture.setdefault("components", [])
    architecture.setdefault("connections", [])
    architecture.setdefault("workflow_steps", [])
    architecture.setdefault("build_time_tests", [])
    architecture.setdefault("safety_notes", [])
    architecture.setdefault("next_steps", [])
    architecture.setdefault("validation_requirements", [])
    architecture.setdefault("system_map", {})
    architecture.setdefault("lookup_requests", [])
    architecture.setdefault("optional_questions", result.get("optional_questions", []))

    materials = [
        normalize_material(material, index)
        for index, material in enumerate(as_list(architecture.get("materials")))
    ]

    material_aliases = {}
    for material in materials:
        for value in [
            material.get("id"), material.get("canonical_bom_item_id"),
            material.get("physical_identity_id"), material.get("name"),
            material.get("exact_part"),
        ]:
            cleaned = clean_id(value, "")
            if cleaned:
                material_aliases[cleaned] = material["id"]

    components = [
        normalize_component(component, index, material_aliases)
        for index, component in enumerate(as_list(architecture.get("components")))
    ]

    components = ensure_required_power_components_from_materials(components, materials)

    component_aliases = build_component_aliases(components)

    materials_by_id = {
        material.get("id"): material
        for material in materials
        if material.get("id")
    }

    for component in components:
        linked_material = None

        for key in ("part_id", "bom_part_id", "_source_material_id"):
            material_id = component.get(key)

            if material_id in materials_by_id:
                linked_material = materials_by_id[material_id]
                break

        if not linked_material:
            continue

        component["material_evidence"] = material_text_for_bom(linked_material)

        exact_visual_name = str(
            linked_material.get("exact_part")
            or linked_material.get("name")
            or ""
        ).strip()
        if (
            exact_visual_name
            and looks_vague_part_name(component.get("label"))
            and not looks_vague_part_name(exact_visual_name)
        ):
            component["generic_label"] = component.get("label")
            component["label"] = strip_quantity_artifacts(exact_visual_name)
            component["name"] = strip_quantity_artifacts(exact_visual_name)

        linked_status = linked_material.get("selected_status") or "selected"

        component["selected_status"] = linked_status
        component["required"] = linked_material.get(
            "required",
            linked_status in {"selected", "external"},
        )
        # Physical identity is a structured authority boundary.  Components may
        # mirror their BOM identity, but normalization must not collapse it back
        # into one descriptive display string.
        for identity_field in (
            "exact_part", "manufacturer", "mpn", "manufacturer_part_number",
            "model", "model_number", "part_number", "product", "product_name",
            "product_family", "package_variant", "orderable_variant",
            "implementation_level", "display_description",
        ):
            if not str(component.get(identity_field) or "").strip() and str(linked_material.get(identity_field) or "").strip():
                component[identity_field] = deepcopy(linked_material.get(identity_field))
        if not component.get("normalized_identity") or not any(
            str(component.get("normalized_identity", {}).get(key) or "").strip()
            for key in ("mpn", "model", "exact_product")
        ):
            component["normalized_identity"] = deepcopy(linked_material.get("normalized_identity") or normalize_architecture_identity(linked_material))
        component["requirement_ids"] = list(dict.fromkeys(
            as_list(component.get("requirement_ids"))
            + as_list(linked_material.get("requirement_ids"))
        ))

        if (
            linked_status == "optional"
            and component.get("render_in_graph") is not True
        ):
            component["render_in_graph"] = False

    components = [normalize_declared_series_battery_voltage(component) for component in components]

    connections = [
        normalize_connection(connection, index, component_aliases)
        for index, connection in enumerate(as_list(architecture.get("connections")))
    ]
    # Snapshot only endpoint/protocol evidence declared by the model before
    # enrichment fills placeholders.  A later deterministic split may preserve
    # these authoritative values, but must not mistake an inferred generic
    # interface for explicit evidence.
    declared_connection_evidence = {
        str(connection.get("id") or ""): {
            "from_interface_id": str(
                connection.get("from_interface_id")
                or connection.get("source_interface_id")
                or ""
            ),
            "to_interface_id": str(
                connection.get("to_interface_id")
                or connection.get("target_interface_id")
                or ""
            ),
            "protocol": deepcopy(connection.get("protocol")),
        }
        for connection in connections
        if connection.get("id")
    }

    components, connections = repair_self_connections(components, connections)
    connections = propagate_repeated_connection_patterns(components, connections)

    component_ids = {component["id"] for component in components}

    valid_connections = []
    dropped_connections = []

    for connection in connections:
        if connection.get("from") in component_ids and connection.get("to") in component_ids:
            valid_connections.append(connection)
        else:
            dropped_connections.append(connection)
            # Preserve unresolved edges for the authoritative typed repair pass.
            # Exact BOM/interface evidence can still deterministically recover
            # these endpoints; dropping them here made that repair impossible.
            valid_connections.append(connection)

    connections = valid_connections

    components, connections, grouped_component_aliases = group_repeated_components(components, connections)
    component_aliases = build_component_aliases(components)
    component_aliases.update(grouped_component_aliases)
    connections = coerce_mechanical_structure_edges(components, connections)
    connections = enrich_connections_with_interfaces(connections, components)
    connections = coerce_mechanical_structure_edges(components, connections)
    connections = normalize_connections_wire_fields(connections)
    components, connections = annotate_integrated_physical_components(components, connections)

    # Expand an explicitly combined positive/return pair once at the adapter
    # boundary.  The shared repair records provenance on both derived edges,
    # so the authoritative engine pass recognizes them as canonical and does
    # not split them again.
    adapter_graph = {
        "components": components,
        "connections": connections,
        "repair_log": deepcopy(as_list(architecture.get("repair_log"))),
    }
    split_combined_power_return_connections(adapter_graph)
    components = adapter_graph["components"]
    connections = adapter_graph["connections"]
    adapter_repairs_by_id = {
        str(record.get("id") or ""): record
        for record in as_list(adapter_graph.get("repair_log"))
        if isinstance(record, dict) and record.get("id")
    }
    for connection in connections:
        split_record = next((
            record
            for provenance in as_list(connection.get("repair_provenance"))
            for record in [
                provenance
                if isinstance(provenance, dict)
                else adapter_repairs_by_id.get(str(provenance or ""))
            ]
            if isinstance(record, dict)
            and record.get("rule") == "REPAIR.SPLIT_COMBINED_POWER_RETURN"
        ), None)
        original = declared_connection_evidence.get(
            str((split_record or {}).get("subject_id") or "")
        )
        if not original:
            continue
        # A protocol value explicitly attached to a non-data conductor (for
        # example USB VBUS/GND membership) is authoritative.  Keep it; when
        # the source pair had no protocol, preserve that absence as None.
        connection["protocol"] = original.get("protocol")
        if connection.get("classification") != "positive_power":
            continue
        # The generated positive edge represents the same typed positive
        # endpoints as the original pair. Keep those explicit IDs; only the
        # newly separated return edge needs synthesized ground interfaces.
        if original.get("from_interface_id"):
            connection["from_interface_id"] = original["from_interface_id"]
            connection["source_interface_id"] = original["from_interface_id"]
        if original.get("to_interface_id"):
            connection["to_interface_id"] = original["to_interface_id"]
            connection["target_interface_id"] = original["to_interface_id"]
    if adapter_graph.get("repair_log"):
        architecture["repair_log"] = adapter_graph["repair_log"]

    # Close safely splittable composite physical identities at the architecture
    # boundary.  This preserves the exact selected product and creates a second
    # unresolved functional component only when existing relationships already
    # prove where that role belongs.  Ambiguous composites remain untouched so
    # the authoritative validator can block canonical release instead of guessing.
    identity_graph, _identity_repairs = repair_composite_implementation_identities(
        {
            "materials": materials,
            "components": components,
            "connections": connections,
            "repair_log": deepcopy(as_list(architecture.get("repair_log"))),
        },
        split_all_safe=True,
    )
    materials = identity_graph.get("materials", materials)
    components = identity_graph.get("components", components)
    connections = identity_graph.get("connections", connections)
    if identity_graph.get("repair_log"):
        architecture["repair_log"] = identity_graph["repair_log"]
    # A split creates new canonical IDs; rebuild aliases before workflow and
    # validation-reference adaptation so graph/BOM references stay coherent.
    material_aliases = {}
    for material in materials:
        for value in (
            material.get("id"), material.get("canonical_bom_item_id"),
            material.get("physical_identity_id"), material.get("name"),
            material.get("exact_part"),
        ):
            cleaned = clean_id(value, "")
            if cleaned:
                material_aliases[cleaned] = material["id"]
    component_aliases = build_component_aliases(components)

    workflow_steps = []
    for index, step in enumerate(as_list(architecture.get("workflow_steps"))):
        if not isinstance(step, dict):
            continue

        normalized_step = {
            "order": int(step.get("order") or index + 1),
            "title": str(step.get("title") or f"Step {index + 1}"),
            "goal": str(step.get("goal") or ""),
            "description": str(step.get("description") or ""),
            "component_ids": [
                component_aliases.get(clean_id(component_id, ""), clean_id(component_id, ""))
                for component_id in as_list(step.get("component_ids"))
                if clean_id(component_id, "")
            ],
            "material_ids": [
                material_aliases.get(clean_id(material_id, ""), clean_id(material_id, ""))
                for material_id in as_list(step.get("material_ids"))
                if clean_id(material_id, "")
            ],
            "connections_to_make": [str(item) for item in as_list(step.get("connections_to_make"))],
            "test": str(step.get("test") or ""),
        }
        for field in (
            "id", "status", "completed", "completed_by_user", "recorded_result",
            "measurement_value", "measured_value", "test_result", "result",
            "evidence", "recorded_at", "recorded_by", "verification_status",
            "notes", "action",
        ):
            if field in step:
                normalized_step[field] = deepcopy(step[field])
        workflow_steps.append(normalized_step)

    validation_requirements = []
    for index, requirement in enumerate(as_list(architecture.get("validation_requirements"))):
        if not isinstance(requirement, dict):
            continue

        validation_requirements.append({
            "id": clean_id(requirement.get("id") or f"requirement_{index + 1}"),
            "requirement": str(requirement.get("requirement") or ""),
            "status": str(requirement.get("status") or "missing"),
            "reason": str(requirement.get("reason") or ""),
            "related_material_ids": [
                material_aliases.get(clean_id(material_id, ""), clean_id(material_id, ""))
                for material_id in as_list(requirement.get("related_material_ids"))
                if clean_id(material_id, "")
            ],
            "related_component_ids": [
                component_aliases.get(clean_id(component_id, ""), clean_id(component_id, ""))
                for component_id in as_list(requirement.get("related_component_ids"))
                if clean_id(component_id, "")
            ],
        })

    if not workflow_steps:
        workflow_steps = derive_integration_workflow(components, connections, materials)
    else:
        workflow_steps = annotate_workflow_steps_with_wire_references(workflow_steps, connections)

    architecture["materials"] = materials

    architecture["support_bom"] = [
        material
        for material in materials
        if material.get("selected_status") == "selected"
        and not material.get("alternatives")
        and kind_from_material(material) in {"support", "passive"}
    ]

    architecture["selected_bom"] = [
        material
        for material in materials
        if material.get("selected_status") == "selected"
        and not material.get("alternatives")
        and kind_from_material(material) not in {"support", "passive"}
    ]

    architecture["external_bom"] = [
        material
        for material in materials
        if material.get("selected_status") == "external"
    ]

    architecture["alternative_bom"] = [
        material
        for material in materials
        if material.get("selected_status") == "alternative"
    ]

    architecture["optional_bom"] = [
        material
        for material in materials
        if material.get("selected_status") == "optional"
    ]

    architecture["unresolved_bom"] = [
        material
        for material in materials
        if material.get("selected_status") != "external"
        and (
            material.get("selected_status") == "uncertain"
            or material.get("alternatives")
        )
    ]
    # Several endpoint-enrichment passes may rebuild typed-interface records.
    # Re-assert an explicit series-pack domain at the final adapter boundary so
    # a canonical 4S/6S/etc source can never regress to a one-cell voltage.
    components = [normalize_declared_series_battery_voltage(component) for component in components]
    architecture["components"] = components
    architecture["connections"] = connections
    architecture["connection_review"] = build_connection_review(connections)
    # The first normalization pass intentionally preserves dangling endpoint
    # edges so the authoritative endpoint-recovery compiler can reconstruct
    # missing physical instances from BOM and pin evidence.  Do not surface
    # these preliminary observations as final dropped-connection blockers.
    # `normalize_connection_component_endpoints()` recomputes the authoritative
    # unresolved set after recovery and is the only owner of
    # `_dropped_connections`.
    architecture["_preliminary_unresolved_connections"] = [
        str(connection.get("id") or connection.get("label") or "")
        for connection in dropped_connections
        if isinstance(connection, dict)
    ]
    architecture["_dropped_connections"] = []
    architecture["workflow_steps"] = workflow_steps
    architecture["build_time_tests"] = deepcopy(as_list(architecture.get("build_time_tests")))
    architecture["validation_requirements"] = validation_requirements
    architecture["assumptions"] = [str(item) for item in as_list(architecture.get("assumptions"))]
    architecture["safety_notes"] = [str(item) for item in as_list(architecture.get("safety_notes"))]
    architecture["next_steps"] = [str(item) for item in as_list(architecture.get("next_steps"))]
    architecture.setdefault("validation_warnings", [])
    architecture.setdefault("compatibility_warnings", [])
    architecture.setdefault("design_status", "needs_review")

    system_map, system_map_diagnostics = normalize_or_derive_system_map(
        architecture,
        raw_map=architecture.get("system_map"),
        planning_contract=architecture.get("planning_contract"),
    )
    architecture["system_map"] = system_map
    architecture["system_map_diagnostics"] = system_map_diagnostics
    architecture["system_map_validation"] = validate_system_map(
        system_map,
        architecture=architecture,
        planning_contract=architecture.get("planning_contract"),
    )
    # Commit all normalized domain data into the canonical system model, then
    # regenerate the legacy electrical architecture and system-map projections.
    commit_system_model(architecture, revision=int(architecture.get("architecture_revision") or 1))
    # The system-model commit regenerates compatibility projections. Rebuild
    # this additive migration view from those final records so it cannot drift
    # from the component/material contracts consumed by electrical selection.
    architecture["component_requirements"] = component_requirements_projection(
        architecture.get("components") or [],
        architecture.get("materials") or [],
    )

    # Virtual Prototype is a separate, explicitly generated artifact.
    # Normal architecture generation must not create or persist one implicitly.
    architecture.pop("virtual_prototype", None)
    architecture.pop("virtual_prototype_diagnostics", None)
    architecture.pop("virtual_prototype_validation", None)

    result["architecture"] = architecture
    return result

def summarize_canvas(canvas):
    nodes = canvas.get("nodes", []) if isinstance(canvas, dict) else []
    edges = canvas.get("edges", []) if isinstance(canvas, dict) else []

    return {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes[:12],
        "edges": edges[:20],
    }


def component_ids_by_kind(architecture):
    by_kind = {}

    for component in architecture.get("components", []):
        kind = component_kind(component)
        by_kind.setdefault(kind, []).append(component["id"])

    return by_kind


def has_edge(architecture, from_kinds=None, to_kinds=None, wire_kind=None, label_terms=None):
    from_kinds = set(from_kinds or [])
    to_kinds = set(to_kinds or [])
    label_terms = label_terms or []

    component_by_id = {
        component["id"]: component
        for component in architecture.get("components", [])
    }

    for connection in architecture.get("connections", []):
        from_component = component_by_id.get(connection.get("from"))
        to_component = component_by_id.get(connection.get("to"))

        if not from_component or not to_component:
            continue

        from_kind = component_kind(from_component)
        to_kind = component_kind(to_component)

        if from_kinds and from_kind not in from_kinds:
            continue

        if to_kinds and to_kind not in to_kinds:
            continue

        if wire_kind and connection.get("wire_kind") != wire_kind:
            continue

        if label_terms:
            text = text_blob(
                connection.get("label"),
                connection.get("interface"),
                connection.get("wire"),
                connection.get("description"),
            )
            if not has_any(text, label_terms):
                continue

        return True

    return False

def connection_wire_kind_token(connection):
    wire_kind = str(connection.get("wire_kind") or "").strip().lower()
    kind = str(connection.get("kind") or "").strip().lower()

    if wire_kind in {"power", "data", "signal", "control", "mechanical"}:
        return "data" if wire_kind in {"signal", "control"} else wire_kind

    if kind in {"signal", "control", "data", "software_api", "human_interaction"}:
        return "data"
    if kind in {"resource", "power", "material"}:
        return "power"
    if kind in {"mechanical", "spatial"}:
        return "mechanical"

    return wire_kind or kind or "unknown"


def component_is_transparent_inline_node(component):
    """Parts that may sit inline between two real architecture blocks."""
    if not component:
        return False

    kind = component_kind(component)
    text = component_text(component)

    if kind == "passive":
        return has_any(text, [
            "resistor", "pullup", "pull-up", "pulldown", "pull-down",
            "gate resistor", "series resistor", "capacitor", "decoupling",
            "tvs", "diode", "snubber", "termination",
        ])

    if kind in {"connector", "external_interface"}:
        return has_any(text, [
            "connector", "terminal", "terminal block", "jst", "header",
            "socket", "plug", "port", "bus", "testpoint", "test point",
            "adapter", "jack", "cable", "trs", "trrs", "3.5mm", "audio",
            "usb", "usb-c", "lightning", "hdmi", "barrel", "rca",
        ])

    if kind == "support":
        return has_any(text, [
            "testpoint", "test point", "terminal", "harness", "connector",
            "bus", "wire label",
        ])

    if kind in {"communication", "controller"}:
        return has_any(text, [
            "level shifter", "level translator", "logic translator",
            "voltage translator", "signal translator", "isolator",
        ])

    return False


def has_path_between_kinds(
    architecture,
    from_kinds=None,
    to_kinds=None,
    wire_kinds=None,
    max_hops=3,
    allow_transparent=True,
    allowed_intermediate_kinds=None,
):
    """Like has_edge, but allows short paths through inline passives/connectors."""
    from_kinds = set(from_kinds or [])
    to_kinds = set(to_kinds or [])
    wire_kinds = set(wire_kinds or [])
    allowed_intermediate_kinds = set(
        allowed_intermediate_kinds or []
    )

    by_id = component_by_id(architecture)
    starts = []
    targets = set()

    for component in architecture.get("components", []):
        cid = component.get("id")
        kind = component_kind(component)
        if not cid:
            continue
        if kind in from_kinds:
            starts.append(cid)
        if kind in to_kinds:
            targets.add(cid)

    if not starts or not targets:
        return False

    adjacency = {}
    for connection in architecture.get("connections", []):
        if not connection_allowed_for_path(architecture, connection, wire_kinds):
            continue

        source = connection.get("from")
        target = connection.get("to")
        if not source or not target:
            continue

        adjacency.setdefault(source, set()).add(target)
        adjacency.setdefault(target, set()).add(source)

    queue = [(start, 0) for start in starts]
    visited = set(starts)

    while queue:
        current, depth = queue.pop(0)

        for neighbor in adjacency.get(current, set()):
            if neighbor in targets:
                return True

            if neighbor in visited:
                continue

            neighbor_component = by_id.get(neighbor)
            if not neighbor_component:
                continue

            if depth + 1 >= max_hops:
                continue

            neighbor_kind = component_kind(neighbor_component)

            can_traverse_neighbor = (
                (
                    allow_transparent
                    and component_is_transparent_inline_node(
                        neighbor_component
                    )
                )
                or neighbor_kind in allowed_intermediate_kinds
            )

            if can_traverse_neighbor:
                visited.add(neighbor)
                queue.append((neighbor, depth + 1))

    return False

def get_voltage_text(architecture):
    return text_blob(
        architecture.get("summary"),
        *[item.get("notes", "") for item in architecture.get("materials", [])],
        *[item.get("exact_part", "") for item in architecture.get("materials", [])],
        *[component.get("voltage", "") for component in architecture.get("components", [])],
    )

REVIEW_REQUIREMENT_TERMS = (
    "verify",
    "confirm",
    "calculate",
    "check",
    "datasheet",
    "termination",
    "120 ohm",
    "120ω",
    "bitrate",
    "dbc",
    "message id",
    "current budget",
    "combined current",
    "current draw",
    "current rating",
    "logic level",
    "exact pin",
    "exact pad",
    "bec current",
    "bec rating",
    "measure",
    "motor direction",
    "rotation direction",
    "firmware",
    "configure",
    "configuration",
    "calibration",
    "bench test",
    "before flying",
    "before use",
    "before soldering",
    "test",
)

STRUCTURAL_REQUIREMENT_TERMS = (
    "missing regulator",
    "missing can transceiver",
    "missing transceiver",
    "missing canh",
    "missing canl",
    "missing power path",
    "missing endpoint",
    "isolated important node",
)

def validation_requirement_is_review_only(requirement):
    status = str(
        requirement.get("status") or ""
    ).lower()

    text = text_blob(
        requirement.get("id"),
        requirement.get("requirement"),
        requirement.get("reason"),
        " ".join(
            as_list(requirement.get("related_component_ids"))
        ),
        " ".join(
            as_list(requirement.get("related_material_ids"))
        ),
    ).lower()

    # Structural meaning beats a misleading status such as needs_datasheet.
    if has_any(text, STRUCTURAL_REQUIREMENT_TERMS):
        return False

    if status in {
        "needs_datasheet",
        "uncertain",
        "unverified",
        "needs_verification",
    }:
        return True

    return has_any(text, REVIEW_REQUIREMENT_TERMS)

def validate_architecture(architecture):
    issues = []

    materials = architecture.get("materials", [])
    components = architecture.get("components", [])
    connections = architecture.get("connections", [])
    validation_requirements = architecture.get("validation_requirements", [])

    if not materials:
        issues.append("Architecture must include an exact materials list.")

    if not components:
        issues.append("Architecture must include major visual components.")

    if components and not connections:
        issues.append("Architecture must include connections between major components.")

    for dropped in architecture.get("_dropped_connections", []):
        issues.append(f"Connection references missing component and was dropped during normalization: {dropped}")

    component_ids = {component["id"] for component in components}

    for connection in connections:
        if connection.get("from") not in component_ids or connection.get("to") not in component_ids:
            issues.append(f"Connection references missing component: {connection}")
        if connection.get("from") and connection.get("from") == connection.get("to") and not connection_self_reference_is_internal(connection):
            issues.append(
                f"Connection modeling error: self-connection on {connection.get('from')} should identify the upstream/source and downstream/target endpoints separately."
            )

    for connection in connections:
        if connection_has_power_and_data_terms(connection):
            issues.append(
                "Connection modeling error: power and data/control appear merged into one connection. Show separate power and data/control edges."
            )

    for issue in validate_interface_model(architecture):
        issues.append(issue)

    connected_ids = set()
    for connection in connections:
        connected_ids.add(connection.get("from"))
        connected_ids.add(connection.get("to"))

    for component in components:
        kind = component_kind(component)

        optional_or_hidden = (
            component.get("selected_status") == "optional"
            or component.get("required") is False
            or component.get("render_in_graph") is False
        )

        external_context_only = component_is_nonpower_external(component)

        if optional_or_hidden or external_context_only:
            continue

        if (
            kind not in {"support", "passive"}
            and component["id"] not in connected_ids
            and len(components) > 1
        ):
            issues.append(
                f"Important component is isolated: {component['label']}"
            )

    if not validation_requirements:
        issues.append("Validation requirements missing: architecture must list what was verified, missing, failed, or needs a datasheet.")

    for requirement in validation_requirements:
        status = str(requirement.get("status") or "").lower()
        requirement_text = requirement.get("requirement", "unnamed requirement")

        if status in {"missing", "failed"}:
            issue_text = f"Validation requirement not satisfied: {requirement_text} is {status}."

            if validation_requirement_is_review_only(requirement):
                architecture.setdefault("review_warnings", []).append({
                    "code": "VALIDATION_REVIEW_NEEDED",
                    "severity": "warning",
                    "category": "verification",
                    "affected_type": "requirement",
                    "affected": requirement.get("id") or requirement_text,
                    "problem": issue_text,
                    "suggested_resolution": requirement.get("reason") or "Verify this before physical build or test.",
                    "repairability": "needs_lookup",
                    "blocks_buildability": False,
                })
            else:
                issues.append(issue_text)

        elif status == "needs_datasheet":
            architecture.setdefault("review_warnings", []).append({
                "code": "DATASHEET_REVIEW_NEEDED",
                "severity": "warning",
                "category": "verification",
                "affected_type": "requirement",
                "affected": requirement.get("id") or requirement_text,
                "problem": f"Validation review needed: {requirement_text} needs datasheet verification.",
                "suggested_resolution": "Verify the relevant voltage, current, interface, thermal, or mechanical rating from a datasheet.",
                "repairability": "needs_lookup",
                "blocks_buildability": False,
            })

    generic_compatibility_warnings = validate_generic_compatibility(architecture)

    for warning in generic_compatibility_warnings:
        issues.append(warning)

    for issue in validate_role_paths(architecture):
        issues.append(issue)

    return list(dict.fromkeys(issues))


def validate_role_paths(architecture):
    issues = []
    kinds = component_ids_by_kind(architecture)
    by_id = component_by_id(architecture)

    has_source = bool(kinds.get("power_source") or kinds.get("external_power_source"))
    has_regulator = bool(kinds.get("regulator"))
    has_controller = bool(kinds.get("controller") or kinds.get("computer"))
    has_driver = bool(kinds.get("driver"))
    has_sensor = bool(kinds.get("sensor"))
    has_external_tool = bool(kinds.get("external_tool"))

    for component in architecture.get("components", []):
        cid = component.get("id")
        kind = component_kind(component)

        # Passive mechanical loads (propellers, wheels, belts, gears, etc.)
        # are driven through a mechanical coupling to an actuator.  They must
        # never be sent through the electrical load-driver rule even when a
        # model supplied a stale canonical_role=actuator/load.
        if (
            kind != "mechanical_load"
            and component_requires_driver_path(component)
            and not component_is_self_contained_powered_module(component)
        ):
            if not load_has_driver_output_path(architecture, cid):
                issues.append(
                    f"Load driver path missing: {component.get('label') or cid} should connect to a properly rated driver/power stage unless it is an explicitly self-contained powered module."
                )

        if kind == "mechanical_load":
            if not mechanical_load_has_valid_path(architecture, cid):
                repairability = mechanical_path_repairability(architecture, component)
                issues.append({
                    "id": clean_id(f"mechanical_path_missing_{cid}", "mechanical_path_missing"),
                    "code": "MECHANICAL.PATH_MISSING",
                    "rule_id": "MECHANICAL.PATH_MISSING",
                    "severity": "structural_blocker",
                    "category": "mechanical_connectivity",
                    "subject_type": "component",
                    "subject_id": cid,
                    "message": (
                        f"Mechanical path missing: {component.get('label') or cid} should connect "
                        "mechanically to the actuator or structure that moves/holds it."
                    ),
                    "required_fields": ["mechanical_connection"],
                    "affected_ids": [cid],
                    "evidence": [{
                        "candidate_actuator_ids": [
                            candidate.get("id")
                            for candidate in as_list(architecture.get("components"))
                            if candidate.get("id") != cid
                            and component_is_mechanical_actuator_candidate(candidate)
                        ],
                    }],
                    "blocking": True,
                    "repairability": repairability,
                })

    if has_driver and not has_source:
        issues.append("Power source missing: drivers need a properly rated power source.")

    if has_driver and has_controller:
        if not has_path_between_kinds(
            architecture,
            from_kinds={"controller", "computer"},
            to_kinds={"driver"},
            wire_kinds={"data"},
            max_hops=5,
            allow_transparent=True,
            allowed_intermediate_kinds={
                "communication",
                "controller",
                "computer",
            },
        ):
            issues.append(
                "Control path missing: controller/computer-to-driver must be shown as a separate low-current data/control connection."
            )

    # Do not require a direct source/regulator -> driver power edge for every driver.
    # Low-side MOSFET switches are validated by validate_driver_interface_invariants().

    if has_sensor:
        for sensor_id in kinds.get("sensor") or []:
            if not sensor_has_valid_information_output(architecture, sensor_id):
                component = by_id.get(sensor_id, {})
                issues.append(
                    f"Sensor information path missing: {component.get('label') or sensor_id} should expose a signal/data/control output path to a compatible downstream module."
                )

    if has_regulator and has_driver:
        if regulator_feeds_driver_positive_power(architecture):
            issues.append(
                "Regulator/load path needs verification: regulators may only feed drivers or high-current loads when explicitly rated for the full load current."
            )

    if has_controller:
        for connection in architecture.get("connections", []):
            from_component = by_id.get(connection.get("from"))
            to_component = by_id.get(connection.get("to"))
            if not from_component or not to_component:
                continue
            if connection.get("wire_kind") == "power" and {component_kind(from_component), component_kind(to_component)} == {"controller", "actuator"}:
                connection_identity = connection_text(connection)
                controller = from_component if component_kind(from_component) == "controller" else to_component
                actuator = to_component if controller is from_component else from_component
                controller_is_source = str(connection.get("from") or "") == str(controller.get("id") or "")
                return_only = has_any(connection_identity, [
                    "gnd", "ground", "return", "0v", "vss", "battery negative",
                ]) and not has_any(connection_identity, ["vcc", "5v", "9v", "12v", "positive", "supply"])
                auxiliary_encoder_power = bool(
                    has_any(connection_identity, [
                        "encoder supply", "encoder return", "encoder vcc",
                        "encoder gnd", "enc_v", "enc_gnd", "quadrature supply",
                    ])
                    or (
                        has_any(connection_identity, ["encoder", "enc1", "enc2", "enc3", "enc4"])
                        and has_any(connection_identity, ["3v3", "5v", "gnd", "ground", "return", "vcc"])
                    )
                )
                controller_identity = component_text(controller)
                actuator_identity = component_text(actuator)
                source_terminal_text = text_blob(
                    connection.get("from_pin") if controller_is_source else connection.get("to_pin"),
                    connection.get("source_pin") if controller_is_source else connection.get("target_pin"),
                    connection.get("from_interface_id") if controller_is_source else connection.get("to_interface_id"),
                    connection.get("source_interface_id") if controller_is_source else connection.get("target_interface_id"),
                )
                explicit_auxiliary_rail = bool(
                    controller_is_source
                    and (
                        has_any(controller_identity, [
                            "bec output", "regulated output", "5v output", "9v output",
                            "aux power output", "peripheral power", "integrated regulator",
                        ])
                        or has_any(source_terminal_text, [
                            "3v3", "5v", "9v", "12v", "vcc", "vout", "bec", "aux",
                        ])
                    )
                    and has_any(connection_identity, [
                        "3v3", "5v", "9v", "12v", "vcc", "regulated", "bec", "positive supply",
                    ])
                    and has_any(actuator_identity, [
                        "beeper", "buzzer", "indicator", "status led", "vibration motor",
                        "small fan", "auxiliary",
                    ])
                    and (
                        component_is_self_contained_powered_module(actuator)
                        or has_any(actuator_identity, ["active buzzer", "powered beeper", "recovery buzzer module"])
                    )
                )
                if not (auxiliary_encoder_power or return_only or explicit_auxiliary_rail):
                    issues.append(
                        "Controller power misuse: logic controllers/computers should not directly power actuators unless the load is explicitly within the controller output rating."
                    )

    for connection in architecture.get("connections", []):
        from_component = by_id.get(connection.get("from"))
        to_component = by_id.get(connection.get("to"))
        if not from_component or not to_component:
            continue
        from_kind = component_kind(from_component)
        to_kind = component_kind(to_component)
        edge_kind = connection_wire_kind_token(connection)

        if "mechanical_structure" in {from_kind, to_kind} and edge_kind != "mechanical":
            issues.append(
                "Mechanical structure connection error: enclosures, boxes, cases, cabinets, frames, and mounts should use mechanical edges, not power/data edges."
            )

        if "support" in {from_kind, to_kind} and edge_kind in {"power", "data"}:
            issues.append(
                "Support part used as active path: holders, loose wiring, screws, breadboards, and other support parts should not be modeled as active source/driver/load graph nodes."
            )

    if has_external_tool:
        kind_map = component_kind_by_id(architecture)
        for connection in architecture.get("connections", []):
            if connection_touches_kind(connection, kind_map, "external_tool"):
                issues.append(
                    "External tool placement error: chargers, programmers, debug probes, fixtures, and test instruments should not appear in the live operating architecture unless the user explicitly asked for a bench-test setup."
                )

    return issues

def get_design_status(issues):
    blockers = blocking_issues_from(issues)
    return "needs_review" if blockers else "buildable_draft"


VAGUE_PART_TERMS = {
    "sensor", "a sensor", "generic sensor", "battery", "a battery", "lipo battery",
    "microcontroller", "a microcontroller", "mcu", "controller", "motor", "driver",
    "motor driver", "actuator", "display", "screen", "wire", "wires", "connector",
    "connectors", "resistor", "capacitor", "regulator", "power supply", "frame",
    "mechanical frame", "module", "board", "breadboard", "pcb", "tool", "charger",
}

SAFETY_UNCERTAINTY_TERMS = [
    "unknown",
    "tbd",
    "to be determined",
    "not sure",
    "missing",
    "uncertain",
    "needs_datasheet",
    "datasheet required",
]


def normalize_short_text(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def looks_vague_part_name(value):
    text = normalize_short_text(value)
    if not text:
        return True

    if text in VAGUE_PART_TERMS:
        return True

    # Single generic role words are not buildable parts.
    if len(text.split()) <= 2 and has_any(text, [
        "sensor", "battery", "controller", "microcontroller", "motor", "driver",
        "actuator", "display", "regulator", "module", "board", "frame", "wire",
    ]):
        return True

    return False


def material_needs_exact_part(material):
    category = str(material.get("category") or "").lower()
    name_text = normalize_short_text(material.get("name"))

    # Loose consumables can be specified by rating/size instead of brand/model.
    if category in {"tool", "support", "wiring", "passive"}:
        return False

    if has_any(name_text, ["wire", "screw", "standoff", "heat shrink", "zip tie", "connector", "resistor", "capacitor"]):
        return False

    return True


def validate_generic_build_readiness(result):
    architecture = result.get("architecture") or {}
    issues = []

    open_questions = [
        question_text(q).strip()
        for q in as_list(result.get("question_details") or result.get("questions"))
        if question_text(q).strip() and classify_question(q) == "required_blocking_question"
    ]
    for question in open_questions:
        issues.append(f"Open design question unanswered: {question}")

    for material in architecture.get("materials", []):
        material_id = material.get("id") or material.get("name") or "unnamed material"
        exact_part = material.get("exact_part") or material.get("name")
        notes = normalize_short_text(material.get("notes"))
        selected_status = normalize_selected_status(material.get("selected_status"), material, material.get("alternatives"))
        exact_part_text = normalize_short_text(exact_part)
        intentionally_unselected = bool(re.search(
            r"\b(?:tbd|to be determined|unselected|selection pending|pending selection|"
            r"select after|specified after|procure after|custom .* pending|"
            r"specification[ -]?controlled|custom)\b",
            exact_part_text,
            flags=re.IGNORECASE,
        ))

        # A selected BOM line may retain rejected/reference alternatives for
        # traceability.  The previous check treated the mere presence of an
        # ``alternatives`` list as an unresolved choice, even when
        # ``selected_status`` and ``exact_part`` already identified one chosen
        # item.  That produced false structural blockers which the architecture
        # auditor could not reproduce with the typed validator.
        choice_text = bool(re.search(
            r"\b(?:choose|choice|either|alternative|option)\b|\s+or\s+",
            exact_part_text,
            flags=re.IGNORECASE,
        ))
        unresolved_choice = (
            selected_status in {"uncertain", "alternative", "rejected"}
            or not exact_part_text
            or choice_text
        )

        if selected_status != "external" and unresolved_choice:
            if intentionally_unselected:
                issues.append(
                    f"BOM selection verification: {material_id} is intentionally unselected pending evidence or sizing. "
                    "Keep it visible as a verification item until one supported part is selected."
                )
            else:
                issues.append(
                    f"Unresolved BOM choice: {material_id} must be a single selected item before buildability is verified. "
                    "Move alternatives/options into alternatives or choose one exact selected part."
                )
        if selected_status in {"alternative", "rejected"}:
            continue
        if selected_status == "optional" and not material.get("required", False):
            continue
        if selected_status == "external":
            continue

        if re.search(r"https?://", str(exact_part or ""), flags=re.IGNORECASE):
            issues.append(
                f"BOM item naming error: {material_id} uses a URL as exact_part. Put the actual part/module name in exact_part and keep URLs in a separate source/url field if needed."
            )

        if material_needs_exact_part(material) and looks_vague_part_name(exact_part):
            issues.append(
                f"Vague BOM item: {material_id} must name an exact purchasable part or module before the design is build-ready."
            )

        if material.get("required", True) and not str(material.get("why") or "").strip():
            issues.append(f"BOM rationale missing: {material_id} needs a reason for why it is included.")

        if (
            material.get("selected_status") == "uncertain"
            or material.get("uncertainty")
            or any(term in notes for term in SAFETY_UNCERTAINTY_TERMS)
        ):
            if intentionally_unselected:
                issues.append(
                    f"BOM uncertainty verification: {material_id} remains specification-controlled pending the stated evidence, sizing, or datasheet check."
                )
            else:
                issues.append(
                    f"Unresolved BOM uncertainty: {material_id} contains uncertain notes. Resolve the rating/compatibility or block the design."
                )

    material_ids = {material.get("id") for material in architecture.get("materials", [])}
    materials_by_id = {material.get("id"): material for material in architecture.get("materials", []) if material.get("id")}
    for component in architecture.get("components", []):
        component_id = component.get("id") or component.get("label") or "unnamed component"
        part_id = component.get("part_id")
        bom_part_id = component.get("bom_part_id")
        bom_item_id = component.get("bom_item_id")
        source_material_id = component.get("_source_material_id")

        # Expanded graph instances are already one physical part each. They intentionally
        # do NOT expose the aggregate BOM id through part_id/bom_part_id, because the
        # frontend may multiply by material.quantity and create 16 ESCs/motors.
        if not component.get("quantity_expanded"):
            if not ((part_id and part_id in material_ids) or (bom_part_id and bom_part_id in material_ids) or (bom_item_id and bom_item_id in material_ids) or (source_material_id and source_material_id in material_ids)):
                issues.append(f"Component/BOM link missing: {component_id} must reference a real material part_id, bom_part_id, or canonical bom_item_id.")

        if looks_vague_part_name(component.get("label")) and component_kind(component) not in {"support", "passive"}:
            referenced_material_id = part_id if part_id in materials_by_id else bom_part_id if bom_part_id in materials_by_id else bom_item_id if bom_item_id in materials_by_id else source_material_id
            referenced_material = materials_by_id.get(referenced_material_id)

            material_name = ""
            if referenced_material:
                material_name = referenced_material.get("exact_part") or referenced_material.get("name") or ""

            if not material_name or looks_vague_part_name(material_name):
                issues.append(f"Vague visual component: {component_id} must use a specific module/part label.")
            else:
                architecture.setdefault("review_warnings", []).append({
                    "code": "VAGUE_VISUAL_LABEL_REPAIRED_BY_BOM",
                    "severity": "warning",
                    "category": "display",
                    "affected_type": "component",
                    "affected": component_id,
                    "problem": f"Component label '{component.get('label')}' is generic, but BOM has exact part '{material_name}'.",
                    "suggested_resolution": "Use the BOM exact part as the visual label.",
                    "repairability": "auto_display",
                    "blocks_buildability": False,
                })

        referenced_material_id = part_id if part_id in materials_by_id else bom_part_id if bom_part_id in materials_by_id else source_material_id
        referenced_material = materials_by_id.get(referenced_material_id)
        if referenced_material:
            ref_status = normalize_selected_status(
                referenced_material.get("selected_status"),
                referenced_material,
                referenced_material.get("alternatives"),
            )
            if ref_status in {"uncertain", "alternative"} or referenced_material.get("alternatives"):
                issues.append(
                    f"Selected architecture depends on unresolved BOM item: {component_id} references {referenced_material_id}. "
                    "Choose one selected item or keep the design as a draft with this dependency separated."
                )
            component_quantity = normalize_quantity_value(component.get("quantity"), 1)
            material_quantity = normalize_quantity_value(referenced_material.get("quantity"), 1)
            material_capacity = max(
                material_quantity,
                normalize_quantity_value(referenced_material.get("active_quantity") or 1, 1),
                normalize_quantity_value(referenced_material.get("graph_quantity") or 1, 1),
                normalize_quantity_value(referenced_material.get("total_unit_quantity") or 1, 1),
                material_quantity * normalize_quantity_value(referenced_material.get("units_per_package") or 1, 1),
            )
            package_text = material_text(referenced_material)
            complete_set_package = (
                str(referenced_material.get("quantity_unit") or "").lower() == "set"
                and (
                    has_any(package_text, [
                        "complete set", "full set", "matched set",
                        "one set is installed", "one set installed",
                        "one set is used", "set covers",
                    ])
                    or (
                        component_kind(component) == "mechanical_load"
                        and has_any(package_text, ["propeller set", "wheel set", "matched pair set"])
                    )
                )
            )
            if complete_set_package:
                # A complete set is one purchase package covering the full
                # aggregate component group.  Two complete propeller sets, for
                # example, cover two four-prop installations rather than two
                # individual propellers.
                material_capacity = max(
                    material_capacity,
                    component_quantity * max(material_quantity, 1),
                )
            component_functional_count = max(
                normalize_nonnegative_quantity(component.get("functional_multiplicity"), 0),
                normalize_nonnegative_quantity(component.get("channel_count"), 0),
                normalize_nonnegative_quantity(component.get("port_count"), 0),
                parse_functional_capacity(component.get("label"), component.get("name"), component.get("description")),
            )
            material_functional_capacity = max(
                normalize_nonnegative_quantity(referenced_material.get("functional_capacity"), 0),
                normalize_nonnegative_quantity(referenced_material.get("channel_count"), 0),
                normalize_nonnegative_quantity(referenced_material.get("port_count"), 0),
                normalize_nonnegative_quantity(referenced_material.get("position_count"), 0),
                parse_functional_capacity(
                    referenced_material.get("name"), referenced_material.get("exact_part"),
                    referenced_material.get("notes"), referenced_material.get("why"),
                ),
            )
            aggregate_capacity_covers = bool(
                component_functional_count > 1
                and material_functional_capacity > 0
                and material_functional_capacity * max(material_quantity, 1) >= component_functional_count
            )
            if component_quantity > material_capacity and not component.get("quantity_expanded") and not aggregate_capacity_covers:
                issues.append(
                    f"Quantity mismatch: {component_id} needs quantity {component_quantity}, but BoM item {referenced_material_id} provides only {material_capacity} physical unit(s)."
                )

    for step in architecture.get("workflow_steps", []):
        title = step.get("title") or f"step {step.get('order', '')}"
        if not step.get("component_ids"):
            issues.append(f"Workflow step incomplete: {title} must reference the relevant component_ids.")
        if not step.get("material_ids"):
            issues.append(f"Workflow step incomplete: {title} must reference the relevant material_ids.")
        if not step.get("connections_to_make"):
            issues.append(f"Workflow step incomplete: {title} must list concrete connections or assembly actions.")
        if not str(step.get("test") or "").strip():
            issues.append(f"Workflow step incomplete: {title} must include a verification test.")

    return list(dict.fromkeys(issues))


def build_blockers(issues, max_items=12):
    blockers = []
    for issue in blocking_issues_from(issues):
        clean = str(issue or "").strip()
        if clean and clean not in blockers:
            blockers.append(clean)
        if len(blockers) >= max_items:
            break
    return blockers



def architecture_text_for_archetype(result):
    architecture = (result or {}).get("architecture") or {}
    parts = [
        (result or {}).get("message", ""),
        architecture.get("title", ""),
        architecture.get("summary", ""),
        " ".join(str(x) for x in as_list(architecture.get("assumptions"))),
    ]
    for material in architecture.get("materials", []):
        parts.extend([
            material.get("id", ""),
            material.get("name", ""),
            material.get("exact_part", ""),
            material.get("why", ""),
            material.get("notes", ""),
        ])
    return text_blob(*parts)


def make_passed_validation_requirements(requirements):
    fixed = []
    seen = set()

    for index, requirement in enumerate(as_list(requirements)):
        if not isinstance(requirement, dict):
            continue

        req_id = clean_id(requirement.get("id") or f"requirement_{index + 1}")
        if req_id in seen:
            continue
        seen.add(req_id)

        fixed.append({
            "id": req_id,
            "requirement": str(requirement.get("requirement") or "Build-readiness requirement"),
            "status": "passed",
            "reason": str(requirement.get("reason") or "Resolved by the backend build compiler with a conservative starter configuration."),
            "related_material_ids": [str(item) for item in as_list(requirement.get("related_material_ids"))],
            "related_component_ids": [str(item) for item in as_list(requirement.get("related_component_ids"))],
        })

    defaults = [
        ("exact_bom_selected", "Exact purchasable BOM items are selected.", "Every required live module has a concrete example part."),
        ("power_path_valid", "Source, distribution, regulation, driver, and load power paths are separated.", "Power edges use dedicated power wire_kind connections."),
        ("signal_path_valid", "Low-current data/control paths are separated from power paths.", "Control and sensor edges use data wire_kind connections."),
        ("mechanical_path_valid", "Mechanical loads and structures are modeled as mechanical relationships.", "Mechanical edges use mechanical wire_kind connections."),
        ("ratings_selected", "Voltage/current/wire/protection ratings are selected conservatively.", "The starter configuration includes explicit source, driver, load, distribution, and wiring ratings."),
        ("workflow_complete", "Workflow steps include build actions and tests.", "Each step references materials/components and includes a verification test."),
    ]

    for req_id, requirement, reason in defaults:
        if req_id not in seen:
            fixed.append({
                "id": req_id,
                "requirement": requirement,
                "status": "passed",
                "reason": reason,
                "related_material_ids": [],
                "related_component_ids": [],
            })
            seen.add(req_id)

    return fixed


def requirement_status_from_issues(issues, fail_terms=None, verify_terms=None):
    issues = as_list(issues)
    fail_terms = fail_terms or []
    verify_terms = verify_terms or []

    structural_issues = [
        issue for issue in issues
        if issue_blocks_buildability(issue)
    ]

    review_issues = [
        issue for issue in issues
        if not issue_blocks_buildability(issue)
    ]

    structural_text = text_blob(*structural_issues)
    review_text = text_blob(*review_issues)

    if has_any(structural_text, fail_terms):
        return "failed"

    if review_issues or has_any(review_text, verify_terms):
        return "needs_verification"

    return "passed"


def backend_validation_requirement(req_id, requirement, status, reason, component_ids=None, material_ids=None):
    return {
        "id": req_id,
        "requirement": requirement,
        "status": status,
        "reason": reason,
        "related_material_ids": [str(item) for item in as_list(material_ids)],
        "related_component_ids": [str(item) for item in as_list(component_ids)],
    }


def derive_backend_validation_requirements(architecture, issues):
    issues = deduplicate_mixed_issues(issues)
    material_ids = [material.get("id") for material in architecture.get("materials", []) if material.get("id")]
    component_ids = [component.get("id") for component in architecture.get("components", []) if component.get("id")]

    exact_bom_status = requirement_status_from_issues(
        issues,
        fail_terms=["unresolved bom", "vague bom", "component/bom link missing", "quantity mismatch", "bom item naming error"],
        verify_terms=["bom uncertainty"],
    )
    power_status = requirement_status_from_issues(
        issues,
        fail_terms=["power source missing", "power path missing", "missing power path", "driver power path missing", "voltage mismatch", "power distribution rail error"],
        verify_terms=["power source sizing incomplete", "regulated logic power may be undersized", "rating incomplete"],
    )
    driver_status = requirement_status_from_issues(
        issues,
        fail_terms=["load driver path missing", "missing driver path", "output/load path incomplete", "controller power misuse"],
        verify_terms=[
            "driver/load rating incomplete",
            "output rating incomplete",
            "load driver path missing",
        ],
    )
    signal_status = requirement_status_from_issues(
        issues,
        fail_terms=[
            "functional signal path missing",
            "control path missing",
        ],
        verify_terms=[
            "sensor information path missing",
            "sensor processing missing",
            "interface compatibility unverified",
            "interface compatibility uncertain",
        ],
    )
    mechanical_status = requirement_status_from_issues(
        issues,
        fail_terms=["mechanical path missing", "mechanical structure connection error", "physical clearance mismatch", "mechanical structure"],
        verify_terms=["mechanical/support detail incomplete", "mount", "clearance"],
    )
    interface_status = requirement_status_from_issues(
        issues,
        fail_terms=["interface compatibility incompatible", "interface family mismatch", "constraint conflict"],
        verify_terms=["interface endpoint missing", "interface uncertainty unresolved", "interface compatibility unverified", "interface compatibility uncertain"],
    )
    workflow_status = requirement_status_from_issues(
        issues,
        fail_terms=["workflow step incomplete", "workflow", "component_ids", "material_ids", "connections_to_make"],
    )
    support_status = requirement_status_from_issues(
        issues,
        fail_terms=["support part used as active path", "tool placement error", "external tool placement error"],
        verify_terms=["protection missing", "wire gauge mismatch", "wire type mismatch"],
    )

    return [
        backend_validation_requirement("exact_bom_selected", "Exact BOM items are selected or unresolved choices are visible.", exact_bom_status, "Derived from normalized material/component checks.", material_ids=material_ids),
        backend_validation_requirement("power_path_valid", "Power source, distribution, regulation, and powered modules have a valid path.", power_status, "Derived from generic power-path and voltage/current checks.", component_ids=component_ids),
        backend_validation_requirement("driver_load_path_valid", "Driver/load stages have power input, control/input path, and output/load path when needed.", driver_status, "Derived from generic driver/load graph invariants.", component_ids=component_ids),
        backend_validation_requirement("signal_path_valid", "Signal, data, communication, and control paths are represented separately from power.", signal_status, "Derived from generic information-flow checks.", component_ids=component_ids),
        backend_validation_requirement("mechanical_path_valid", "Mechanical loads and structures use mechanical/spatial interfaces.", mechanical_status, "Derived from generic mechanical graph checks.", component_ids=component_ids),
        backend_validation_requirement("interface_families_compatible", "Connection endpoint families and structured constraints are compatible or explicitly unverified.", interface_status, "Derived from typed interface compatibility evaluation.", component_ids=component_ids),
        backend_validation_requirement("workflow_references_valid", "Workflow steps reference real materials/components and include checks.", workflow_status, "Derived from normalized workflow references.", component_ids=component_ids, material_ids=material_ids),
        backend_validation_requirement("support_tools_not_live_nodes", "Tools, support, loose passives, and consumables are not active live graph nodes.", support_status, "Derived from graph pruning and support/tool path checks.", component_ids=component_ids, material_ids=material_ids),
    ]



def _is_attachment_evidence_message(content):
    text = str(content or "").lstrip().lower()
    return text.startswith("user-uploaded pdf evidence for this architecture request:")


def prompt_latest_user_message(messages):
    # Attachment extraction is appended to the request as context, but it is
    # not a later user instruction and must never replace the actual prompt.
    for msg in reversed(as_list(messages)):
        if str(msg.get("role", "")).lower() != "user":
            continue
        content = str(msg.get("content", "") or "")
        if content.strip() and not _is_attachment_evidence_message(content):
            return content
    for msg in reversed(as_list(messages)):
        content = str(msg.get("content", "") or "")
        if content.strip():
            return content
    return ""


def is_new_build_request(text):
    text = str(text or "").lower()
    return bool(re.search(
        r"\b(build|make|create|design|help me make|help me build|i want to build|i need|can you make|generate)\b",
        text,
        flags=re.IGNORECASE,
    ))


def user_explicitly_references_canvas(text):
    text = str(text or "").lower()
    return has_any(text, [
        "this design", "this architecture", "current design", "current canvas",
        "existing design", "previous design", "modify it", "fix it", "change it",
        "add to it", "remove from it", "same build", "same project", "continue",
    ])


STOPWORD_TERMS = {
    "a", "an", "the", "and", "or", "to", "for", "with", "without", "into", "onto",
    "that", "this", "these", "those", "me", "my", "i", "you", "can", "help", "build",
    "make", "create", "design", "thing", "project", "system", "device", "using", "use",
    "from", "of", "in", "on", "as", "by", "it", "is", "are", "be", "plug", "connect",
    "connected", "wire", "wiring", "need", "needs", "want", "wants", "starter",
    "beginner", "simple", "basic",
}


def significant_prompt_terms(text):
    text = str(text or "").lower()
    tokens = re.findall(r"[a-z][a-z0-9+.#-]{2,}", text)
    terms = []
    for token in tokens:
        token = token.strip("-_")
        if not token or token in STOPWORD_TERMS:
            continue
        if token not in terms:
            terms.append(token)
    # Preserve a few meaningful phrases without tying the backend to any one product.
    for phrase in re.findall(r"[a-z0-9+.#-]+(?:\s+[a-z0-9+.#-]+){1,3}", text):
        words = [w for w in re.findall(r"[a-z][a-z0-9+.#-]{2,}", phrase) if w not in STOPWORD_TERMS]
        if len(words) >= 2:
            compact = " ".join(words)
            if compact not in terms:
                terms.append(compact)
    return terms[:18]


def architecture_search_text(result_or_architecture):
    if isinstance(result_or_architecture, dict) and "architecture" in result_or_architecture:
        architecture = result_or_architecture.get("architecture") or {}
        result = result_or_architecture
    else:
        architecture = result_or_architecture or {}
        result = {}

    parts = [
        result.get("message", ""),
        architecture.get("title", ""),
        architecture.get("summary", ""),
        " ".join(str(x) for x in as_list(architecture.get("assumptions"))),
        " ".join(str(x) for x in as_list(architecture.get("safety_notes"))),
        " ".join(str(x) for x in as_list(architecture.get("next_steps"))),
    ]
    for material in architecture.get("materials", []):
        parts.extend([
            material.get("id", ""),
            material.get("name", ""),
            material.get("category", ""),
            material.get("exact_part", ""),
            material.get("why", ""),
            material.get("notes", ""),
        ])
    for component in architecture.get("components", []):
        parts.extend([
            component.get("id", ""),
            component.get("label", ""),
            component.get("type", ""),
            component.get("role", ""),
            component.get("voltage", ""),
            " ".join(as_list(component.get("interfaces"))),
            " ".join(str(interface.get("name") or "") for interface in as_list(component.get("typed_interfaces")) if isinstance(interface, dict)),
            " ".join(str(capability.get("name") or "") for capability in as_list(component.get("capabilities")) if isinstance(capability, dict)),
            " ".join(str(item) for item in as_list(component.get("uncertainty"))),
        ])
    for connection in architecture.get("connections", []):
        parts.extend([
            connection.get("label", ""),
            connection.get("interface", ""),
            connection.get("wire", ""),
            connection.get("description", ""),
            connection.get("kind", ""),
            connection.get("compatibility_status", ""),
            connection.get("from_interface", ""),
            connection.get("to_interface", ""),
            connection.get("reason", ""),
        ])
    return text_blob(*parts)


def validate_prompt_intent_alignment(result, messages):
    """Deprecated compatibility shim; model contracts own prompt obligations."""
    return []

def should_ignore_canvas_for_prompt(messages):
    latest = prompt_latest_user_message(messages)
    return is_new_build_request(latest) and not user_explicitly_references_canvas(latest)


def safe_canvas_for_generation(messages, canvas):
    if should_ignore_canvas_for_prompt(messages):
        return {
            "node_count": 0,
            "edge_count": 0,
            "nodes": [],
            "edges": [],
            "ignored_previous_canvas": True,
            "reason": "Latest user message appears to request a new build rather than modifying the existing canvas."
        }
    return summarize_canvas(canvas)


def status_label_for_issues(issues):
    blockers = blocking_issues_from(issues)
    all_issues = review_issues_from(issues)
    blocker_text = text_blob(*blockers)

    if has_any(blocker_text, ["schema invalid"]):
        return "Schema invalid"

    if has_any(blocker_text, ["truncated", "incomplete generation"]):
        return "Incomplete generation"

    if has_any(blocker_text, ["incompatible", "unsafe", "contradictory", "not allowed"]):
        return "Unsafe/incompatible"

    if has_any(blocker_text, ["open design question", "question unanswered", "blocked until questions"]):
        return "Blocked until questions answered"

    if blockers:
        return "Needs structural fix"

    if all_issues:
        return "Needs verification"

    return "Ready concept"


def render_mode_for_issues(issues):
    return "blocked" if blocking_issues_from(issues) else "normal"


def debug_validation_enabled():
    return os.getenv("MAVERICK_DEBUG_VALIDATION", "").strip().lower() in {"1", "true", "yes", "on"}


GENERIC_EDGE_LABELS = {
    "resource", "data", "control", "connection", "signal", "power",
    "mechanical", "structural", "dependency", "material", "unknown",
}


def first_nonempty(*values):
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def normalize_wire_label_token(value):
    text = str(value or "").strip()
    text = re.sub(r"\s*(?:->|=>|\u2192)\s*", "_TO_", text)
    text = text.replace("+", "POS").replace("-", "NEG")
    text = re.sub(r"[^A-Za-z0-9]+", "_", text.upper())
    text = re.sub(r"_+", "_", text).strip("_")
    return text


def non_generic_wire_label(value):
    label = normalize_wire_label_token(value)
    if not label:
        return ""
    if label.lower() in GENERIC_EDGE_LABELS:
        return ""
    return label


def voltage_token_from_text(text):
    values = extract_voltage_values(text)
    if not values:
        return ""
    value = values[0]
    if abs(value - 3.3) < 0.15:
        return "3V3"
    if abs(value - round(value)) < 0.05:
        return f"{int(round(value))}V"
    return f"{str(value).replace('.', 'V')}V"


def terminal_for_connection_endpoint(connection, endpoint):
    prefix = "from" if endpoint == "from" else "to"
    terminal = first_nonempty(
        connection.get(f"{prefix}_terminal"),
        connection.get(f"{prefix}_pin"),
        connection.get(f"{prefix}_interface"),
        connection.get(f"{prefix}_interface_id"),
    )
    if terminal:
        return terminal
    component_id = connection.get(prefix) or connection.get(f"{prefix}_component_id") or prefix
    return f"{component_id} interface"


def infer_wire_role(connection):
    kind = normalize_connection_kind_from_text(
        connection.get("kind") or connection.get("primary_kind") or connection.get("wire_kind") or connection.get("interface"),
        connection,
    )
    text = connection_text(connection)
    if kind in {"mechanical", "spatial"} or str(connection.get("wire_kind") or "").lower() == "mechanical":
        return "mechanical"
    if kind == "safety":
        return "safety"
    if re.search(r"\b(common\s+ground|ground\s+reference|source\s+ground|ground\s+return|gnd_common|gnd only)\b", text, flags=re.IGNORECASE):
        return "ground"
    if has_any(text, [
        "switched return", "switched negative", "negative switched",
        "load return", "load negative", "fan negative switched",
        "low-side", "low side", "mosfet drain", "drain to load",
    ]):
        return "switched_return"
    if has_any(text, ["gate", "gate drive", "gpio", "pwm", "enable", "control"]):
        if kind in {"signal", "control", "data"} or str(connection.get("wire_kind") or "").lower() == "data":
            return "control"
    if kind == "resource" or str(connection.get("wire_kind") or "").lower() == "power":
        if has_any(text, ["regulated", "logic rail", "buck output", "regulator output", "vcc", "3.3v", "5v output", "5v rail"]):
            return "regulated_power"
        if has_any(text, ["load output", "driver output", "motor phase", "phase output", "load positive", "fan positive", "out+", "out-"]):
            return "load_output"
        if has_any(text, ["ground", "gnd"]) and not extract_voltage_values(text):
            return "ground"
        return "source_power"
    if kind == "control":
        return "control"
    if kind == "data":
        return "data"
    if kind == "signal":
        if has_any(text, ["sense", "feedback", "measurement", "sensor output"]):
            return "sense"
        return "signal"
    if kind in {"software_api", "human_interaction"}:
        return "data"
    return "unknown"


def infer_wire_label(connection, wire_role):
    existing = first_nonempty(
        connection.get("wire_label"),
        connection.get("net_name"),
        connection.get("wire"),
        connection.get("label"),
        connection.get("interface"),
    )
    existing_label = non_generic_wire_label(existing)
    text = connection_text(connection)
    voltage = voltage_token_from_text(text)

    if re.search(r"\bi2c\b", text, flags=re.IGNORECASE):
        has_sda = bool(re.search(r"\bsda\b", text, flags=re.IGNORECASE))
        has_scl = bool(re.search(r"\bscl\b", text, flags=re.IGNORECASE))
        if has_sda and not has_scl:
            return "I2C_SDA"
        if has_scl and not has_sda:
            return "I2C_SCL"
        return "I2C_BUS"
    if re.search(r"\bspi\b", text, flags=re.IGNORECASE):
        for label in ["MOSI", "MISO", "SCK", "CS"]:
            if re.search(rf"\b{label}\b", text, flags=re.IGNORECASE):
                return f"SPI_{label}"
        return "SPI_BUS"
    if re.search(r"\buart\b|\bserial\b", text, flags=re.IGNORECASE):
        if re.search(r"\btx\b", text, flags=re.IGNORECASE) and not re.search(r"\brx\b", text, flags=re.IGNORECASE):
            return "UART_TX"
        if re.search(r"\brx\b", text, flags=re.IGNORECASE) and not re.search(r"\btx\b", text, flags=re.IGNORECASE):
            return "UART_RX"
        return "UART_LINK"
    if wire_role == "ground":
        return "GND_COMMON"
    if wire_role == "switched_return":
        if "fan" in text:
            return "FAN_NEG_SWITCHED"
        if "motor" in text:
            return "MOTOR_NEG_SWITCHED"
        return "LOAD_NEG_SWITCHED"
    if wire_role == "load_output":
        prefix = "LOAD"
        if "fan" in text:
            prefix = "FAN"
        elif "motor" in text:
            prefix = "MOTOR"
        if has_any(text, ["positive", "pos", "out+", "+"]):
            return f"{prefix}_POS_{voltage or 'POWER'}"
        return f"{prefix}_LOAD_OUT"
    if wire_role == "regulated_power":
        if voltage == "3V3":
            return "3V3_LOGIC"
        if has_any(text, ["buck"]):
            return f"{voltage or 'REG'}_BUCK_OUT"
        return f"{voltage or 'REG'}_REG_OUT"
    if wire_role == "source_power":
        if has_any(text, ["usb-c", "usb c", "vbus"]):
            return f"USB_C_VBUS_{voltage}" if voltage else "USB_C_VBUS"
        if has_any(text, ["fuse", "fused"]):
            return f"{voltage or 'POWER'}_FUSED"
        if voltage:
            return f"{voltage}_POWER"
    if wire_role == "control":
        if "gate" in text:
            gpio_match = re.search(r"\bgpio\s*([0-9]+)\b", text, flags=re.IGNORECASE)
            return f"GPIO{gpio_match.group(1)}_GATE" if gpio_match else "GPIO_GATE"
        if "pwm" in text:
            return "PWM_CTRL"
        if existing_label:
            return existing_label
        return "CONTROL_SIGNAL"
    if wire_role == "data":
        if existing_label:
            return existing_label
        return "DATA_LINK"
    if wire_role == "signal":
        if existing_label:
            return existing_label
        return "SIGNAL_LINE"
    if wire_role == "sense":
        if existing_label:
            return existing_label
        return "SENSE_SIGNAL"
    if wire_role == "mechanical":
        if has_any(text, ["panel"]):
            return "PANEL_MOUNT"
        if has_any(text, ["grille", "grill"]):
            return "GRILLE_MOUNT"
        if has_any(text, ["standoff"]):
            return "BOARD_STANDOFFS"
        if existing_label:
            return existing_label
        return "MECHANICAL_MOUNT"
    if existing_label:
        return existing_label
    return non_generic_wire_label(connection.get("id")) or "UNVERIFIED_NET"


def human_net_name(wire_label):
    label = str(wire_label or "").replace("_", " ").strip()
    if not label:
        return "Unverified net"
    replacements = {
        "GND": "Ground",
        "GPIO": "GPIO",
        "I2C": "I2C",
        "SPI": "SPI",
        "UART": "UART",
        "PWM": "PWM",
        "USB C": "USB-C",
        "VBUS": "VBUS",
        "NEG": "negative",
        "POS": "positive",
        "REG": "regulated",
    }
    words = []
    for word in label.split():
        words.append(replacements.get(word, word if re.search(r"\d", word) else word.lower()))
    return " ".join(words).strip().capitalize()


def physical_wire_for_role(connection, wire_role):
    existing = str(connection.get("physical_wire") or connection.get("wire") or "").strip()
    if existing:
        return existing
    if wire_role in {"source_power", "regulated_power", "ground", "load_output", "switched_return"}:
        return "rated power conductor"
    if wire_role in {"signal", "data", "control", "sense"}:
        return "signal conductor"
    if wire_role == "mechanical":
        return "mounting hardware"
    return ""


def color_hint_for_role(wire_role, wire_label):
    label = str(wire_label or "").upper()
    if wire_role == "ground" or "GND" in label or "NEG" in label:
        return "black"
    if wire_role in {"source_power", "regulated_power", "load_output"} or "POS" in label or re.search(r"\b\d+V", label):
        return "red"
    if wire_role == "control":
        return "yellow"
    if wire_role == "data":
        return "blue"
    if wire_role in {"signal", "sense"}:
        return "green"
    return ""


def wire_member(label, role, from_terminal, to_terminal, group_id, debug_trace):
    wire_label = normalize_wire_label_token(label)
    return {
        "net_id": clean_id(wire_label, "net"),
        "net_name": human_net_name(wire_label),
        "wire_label": wire_label,
        "wire_role": role,
        "from_terminal": from_terminal,
        "to_terminal": to_terminal,
        "conductor_count": 1,
        "physical_wire": "signal conductor" if role in {"signal", "data", "control", "sense"} else "rated power conductor" if role != "mechanical" else "mounting hardware",
        "color_hint": color_hint_for_role(role, wire_label),
        "belongs_to_harness": group_id,
        "debug_trace": debug_trace,
    }


def infer_member_wires(connection, wire_role, wire_label, from_terminal, to_terminal, group_id):
    text = connection_text(connection)
    members = []
    debug = "Expanded from a multi-conductor connection so individual wires remain traceable."
    upper_label = str(wire_label or "").upper()

    if re.search(r"\bi2c\b", text, flags=re.IGNORECASE) and not upper_label.endswith(("SDA", "SCL")):
        members.append(wire_member("I2C_SDA", "data", f"{from_terminal} SDA", f"{to_terminal} SDA", group_id, debug))
        members.append(wire_member("I2C_SCL", "data", f"{from_terminal} SCL", f"{to_terminal} SCL", group_id, debug))

    elif re.search(r"\bspi\b", text, flags=re.IGNORECASE) and upper_label in {"SPI", "SPI_BUS", "DATA"}:
        for label in ["SPI_SCK", "SPI_MOSI", "SPI_MISO", "SPI_CS"]:
            members.append(wire_member(label, "data", f"{from_terminal} {label.split('_')[-1]}", f"{to_terminal} {label.split('_')[-1]}", group_id, debug))

    elif re.search(r"\buart\b|\bserial\b", text, flags=re.IGNORECASE) and upper_label in {"UART", "UART_LINK", "SERIAL"}:
        members.append(wire_member("UART_TX", "data", f"{from_terminal} TX", f"{to_terminal} RX", group_id, debug))
        members.append(wire_member("UART_RX", "data", f"{from_terminal} RX", f"{to_terminal} TX", group_id, debug))

    elif re.search(r"\bcan\b|can bus", text, flags=re.IGNORECASE):
        members.append(wire_member("CAN_H", "data", f"{from_terminal} CAN_H", f"{to_terminal} CAN_H", group_id, debug))
        members.append(wire_member("CAN_L", "data", f"{from_terminal} CAN_L", f"{to_terminal} CAN_L", group_id, debug))
        if re.search(r"\bgnd|ground|shield\b", text, flags=re.IGNORECASE):
            members.append(wire_member("GND_COMMON", "ground", f"{from_terminal} GND", f"{to_terminal} GND", group_id, debug))

    elif re.search(r"\busb\b", text, flags=re.IGNORECASE):
        members.append(wire_member("USB_VBUS", "source_power", f"{from_terminal} VBUS", f"{to_terminal} VBUS", group_id, debug))
        members.append(wire_member("USB_D_PLUS", "data", f"{from_terminal} D+", f"{to_terminal} D+", group_id, debug))
        members.append(wire_member("USB_D_MINUS", "data", f"{from_terminal} D-", f"{to_terminal} D-", group_id, debug))
        members.append(wire_member("USB_GND", "ground", f"{from_terminal} GND", f"{to_terminal} GND", group_id, debug))

    elif re.search(r"\bstereo\b|\btrs\b|\baudio\b", text, flags=re.IGNORECASE):
        members.append(wire_member("AUDIO_L", "signal", f"{from_terminal} L", f"{to_terminal} L", group_id, debug))
        members.append(wire_member("AUDIO_R", "signal", f"{from_terminal} R", f"{to_terminal} R", group_id, debug))
        members.append(wire_member("AUDIO_GND", "ground", f"{from_terminal} GND", f"{to_terminal} GND", group_id, debug))

    elif re.search(r"\bspeaker\b", text, flags=re.IGNORECASE):
        base = clean_id(wire_label or "speaker", "speaker").upper()
        base = re.sub(r"_(POS|NEG|PLUS|MINUS)$", "", base)
        members.append(wire_member(f"{base}_POS", "load_output", f"{from_terminal} +", f"{to_terminal} +", group_id, debug))
        members.append(wire_member(f"{base}_NEG", "load_output", f"{from_terminal} -", f"{to_terminal} -", group_id, debug))

    elif wire_role == "load_output" and re.search(
        r"\b3[- ]?phase\b|\bmotor phase\b|\bbrushless\b|\besc\b",
        text,
        flags=re.IGNORECASE,
    ):
        # An FC-to-ESC command harness often contains labels such as M1-M4 and
        # the word ESC, but it carries DShot/PWM control signals rather than
        # U/V/W motor power.  Only expand a three-phase bundle after the edge
        # has independently been classified as a physical load output.
        for label in ["MOTOR_PHASE_U", "MOTOR_PHASE_V", "MOTOR_PHASE_W"]:
            members.append(wire_member(label, "load_output", f"{from_terminal} {label[-1]}", f"{to_terminal} {label[-1]}", group_id, debug))

    elif re.search(r"\bstepper\b", text, flags=re.IGNORECASE):
        for label in ["STEPPER_A_PLUS", "STEPPER_A_MINUS", "STEPPER_B_PLUS", "STEPPER_B_MINUS"]:
            members.append(wire_member(label, "load_output", f"{from_terminal} {label}", f"{to_terminal} {label}", group_id, debug))

    elif wire_role in {"source_power", "regulated_power", "load_output"} and (
        re.search(r"\b(?:gnd|ground|pair|v\+|v-|\+|-)\b", text, flags=re.IGNORECASE)
        or "/" in from_terminal
        or "/" in to_terminal
    ):
        members.append(wire_member(wire_label, wire_role, from_terminal, to_terminal, group_id, debug))
        members.append(wire_member("GND_COMMON", "ground", f"{from_terminal} GND", f"{to_terminal} GND", group_id, debug))

    return members


def normalize_connection_wire_fields(connection):
    wire_role = str(connection.get("wire_role") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if wire_role not in {
        "source_power", "regulated_power", "ground", "signal", "data", "control",
        "switched_return", "load_output", "sense", "mechanical", "safety", "unknown",
    }:
        wire_role = infer_wire_role(connection)
    from_terminal = terminal_for_connection_endpoint(connection, "from")
    to_terminal = terminal_for_connection_endpoint(connection, "to")
    wire_label = non_generic_wire_label(connection.get("wire_label")) or infer_wire_label(connection, wire_role)
    group_id = first_nonempty(connection.get("belongs_to_harness"), connection.get("connection_group"))
    member_wires = [
        item for item in as_list(connection.get("member_wires"))
        if isinstance(item, dict) and str(item.get("wire_label") or "").strip()
    ]
    explicit_signal_role = bool(
        str(connection.get("signal_role") or "").strip()
        or as_list(connection.get("signal_roles"))
    )
    # A bundled bus edge can have inferred signal_roles before wire metadata is
    # expanded.  Those inferred roles must not suppress the visible per-wire
    # harness members expected by the renderer and validation tests.
    bundled_protocol_roles = bool(
        connection.get("protocol")
        and len(as_list(connection.get("signal_roles"))) > 1
        and (
            "/" in str(connection.get("from_pin") or "")
            or "/" in str(connection.get("to_pin") or "")
            or str(wire_label or "").upper().endswith("_BUS")
        )
    )
    if bundled_protocol_roles:
        explicit_signal_role = False
    if not group_id and member_wires:
        group_id = clean_id(f"{connection.get('id')}_harness", "connection_harness")
    if not group_id and wire_label.endswith("_BUS") and not explicit_signal_role:
        group_id = clean_id(f"{connection.get('id')}_{wire_label}_harness", "connection_harness")
    if not group_id and not explicit_signal_role and infer_member_wires(connection, wire_role, wire_label, from_terminal, to_terminal, "probe"):
        group_id = clean_id(f"{connection.get('id')}_harness", "connection_harness")
    if not member_wires and group_id and not explicit_signal_role:
        member_wires = infer_member_wires(connection, wire_role, wire_label, from_terminal, to_terminal, group_id)

    conductor_count = connection.get("conductor_count")
    try:
        conductor_count = int(conductor_count)
    except Exception:
        conductor_count = 0
    if conductor_count <= 0:
        conductor_count = len(member_wires) if member_wires else 1

    net_id = clean_id(connection.get("net_id") or wire_label, "net")
    connection.update({
        "net_id": net_id,
        "net_name": first_nonempty(connection.get("net_name"), human_net_name(wire_label)),
        "wire_label": wire_label,
        "wire_role": wire_role,
        "from_terminal": from_terminal,
        "to_terminal": to_terminal,
        "conductor_count": conductor_count,
        "physical_wire": physical_wire_for_role(connection, wire_role),
        "color_hint": first_nonempty(connection.get("color_hint"), color_hint_for_role(wire_role, wire_label)),
        "belongs_to_harness": group_id,
        "debug_trace": first_nonempty(
            connection.get("debug_trace"),
            f"Derived from {connection.get('kind') or connection.get('wire_kind') or 'connection'} connection {connection.get('id') or ''}."
        ),
    })
    if not non_generic_wire_label(connection.get("short_label")):
        connection["short_label"] = wire_label
    if not str(connection.get("detailed_label") or "").strip():
        connection["detailed_label"] = connection["net_name"]
    if member_wires:
        connection["member_wires"] = member_wires
    else:
        connection["member_wires"] = []

    # A USB connector is one physical interface carrying several conductor
    # classes.  Preserve the explicit VBUS/GND conductor semantics even when
    # the connector interface itself is typed as data.
    usb_terminal_text = text_blob(
        connection.get("label"), connection.get("interface"),
        connection.get("from_pin"), connection.get("to_pin"),
        connection.get("wire_label"), connection.get("wire_role"),
    )
    if re.search(r"\b(?:usb[_ -]?vbus|vbus|usb power)\b", usb_terminal_text, flags=re.IGNORECASE):
        connection["classification"] = "positive_power"
        connection["connection_kind"] = "positive_power"
        connection["wire_class"] = "positive_power"
    elif re.search(r"\b(?:usb[_ -]?gnd|usb ground)\b", usb_terminal_text, flags=re.IGNORECASE):
        connection["classification"] = "ground"
        connection["connection_kind"] = "ground"
        connection["wire_class"] = "ground"
    return connection


def normalize_connections_wire_fields(connections):
    return [normalize_connection_wire_fields(connection) for connection in connections]

def clone_connection_for_member(connection, member, index, total):
    wire_label = non_generic_wire_label(member.get("wire_label")) or f"{connection.get('wire_label')}_{index + 1}"

    clone = dict(connection)
    clone.update({
        "id": clean_id(f"{connection.get('id')}_{wire_label}", "connection_member"),
        "parent_connection_id": connection.get("id"),
        "is_render_member": True,
        "wire_label": wire_label,
        "net_id": clean_id(member.get("net_id") or wire_label, "net"),
        "net_name": first_nonempty(member.get("net_name"), human_net_name(wire_label)),
        "wire_role": first_nonempty(member.get("wire_role"), connection.get("wire_role")),
        "from_terminal": first_nonempty(member.get("from_terminal"), connection.get("from_terminal")),
        "to_terminal": first_nonempty(member.get("to_terminal"), connection.get("to_terminal")),
        "short_label": wire_label,
        "detailed_label": first_nonempty(member.get("net_name"), human_net_name(wire_label)),
        "parallelIndex": index,
        "parallelTotal": total,
        "belongs_to_harness": first_nonempty(
            connection.get("belongs_to_harness"),
            clean_id(f"{connection.get('id')}_harness", "harness"),
        ),
    })

    return clone

def build_render_connections(connections):
    render_connections = []

    for connection in connections:
        members = [
            member for member in as_list(connection.get("member_wires"))
            if isinstance(member, dict) and str(member.get("wire_label") or "").strip()
        ]

        if not members:
            render_connections.append(dict(connection))
            continue

        total = len(members)
        for index, member in enumerate(members):
            render_connections.append(clone_connection_for_member(connection, member, index, total))

    return render_connections

def add_parallel_lane_metadata(connections):
    groups = defaultdict(list)

    for connection in connections:
        a = connection.get("from")
        b = connection.get("to")
        if not a or not b:
            continue

        # Same visual endpoint pair shares a lane group.
        key = tuple(sorted([str(a), str(b)]))
        groups[key].append(connection)

    for group in groups.values():
        total = len(group)

        for index, connection in enumerate(group):
            connection["parallelIndex"] = int(connection.get("parallelIndex", index))
            connection["parallelTotal"] = int(connection.get("parallelTotal", total))
            connection["routing_group"] = first_nonempty(
                connection.get("belongs_to_harness"),
                clean_id(f"{connection.get('from')}_{connection.get('to')}_routing", "routing_group"),
            )

    return connections

def build_connection_review(connections):
    review = []
    for connection in connections:
        review.append({
            "connection_id": connection.get("id"),
            "net_id": connection.get("net_id"),
            "net_name": connection.get("net_name"),
            "wire_label": connection.get("wire_label"),
            "wire_role": connection.get("wire_role"),
            "from": connection.get("from"),
            "to": connection.get("to"),
            "from_terminal": connection.get("from_terminal"),
            "to_terminal": connection.get("to_terminal"),
            "conductor_count": connection.get("conductor_count"),
            "belongs_to_harness": connection.get("belongs_to_harness"),
            "member_wires": connection.get("member_wires") or [],
            "debug_trace": connection.get("debug_trace"),
        })
    return review


def workflow_step_mentions_wire(step, connections):
    existing = text_blob(*as_list(step.get("connections_to_make")))
    for connection in connections:
        if str(connection.get("wire_label") or "").lower() in existing:
            return True
        if str(connection.get("net_name") or "").lower() in existing:
            return True
    return False


def annotate_workflow_steps_with_wire_references(workflow_steps, connections):
    if not workflow_steps:
        return workflow_steps
    for step in workflow_steps:
        if workflow_step_mentions_wire(step, connections):
            continue
        component_ids = set(str(component_id) for component_id in as_list(step.get("component_ids")) if str(component_id or "").strip())
        if not component_ids:
            continue
        refs = connection_actions_for_workflow(component_ids, connections)
        existing = [str(item) for item in as_list(step.get("connections_to_make"))]
        for ref in refs:
            if ref not in existing:
                existing.append(ref)
        step["connections_to_make"] = existing[:12]
    return workflow_steps


def short_edge_display_label(connection):
    wire_label = non_generic_wire_label(connection.get("wire_label"))
    if wire_label:
        return wire_label
    kind = normalize_connection_kind_from_text(
        connection.get("kind") or connection.get("primary_kind") or connection.get("wire_kind") or connection.get("interface"),
        connection,
    )
    labels = {
        "resource": "Resource",
        "control": "Control",
        "data": "Data",
        "signal": "Signal",
        "mechanical": "Mechanical",
        "spatial": "Structural",
        "dependency": "Dependency",
        "software_api": "API",
        "human_interaction": "Human Input",
        "safety": "Safety",
        "material": "Resource",
        "lifecycle": "Dependency",
        "unknown": "Dependency",
    }
    fallback = labels.get(kind, "Dependency")
    return non_generic_wire_label(connection.get("id")) or fallback


def edge_visual_contract(connection):
    primary_kind = str(connection.get("kind") or connection.get("primary_kind") or "").lower()
    wire_kind = str(connection.get("wire_kind") or "").lower()
    connection_type = str(connection.get("connection_type") or "").lower()
    interface = str(connection.get("interface") or "").lower()
    label = str(connection.get("label") or "").lower()
    blob = text_blob(primary_kind, wire_kind, connection_type, interface, label, connection.get("wire"), connection.get("description"))

    if primary_kind in {"mechanical", "spatial"} or wire_kind == "mechanical":
        return {"visual_role": "mechanical", "edge_color_token": "mechanical", "edge_style": "dashed"}

    if primary_kind == "resource" or wire_kind == "power":
        if has_any(blob, ["5v", "3.3v", "regulated", "logic power", "vcc", "vin logic"]):
            return {"visual_role": "regulated_resource", "edge_color_token": "regulated_resource", "edge_style": "solid"}
        return {"visual_role": "resource", "edge_color_token": "resource", "edge_style": "solid"}

    if primary_kind in {"signal", "control", "data", "software_api", "human_interaction"} or wire_kind in {"data", "signal"}:
        return {"visual_role": primary_kind or "data", "edge_color_token": primary_kind or "data", "edge_style": "solid"}

    if primary_kind in {"dependency", "lifecycle", "safety", "material"}:
        return {"visual_role": primary_kind, "edge_color_token": primary_kind, "edge_style": "dotted"}

    return {"visual_role": "unknown", "edge_color_token": "unknown", "edge_style": "dotted"}

FUNCTIONAL_INLINE_TERMS = [
    # User-facing / signal-path controls
    "potentiometer", "volume pot", "volume control", "trim pot", "trimpot",
    "switch", "toggle switch", "slide switch", "pushbutton", "button",

    # Electrically meaningful inline passives
    "shunt", "current sense", "sense resistor", "voltage divider",
    "filter", "rc filter", "lc filter", "termination", "terminator",
    "pullup network", "pull-up network", "pulldown network", "pull-down network",

    # Protection/conversion inline parts
    "fuse", "polyfuse", "ptc", "tvs", "protection diode",
    "flyback diode", "rectifier", "bridge rectifier",

    # Functional connectors/adapters
    "input jack", "output jack", "panel jack", "terminal block",
    "interface connector", "adapter", "sink trigger", "pd trigger",
]

TEST_FIXTURE_TERMS = [
    "smoke stopper", "smokestopper", "bench test", "test fixture",
    "programmer", "debug probe", "oscilloscope", "multimeter",
    "charger", "balance charger", "soldering iron",
    "lab supply", "bench supply", "temporary", "temporary inline protector",
    "first-power-up", "first power-up", "heatshrink", "heat shrink",
    "screw", "standoff", "zip tie", "loose connector", "loose wire",
]

def component_edge_count(architecture, component_id):
    return sum(
        1
        for edge in architecture.get("connections", [])
        if edge.get("from") == component_id or edge.get("to") == component_id
    )

def component_is_test_fixture(component):
    # A live CAN/USB/Ethernet/etc. interface is not temporary merely because
    # its physical connector is called a screw terminal, port, or socket.
    if is_live_external_interface(component):
        return False

    kind = component_kind(component)
    explicit_text = normalize_short_text(text_blob(
        component.get("type"), component.get("category"), component.get("role")
    ))
    # Integrated controllers/regulators can contain a charger, USB port, test
    # header, or programming interface in their description.  Those words do
    # not make the entire live module a temporary fixture.
    if (
        kind in {"controller", "computer", "sensor", "communication", "driver", "display", "actuator", "regulator", "power_distribution"}
        and not has_any(explicit_text, ["tool", "bench", "test fixture", "programmer", "external charger", "balance charger"])
    ):
        return False

    text = component_text(component)

    # A charger IC/module that is part of the operating battery path is a live
    # architecture block, not an external bench charger.  BAT/LOAD/SYS/OUT
    # terminals or explicit power-path/load-sharing language are strong evidence.
    onboard_charger = bool(
        has_any(text, ["charger", "charging module", "charge controller"])
        and has_any(text, [
            "bat+", "bat-", "b+/b-", "load+", "load-", "out+", "out-",
            "load output", "sys output", "power path", "powerpath",
            "load sharing", "battery/load", "battery connector",
        ])
        and not has_any(text, [
            "balance charger", "external charger", "bench charger",
            "charging tool", "wall charger",
        ])
    )
    if onboard_charger:
        return False

    if (
        is_permanent_protection_text(text)
        or text_has_live_power_inline(text)
    ):
        return False

    return (
        has_any(text, TEST_FIXTURE_TERMS)
        or is_temporary_support_text(text)
    )

def component_is_functional_inline_element(component, architecture=None):
    if is_live_external_interface(component):
        return True

    text = component_text(component)
    kind = component_kind(component)

    if component.get("graph_central") or component.get("render_in_graph") is True:
        return True

    if kind in {"connector", "passive", "support", "power_distribution"} and has_any(text, FUNCTIONAL_INLINE_TERMS):
        return True

    # If a passive/connector is connected between two or more real graph nodes,
    # it is part of the architecture, not loose support material.
    if architecture and kind in {"passive", "connector"}:
        if component_edge_count(architecture, component.get("id")) >= 2:
            return True

    return False

def material_is_functional_inline_candidate(material):
    return has_any(material_text(material), FUNCTIONAL_INLINE_TERMS)

def component_is_support_or_toollike(component, architecture=None):
    kind = component_kind(component)

    if component_is_test_fixture(component):
        return True

    if text_has_live_power_inline(component_text(component)):
        return False

    if kind == "external_tool":
        return True

    if kind == "support":
        return True

    if kind == "passive":
        return not component_is_functional_inline_element(component, architecture)

    return False

def material_should_render_in_graph(material):
    """Return whether a BOM line represents a live architecture block.

    Materials are never promoted merely because they are required purchases.
    Optional items require an explicit opt-in, tools/assembly supplies remain in
    the BOM, and only live functional roles or explicit inline circuit elements
    are eligible for graph representation.
    """
    if (
        material.get("selected_status") == "optional"
        or material.get("required") is False
    ):
        return material.get("render_in_graph") is True

    if material.get("render_in_graph") is not None:
        return material.get("render_in_graph") is True

    kind = kind_from_material(material)
    text = material_text(material)

    if kind in {"external_tool", "support"} or is_temporary_support_text(text):
        return False

    if kind == "passive":
        return material_is_functional_inline_candidate(material)

    if kind == "mechanical_structure":
        return bool(has_any(text, [
            "frame", "chassis", "enclosure", "housing", "mount", "bracket",
            "mechanical structure",
        ]))

    if kind == "mechanical_load":
        return True

    return kind in {
        "power_source", "external_power_source", "power_distribution",
        "regulator", "controller", "computer", "sensor", "communication",
        "connector", "external_interface", "driver", "actuator", "display",
    }


def prune_non_graph_components(architecture):
    """Keep the graph focused on active architecture blocks.

    This is generic: passive/support/tool BOM items stay in materials/workflow, but
    are not rendered as major nodes unless the model explicitly made them central.
    """
    components = list(architecture.get("components", []))
    if not components:
        return architecture

    removed = set()
    kept = []
    for component in components:
        fixture_metadata = component.get("fixture_metadata") or {}
        retain_for_live_semantic_validation = component.get("active") is True and (
            fixture_metadata.get("holder_only") is True
            or fixture_metadata.get("operating_path") is True
        )
        if component.get("render_in_graph") is False and not retain_for_live_semantic_validation:
            component["active"] = False
            component["live"] = False
            component["support_only"] = True
            removed.add(component.get("id"))
            kept.append(component)
            continue
        if (
            component_is_support_or_toollike(component, architecture)
            and not component.get("graph_central")
            and not retain_for_live_semantic_validation
        ):
            component["render_in_graph"] = False
            component["active"] = False
            component["live"] = False
            component["support_only"] = True
            removed.add(component.get("id"))
            kept.append(component)
            continue
        kept.append(component)

    if removed:
        architecture["components"] = kept
        architecture["connections"] = [
            connection for connection in architecture.get("connections", [])
            if connection.get("from") not in removed and connection.get("to") not in removed
        ]
        architecture["removed_non_graph_nodes"] = sorted(str(x) for x in removed if x)
    return architecture

def connection_touches_component(connection, component_id):
    return connection.get("from") == component_id or connection.get("to") == component_id


def component_is_collapsible_non_graph_node(component):
    fixture_metadata = component.get("fixture_metadata") or {}
    if component.get("active") is True and (
        fixture_metadata.get("holder_only") is True
        or fixture_metadata.get("operating_path") is True
    ):
        return False
    if is_live_external_interface(component):
        return False

    kind = component_kind(component)

    return (
        component_is_test_fixture(component)
        or kind == "external_tool"
        or (
            kind == "support"
            and not component_is_functional_inline_element(component)
        )
    )


def connection_polarity_token(connection):
    explicit = normalize_short_text(connection.get("polarity"))
    if explicit in {"positive", "return", "ground", "negative"}:
        return "return" if explicit in {"return", "ground", "negative"} else "positive"

    # Use endpoint identity before prose. Descriptions can mention both rails,
    # while labels and pins normally identify the actual conductor.
    identity_text = text_blob(
        connection.get("label"),
        connection.get("interface"),
        connection.get("from_pin"),
        connection.get("to_pin"),
    )
    if has_any(identity_text, [
        "ground", "gnd", "return", "negative", "battery -", "bat-",
        "xt60 -", "black", "0v",
    ]):
        return "return"
    if has_any(identity_text, [
        "positive", "vbat", "battery +", "bat+", "xt60 +", "red",
        "vcc", "vin", "5v", "12v", "24v",
    ]):
        return "positive"
    return "unknown"


def make_bypass_connection(source_id, target_id, in_edge, out_edge, removed_id, index):
    in_text = connection_text(in_edge)
    out_text = connection_text(out_edge)
    combined_text = text_blob(in_text, out_text)

    operating_kind = edge_operating_kind(in_edge)
    wire_kind = "power" if operating_kind == "power" or has_any(combined_text, [
        "power", "battery", "vbat", "vin", "vout", "5v", "12v", "24v",
        "gnd", "ground", "xt60", "vcc",
    ]) else "mechanical" if operating_kind == "mechanical" else "data"

    label = first_nonempty(
        out_edge.get("label"),
        in_edge.get("label"),
        f"{source_id}_TO_{target_id}",
    )

    return {
        "id": clean_id(f"bypass_{removed_id}_{source_id}_to_{target_id}_{index}", "connection"),
        "from": source_id,
        "to": target_id,
        "label": label,
        "interface": first_nonempty(out_edge.get("interface"), in_edge.get("interface")),
        "wire_kind": wire_kind,
        "from_pin": first_nonempty(in_edge.get("from_pin"), in_edge.get("to_pin")),
        "to_pin": first_nonempty(out_edge.get("to_pin"), out_edge.get("from_pin")),
        "wire": first_nonempty(out_edge.get("wire"), in_edge.get("wire")),
        "description": (
            "Live operating graph bypasses a removed bench/support fixture. "
            "Use the removed fixture only during workflow bring-up/testing."
        ),
        "kind": "resource" if wire_kind == "power" else "mechanical" if wire_kind == "mechanical" else "data",
        "direction": "output",
        "from_interface_id": first_nonempty(in_edge.get("from_interface_id"), in_edge.get("to_interface_id")),
        "to_interface_id": first_nonempty(out_edge.get("to_interface_id"), out_edge.get("from_interface_id")),
        "compatibility_status": "compatible",
        "reason": "Bench/support fixture removed from live architecture; endpoints remain directly connected for operating graph validation.",
        "assumptions": ["Bench/test fixture is inserted temporarily only during bring-up."],
        "polarity": (
            connection_polarity_token(out_edge)
            if connection_polarity_token(out_edge) != "unknown"
            else connection_polarity_token(in_edge)
        ),
        "classification": (
            "ground"
            if (
                connection_polarity_token(out_edge) == "return"
                or (connection_polarity_token(out_edge) == "unknown" and connection_polarity_token(in_edge) == "return")
            )
            else "positive_power"
            if (
                connection_polarity_token(out_edge) == "positive"
                or (connection_polarity_token(out_edge) == "unknown" and connection_polarity_token(in_edge) == "positive")
            )
            else None
        ),
        "signal_roles": (
            ["GROUND"]
            if (
                connection_polarity_token(out_edge) == "return"
                or (connection_polarity_token(out_edge) == "unknown" and connection_polarity_token(in_edge) == "return")
            )
            else ["POSITIVE"]
            if (
                connection_polarity_token(out_edge) == "positive"
                or (connection_polarity_token(out_edge) == "unknown" and connection_polarity_token(in_edge) == "positive")
            )
            else []
        ),
        "confidence": min(
            normalize_confidence(in_edge.get("confidence"), 0.75),
            normalize_confidence(out_edge.get("confidence"), 0.75),
        ),
    }


def collapse_non_graph_live_nodes(architecture):
    components = list(architecture.get("components", []))
    connections = list(architecture.get("connections", []))

    removable_ids = {
        component.get("id")
        for component in components
        if component.get("id") and component_is_collapsible_non_graph_node(component)
    }

    if not removable_ids:
        return architecture

    removed_components = [
        component for component in components
        if component.get("id") in removable_ids
    ]

    architecture["test_fixtures"] = as_list(architecture.get("test_fixtures")) + [
        component for component in removed_components
        if component_is_test_fixture(component) or component_kind(component) == "external_tool"
    ]
    support_tool_warnings = as_list(architecture.get("support_tool_warnings"))
    for component in removed_components:
        if component_is_test_fixture(component) or component_kind(component) in {"external_tool", "support"}:
            label = first_nonempty(component.get("label"), component.get("name"), component.get("id"))
            support_tool_warnings.append(temporary_support_review_message(label))
    architecture["support_tool_warnings"] = list(dict.fromkeys(support_tool_warnings))

    bypasses = []
    seen_bypass_keys = set()

    for removed_id in removable_ids:
        incoming = [
            edge for edge in connections
            if edge.get("to") == removed_id and edge.get("from") not in removable_ids
        ]
        outgoing = [
            edge for edge in connections
            if edge.get("from") == removed_id and edge.get("to") not in removable_ids
        ]

        for in_edge in incoming:
            for out_edge in outgoing:
                source_id = in_edge.get("from")
                target_id = out_edge.get("to")
                if not source_id or not target_id or source_id == target_id:
                    continue
                removed_component = next((component for component in removed_components if component.get("id") == removed_id), {})
                removed_text = component_text(removed_component)
                if not should_bypass_temporary_support(removed_text, in_edge, out_edge):
                    continue

                incoming_polarity = connection_polarity_token(in_edge)
                outgoing_polarity = connection_polarity_token(out_edge)
                if (
                    incoming_polarity != "unknown"
                    and outgoing_polarity != "unknown"
                    and incoming_polarity != outgoing_polarity
                ):
                    continue
                bypass_polarity = (
                    outgoing_polarity
                    if outgoing_polarity != "unknown"
                    else incoming_polarity
                )

                key = (
                    source_id,
                    target_id,
                    connection_wire_kind_token(in_edge),
                    connection_wire_kind_token(out_edge),
                    bypass_polarity,
                )
                if key in seen_bypass_keys:
                    continue

                seen_bypass_keys.add(key)
                bypasses.append(
                    make_bypass_connection(source_id, target_id, in_edge, out_edge, removed_id, len(bypasses))
                )

    architecture["components"] = [
        component for component in components
        if component.get("id") not in removable_ids
    ]

    architecture["connections"] = [
        connection for connection in connections
        if connection.get("from") not in removable_ids and connection.get("to") not in removable_ids
    ] + bypasses

    architecture["removed_non_graph_nodes"] = sorted(
        set(as_list(architecture.get("removed_non_graph_nodes"))) | {str(x) for x in removable_ids}
    )

    return architecture

def connection_is_esc_motor_phase_connection(architecture, connection):
    by_id = component_by_id(architecture)
    from_component = by_id.get(connection.get("from"))
    to_component = by_id.get(connection.get("to"))

    if not from_component or not to_component:
        return False

    text = text_blob(
        component_text(from_component),
        component_text(to_component),
        connection_text(connection),
    )

    return (
        component_kind(from_component) == "driver"
        and component_kind(to_component) == "actuator"
        and has_any(text, ["esc", "4-in-1", "4 in 1", "blheli", "electronic speed controller"])
        and has_any(text, ["motor", "phase", "m1a", "m1b", "m1c", "motor1_phases"])
    )


def expand_multichannel_driver_outputs(architecture):
    """Keep aggregate multi-channel driver edges canonical for validation.

    A single ESC-to-motors edge attached to a component with quantity > 1 is
    complete at architecture level.  Do not invent per-channel interface IDs;
    rendering can fan out the aggregate edge independently.
    """
    components = component_by_id(architecture)
    connections = list(architecture.get("connections", []))
    for connection in connections:
        if not connection_is_esc_motor_phase_connection(architecture, connection):
            continue
        target = components.get(connection.get("to"), {})
        quantity = normalize_quantity_value(target.get("quantity"), 1)
        connection["aggregate_repeated_load"] = quantity > 1
        connection["multiplicity"] = max(int(quantity), 1)
        connection["validation_scope"] = "aggregate"
    architecture["connections"] = connections
    return architecture

def ensure_external_power_source_node(architecture):
    architecture = architecture or {}
    components = architecture.setdefault("components", [])
    materials = architecture.setdefault("materials", [])
    connections = architecture.setdefault("connections", [])

    kinds = component_ids_by_kind(architecture)
    if kinds.get("power_source") or kinds.get("external_power_source"):
        return architecture

    connector = next(
        (
            component for component in components
            if component_kind(component) == "connector"
            and has_any(
                component_text(component),
                ["usb-c", "usb c", "vbus", "5v", "power input", "power-only"]
            )
        ),
        None,
    )

    if not connector:
        return architecture

    mat_id = "mat_external_usb_c_5v_supply"
    comp_id = "external_usb_c_5v_supply"

    if not any(material.get("id") == mat_id for material in materials):
        materials.insert(0, {
            "id": mat_id,
            "name": "External USB-C 5V wall adapter or power bank",
            "category": "Power Source",
            "quantity": 1,
            "required": True,
            "exact_part": "USB-C 5V power adapter, 2A minimum, 3A recommended",
            "why": "Provides operating 5V power for the controller and amplifier modules.",
            "notes": "User-provided external supply. Verify current rating before build."
        })

    if not any(component.get("id") == comp_id for component in components):
        components.insert(0, {
            "id": comp_id,
            "label": "USB-C 5V Supply",
            "type": "Power Source",
            "layer": "power",
            "role": "External 5V operating power source",
            "part_id": mat_id,
            "voltage": "5V, 2A minimum / 3A recommended",
            "interfaces": ["5V_OUT", "GND"],
            "pins": ["VBUS", "GND"],
            "quantity": 1,
            "description": "External USB-C adapter or power bank feeding the build.",
            "assumptions": ["User provides a properly rated USB-C 5V supply."],
            "uncertainty": [],
            "verification_status": "unverified"
        })

    edge_id = f"conn_{comp_id}_to_{connector.get('id')}"
    if not any(connection.get("id") == edge_id for connection in connections):
        connections.insert(0, {
            "id": edge_id,
            "from": comp_id,
            "to": connector.get("id"),
            "label": "USB_C_5V_IN",
            "interface": "USB-C VBUS/GND",
            "wire_kind": "power",
            "from_pin": "VBUS/GND",
            "to_pin": "VBUS/GND",
            "wire": "USB-C cable",
            "description": "External 5V supply feeds the USB-C receptacle.",
            "kind": "resource",
            "direction": "output",
            "from_interface_id": "5V_OUT",
            "to_interface_id": "VBUS",
            "compatibility_status": "compatible",
            "reason": "USB-C 5V source feeds receptacle VBUS and GND.",
            "assumptions": ["Supply current rating still must be verified."],
            "confidence": 0.9
        })

    return architecture

def component_from_material(material):
    kind = kind_from_material(material)
    component_id = f"comp_{clean_id(material.get('id') or material.get('name'), 'material')}"

    return {
        "id": component_id,
        "label": strip_quantity_artifacts(material.get("exact_part") or material.get("name") or component_id),
        "type": canonical_type_for_kind(kind),
        "layer": canonical_layer_for_kind(kind),
        "role": layout_role_for_kind(kind) if "layout_role_for_kind" in globals() else kind,
        "part_id": material.get("id"),
        "voltage": material.get("voltage") or "",
        "interfaces": [],
        "pins": [],
        "quantity": material.get("quantity") or 1,
        "description": material.get("why") or material.get("notes") or "",
        "assumptions": [],
        "uncertainty": [],
        "verification_status": material.get("verification_status") or "unverified",
    }




_ENDPOINT_MATCH_STOPWORDS = {
    "a", "an", "the", "component", "device", "module", "part", "node",
    "external", "internal", "ground", "air", "airborne", "front", "rear",
    "left", "right", "primary", "secondary", "one", "two",
}


def _endpoint_match_tokens(value):
    return {
        token
        for token in re.findall(r"[a-z0-9]+", str(value or "").lower())
        if len(token) > 1 and token not in _ENDPOINT_MATCH_STOPWORDS
    }


def _unique_material_for_missing_endpoint(endpoint_id, materials):
    """Resolve a dangling connection endpoint to one unambiguous BOM item.

    This is intentionally narrower than fuzzy component generation: the endpoint
    must already be asserted by one or more architecture connections, and a
    single non-tool material must clearly describe the same physical item.
    """
    endpoint_tokens = _endpoint_match_tokens(endpoint_id)
    if not endpoint_tokens:
        return None

    scored = []
    endpoint_key = clean_id(endpoint_id, "endpoint")
    for material in materials:
        if not isinstance(material, dict) or not material.get("id"):
            continue
        kind = kind_from_material(material)
        if kind in {"support", "external_tool", "mechanical_structure", "mechanical_load"}:
            continue
        identity = text_blob(
            material.get("id"), material.get("name"), material.get("exact_part"),
            material.get("category"),
        )
        material_tokens = _endpoint_match_tokens(identity)
        overlap = endpoint_tokens & material_tokens
        if not overlap:
            continue
        material_key = clean_id(material.get("id"), "material")
        score = 4 * len(overlap)
        if endpoint_tokens.issubset(material_tokens):
            score += 4
        if endpoint_key == material_key:
            score += 12
        elif endpoint_key.endswith(material_key) or material_key.endswith(endpoint_key):
            score += 5
        scored.append((score, material))

    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def _recovered_endpoint_kind(endpoint_id, material):
    identity = text_blob(
        endpoint_id,
        material.get("id"), material.get("name"), material.get("exact_part"),
        material.get("category"), material.get("why"),
    )
    semantic = semantic_kind_override_from_text(identity)
    if semantic in {
        "controller", "computer", "sensor", "driver", "actuator", "display",
        "power_source", "external_power_source", "power_distribution", "regulator",
        "communication", "connector", "passive",
    }:
        return semantic
    if has_any(identity, ["monitor", "display", "screen", "lcd"]):
        return "display"
    if text_is_concrete_power_source(identity):
        return "external_power_source" if has_any(identity, ["external", "monitor battery"]) else "power_source"
    if text_is_rf_antenna(identity) or has_any(identity, ["receiver", "transmitter", "radio", "vtx"]):
        return "communication"
    return kind_from_material(material)


def _recover_missing_connection_components(architecture, components, materials):
    component_ids = {component.get("id") for component in components if component.get("id")}
    connections = [item for item in architecture.get("connections") or [] if isinstance(item, dict)]
    missing_ids = []
    for connection in connections:
        for endpoint in (connection.get("from"), connection.get("to")):
            if endpoint and endpoint not in component_ids and endpoint not in missing_ids:
                missing_ids.append(endpoint)

    recovered = []
    for endpoint_id in missing_ids:
        material = _unique_material_for_missing_endpoint(endpoint_id, materials)
        if not material:
            continue
        endpoint_pins = []
        endpoint_interfaces = []
        for connection in connections:
            if connection.get("from") == endpoint_id:
                pin = first_nonempty(connection.get("from_pin"), connection.get("from_interface"))
            elif connection.get("to") == endpoint_id:
                pin = first_nonempty(connection.get("to_pin"), connection.get("to_interface"))
            else:
                continue
            if pin and pin not in endpoint_pins:
                endpoint_pins.append(pin)
            interface = first_nonempty(connection.get("interface"), connection.get("label"))
            if interface and interface not in endpoint_interfaces:
                endpoint_interfaces.append(interface)
        if not endpoint_pins:
            continue

        kind = _recovered_endpoint_kind(endpoint_id, material)
        if kind in {"support", "external_tool", "mechanical_structure", "mechanical_load"}:
            continue
        component = component_from_material(material)
        component.update({
            "id": endpoint_id,
            "type": canonical_type_for_kind(kind),
            "layer": canonical_layer_for_kind(kind),
            "role": first_nonempty(material.get("why"), f"Recovered connected endpoint for {endpoint_id}."),
            "pins": endpoint_pins,
            "interfaces": endpoint_interfaces,
            "render_in_graph": True,
            "support_only": False,
            "active": True,
            "live": True,
            "recovered_from_connection_endpoints": True,
        })
        components.append(component)
        component_ids.add(endpoint_id)
        recovered.append({
            "component_id": endpoint_id,
            "material_id": material.get("id"),
            "pins": list(endpoint_pins),
            "reason": "Missing canonical endpoint restored from a unique BOM match and explicit connection pins.",
        })

    if recovered:
        architecture.setdefault("_endpoint_component_repairs", []).extend(recovered)
    return recovered


def normalize_connection_component_endpoints(architecture):
    """Normalize every connection endpoint to a real component id.

    LLM output sometimes puts a valid-but-wrong component id in ``from``/``to``
    while placing the intended BOM material id in ``from_interface_id`` or
    ``to_interface_id``. Exact BOM references are stronger evidence than the
    contradictory component id, so repair those endpoints before validation.
    """
    architecture = architecture or {}

    # Recompute endpoint failures from the current graph on every pass.  Older
    # normalization snapshots may describe endpoints that a later canonical
    # recovery already restored; carrying those stale entries forward creates
    # false blockers even though the live graph is now complete.
    if architecture.get("_dropped_connections"):
        architecture.setdefault("_historical_dropped_connections", []).extend(
            list(architecture.get("_dropped_connections") or [])
        )
    architecture["_dropped_connections"] = []

    components = list(architecture.get("components") or [])
    materials = list(architecture.get("materials") or [])
    material_by_id = {
        material.get("id"): material
        for material in materials
        if material.get("id")
    }

    component_ids = {
        component.get("id")
        for component in components
        if component.get("id")
    }

    _recover_missing_connection_components(architecture, components, materials)
    component_ids = {
        component.get("id")
        for component in components
        if component.get("id")
    }

    # Seed BOM-material -> existing-component mappings from component.part_id.
    # Only use an existing mapping when it is unambiguous.
    material_component_candidates = {}
    for component in components:
        component_id = component.get("id")
        part_id = component.get("part_id")
        if component_id and part_id in material_by_id:
            material_component_candidates.setdefault(part_id, []).append(component_id)

    material_component_id = {
        material_id: candidate_ids[0]
        for material_id, candidate_ids in material_component_candidates.items()
        if len(set(candidate_ids)) == 1
    }

    def ensure_component_for_material(material_id):
        if not material_id:
            return None

        if material_id in component_ids:
            return material_id

        existing_component_id = material_component_id.get(material_id)
        if existing_component_id in component_ids:
            return existing_component_id

        material = material_by_id.get(material_id)
        if not material:
            return None

        kind = kind_from_material(material)

        # Loose support items and external tools belong in the BOM/workflow,
        # not as live graph nodes. A passive may be a real inline element
        # (diode, resistor, fuse, termination), so allow it when an edge
        # explicitly references it.
        if kind in {"support", "external_tool"}:
            return None

        component = component_from_material(material)
        base_id = component["id"]
        candidate_id = base_id
        suffix = 2

        while candidate_id in component_ids:
            candidate_id = f"{base_id}_{suffix}"
            suffix += 1

        component["id"] = candidate_id
        components.append(component)
        component_ids.add(candidate_id)
        material_component_id[material_id] = candidate_id
        return candidate_id

    def component_from_exact_material_reference(value):
        # Only exact BOM ids qualify. Ordinary pin/interface ids such as
        # GPIO23, VIN, VCC, CANH, and 3V3 are left untouched.
        if value not in material_by_id:
            return None
        return ensure_component_for_material(value)

    fixed_connections = []

    for connection in architecture.get("connections") or []:
        if not isinstance(connection, dict):
            continue

        original_source = connection.get("from")
        original_target = connection.get("to")
        source = original_source
        target = original_target

        # Strong repair: the model sometimes emits e.g.
        #   from="c_esp32", from_interface_id="m_vehicle_battery"
        # The exact BOM id identifies the actual endpoint and must win.
        from_material_ref = (
            connection.get("from_interface_id")
            if connection.get("from_interface_id") in material_by_id
            else None
        )
        to_material_ref = (
            connection.get("to_interface_id")
            if connection.get("to_interface_id") in material_by_id
            else None
        )

        # When both fields contain the same BOM id, the id often describes an
        # inline passive placed across two pins (for example a termination
        # resistor). It does not identify both graph endpoints, so do not turn
        # that connection into a self-loop on the passive component.
        if from_material_ref and from_material_ref == to_material_ref:
            hinted_source = None
            hinted_target = None
        else:
            hinted_source = component_from_exact_material_reference(from_material_ref)
            hinted_target = component_from_exact_material_reference(to_material_ref)

        if hinted_source in component_ids:
            source = hinted_source
        elif source not in component_ids:
            source = ensure_component_for_material(source)

        if hinted_target in component_ids:
            target = hinted_target
        elif target not in component_ids:
            target = ensure_component_for_material(target)

        if source in component_ids and target in component_ids:
            repaired = {
                **connection,
                "from": source,
                "to": target,
            }
            fixed_connections.append(repaired)

            if source != original_source or target != original_target:
                architecture.setdefault("_endpoint_repairs", []).append({
                    "connection_id": connection.get("id") or connection.get("label"),
                    "from": {"before": original_source, "after": source},
                    "to": {"before": original_target, "after": target},
                    "reason": "Exact BOM material endpoint reference resolved to component.part_id.",
                })
            continue

        unresolved = [
            endpoint
            for endpoint, resolved in (
                (original_source, source),
                (original_target, target),
            )
            if endpoint and resolved not in component_ids
        ]
        unresolved_material_kinds = [
            kind_from_material(material_by_id.get(endpoint, {}))
            for endpoint in unresolved
            if endpoint in material_by_id
        ]
        support_or_material_endpoint = bool(unresolved_material_kinds) and all(
            kind in {"support", "external_tool"}
            for kind in unresolved_material_kinds
        )

        if not support_or_material_endpoint:
            architecture.setdefault("_dropped_connections", []).append(
                connection.get("id")
                or connection.get("label")
                or f"{original_source}->{original_target}"
            )

        architecture.setdefault("review_warnings", []).append({
            "code": "NON_COMPONENT_CONNECTION_ENDPOINT",
            "severity": "warning" if support_or_material_endpoint else "blocker",
            "category": "graph",
            "affected_type": "connection",
            "affected": connection.get("id") or connection.get("label") or "connection",
            "problem": (
                f"Connection {connection.get('id') or connection.get('label') or ''} referenced "
                "a support/tool/non-component endpoint and was removed from the live graph."
            ),
            "suggested_resolution": (
                "Keep support/tools in BoM/workflow, or promote the item to a real component "
                "only if it is an active or inline operating block."
            ),
            "repairability": "review" if support_or_material_endpoint else "true_blocker",
            "blocks_buildability": not support_or_material_endpoint,
        })

    architecture["components"] = components
    architecture["connections"] = fixed_connections
    return architecture


def ensure_component_mechanical_interface(component, interface_name, interface_suffix):
    """Return a concrete mechanical interface id, adding one when needed."""

    typed_interfaces = [
        item
        for item in as_list(component.get("typed_interfaces"))
        if isinstance(item, dict)
    ]

    for interface in typed_interfaces:
        if interface.get("kind") == "mechanical" and normalize_confidence(interface.get("confidence"), 0.0) >= 0.60:
            return interface.get("id")

    # Replace normalization-only placeholders on passive mechanical objects.
    if component_kind(component) in {"mechanical_load", "mechanical_structure"}:
        typed_interfaces = [
            interface
            for interface in typed_interfaces
            if not interface_is_placeholder(interface)
        ]

    interface_id = clean_id(
        f"{component.get('id')}_{interface_suffix}",
        f"{component.get('id')}_mechanical_interface",
    )
    interface = normalize_interface_entry({
        "id": interface_id,
        "name": interface_name,
        "kind": "mechanical",
        "direction": "structural",
        "confidence": 0.82,
        "source": "Deterministically inferred from component identity and mounting workflow evidence.",
    }, component, len(typed_interfaces))
    typed_interfaces.append(interface)
    component["typed_interfaces"] = typed_interfaces

    legacy_interfaces = legacy_interface_names(component.get("interfaces"))
    if interface_name not in legacy_interfaces:
        legacy_interfaces.append(interface_name)
    component["interfaces"] = legacy_interfaces

    capabilities = [
        capability
        for capability in as_list(component.get("capabilities"))
        if not (
            isinstance(capability, dict)
            and capability.get("kind") == "mechanical"
            and normalize_confidence(capability.get("confidence"), 0.0) < 0.55
        )
    ]
    mechanical_capability = next((
        capability
        for capability in capabilities
        if isinstance(capability, dict) and capability.get("kind") == "mechanical"
    ), None)
    if mechanical_capability:
        interface_ids = list(dict.fromkeys(as_list(mechanical_capability.get("interface_ids")) + [interface_id]))
        mechanical_capability["interface_ids"] = interface_ids
        mechanical_capability["confidence"] = max(
            normalize_confidence(mechanical_capability.get("confidence"), 0.0),
            0.82,
        )
    else:
        capabilities.append({
            "id": clean_id(f"{component.get('id')}_mechanical_capability"),
            "name": "Mechanical",
            "kind": "mechanical",
            "description": component.get("role") or component.get("description") or interface_name,
            "interface_ids": [interface_id],
            "confidence": 0.82,
        })
    component["capabilities"] = capabilities
    return interface_id


def infer_unambiguous_structure_mount_edges(architecture):
    """Add one conservative structure-to-mounted-component edge when clear.

    Generated architectures frequently describe mounting in the workflow but
    omit the corresponding mechanical edge. We only repair an isolated
    structure when a workflow step explicitly groups it with a mountable live
    component and uses mounting/assembly language. Mechanical loads such as
    propellers are intentionally excluded here; they belong on the actuator
    coupling path, not directly on the frame/enclosure.
    """

    architecture = architecture or {}
    components = architecture.get("components") or []
    connections = list(architecture.get("connections") or [])
    workflow_steps = architecture.get("workflow_steps") or []

    structures = [
        component
        for component in components
        if component_kind(component) == "mechanical_structure"
    ]

    mountable_kinds = {
        "actuator",
        "driver",
        "controller",
        "computer",
        "sensor",
        "communication",
        "display",
        "power_distribution",
        "regulator",
        "connector",
    }

    mount_terms = [
        "mount", "mounted", "mounting", "attach", "attached", "secure",
        "secured", "install", "installed", "assemble", "assembled",
        "bolt", "bolted", "screw", "screws", "standoff", "bracket",
        "frame", "chassis", "enclosure", "housing",
    ]

    workflow_records = []
    for step in workflow_steps:
        if not isinstance(step, dict):
            continue
        ids = {
            str(component_id)
            for component_id in as_list(step.get("component_ids"))
            if str(component_id or "").strip()
        }
        if not ids:
            continue
        workflow_records.append((
            ids,
            text_blob(
                step.get("title"),
                step.get("goal"),
                step.get("description"),
                step.get("test"),
                " ".join(str(item) for item in as_list(step.get("connections_to_make"))),
            ),
        ))

    def has_mechanical_edge(component_id):
        return any(
            component_id in {edge.get("from"), edge.get("to")}
            and connection_wire_kind_token(edge) == "mechanical"
            for edge in connections
        )

    for structure in structures:
        structure_id = structure.get("id")
        if not structure_id or has_mechanical_edge(structure_id):
            continue

        structure_text = component_text(structure)
        ranked = []

        for target in components:
            target_id = target.get("id")
            target_kind = component_kind(target)
            if (
                not target_id
                or target_id == structure_id
                or target_kind not in mountable_kinds
            ):
                continue

            score = 0
            reasons = []
            for ids, step_text in workflow_records:
                if structure_id not in ids or target_id not in ids:
                    continue
                if not has_any(step_text, mount_terms):
                    continue

                score += 6
                reasons.append("structure and mounted component share a mounting workflow step")

                if target_kind == "actuator" and has_any(
                    structure_text,
                    ["frame", "chassis", "mount", "structure"],
                ):
                    score += 3
                    reasons.append("actuator is normally mounted to the frame/chassis")

                target_words = [
                    token
                    for token in re.findall(r"[a-z0-9]+", component_text(target).lower())
                    if len(token) >= 4 and token not in STOPWORD_TERMS
                ]
                if any(word in step_text.lower() for word in target_words[:8]):
                    score += 2
                    reasons.append("workflow text names the mounted component")

            if score:
                ranked.append((score, str(target_id), target, reasons))

        ranked.sort(key=lambda item: (-item[0], item[1]))
        if not ranked or ranked[0][0] < 8:
            continue
        if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 2:
            continue

        _, _, target, reasons = ranked[0]
        target_id = target.get("id")
        structure_interface_id = ensure_component_mechanical_interface(
            structure,
            "Structure mounting point",
            "mechanical_mount",
        )
        target_interface_id = ensure_component_mechanical_interface(
            target,
            "Component mounting point",
            "mechanical_mount",
        )
        connections.append({
            "id": clean_id(f"inferred_mount_{structure_id}_to_{target_id}"),
            "from": structure_id,
            "to": target_id,
            "from_component_id": structure_id,
            "to_component_id": target_id,
            "label": "MECHANICAL_MOUNT",
            "interface": "Mechanical mounting/attachment",
            "wire_kind": "mechanical",
            "kind": "mechanical",
            "primary_kind": "mechanical",
            "direction": "structural",
            "from_pin": "STRUCTURE_MOUNT",
            "to_pin": "COMPONENT_MOUNT",
            "from_interface_id": structure_interface_id,
            "to_interface_id": target_interface_id,
            "wire": "mounting hardware",
            "description": "Deterministically inferred mounting relationship from the build workflow.",
            "compatibility_status": "unverified",
            "reason": "; ".join(dict.fromkeys(reasons)),
            "assumptions": [],
            "confidence": 0.84,
            "inferred": True,
            "show_inline_label": False,
        })

    architecture["connections"] = connections
    return architecture


def infer_unambiguous_mechanical_load_edges(architecture):
    """Add a mechanical coupling only when actuator/load evidence is unambiguous.

    Examples:
    - motor -> propeller
    - motor -> wheel
    - motor -> pulley
    - servo -> linkage

    This does not connect arbitrary mechanical parts merely to remove warnings.
    """

    architecture = architecture or {}
    components = architecture.get("components") or []
    connections = list(architecture.get("connections") or [])
    workflow_steps = architecture.get("workflow_steps") or []

    by_id = {
        component.get("id"): component
        for component in components
        if component.get("id")
    }

    actuators = [
        component
        for component in components
        if component_is_mechanical_actuator_candidate(component)
    ]

    mechanical_loads = [
        component
        for component in components
        if component_kind(component) == "mechanical_load"
    ]

    workflow_groups = []

    for step in workflow_steps:
        if not isinstance(step, dict):
            continue

        ids = {
            str(component_id)
            for component_id in as_list(step.get("component_ids"))
            if str(component_id or "").strip()
        }

        if ids:
            workflow_groups.append(ids)

    def appear_together(first_id, second_id):
        return any(
            first_id in group and second_id in group
            for group in workflow_groups
        )

    def already_has_mechanical_connection(load_id):
        return any(
            load_id in {
                connection.get("from"),
                connection.get("to"),
            }
            and connection_wire_kind_token(connection) == "mechanical"
            for connection in connections
        )

    for load in mechanical_loads:
        load_id = load.get("id")

        if not load_id or already_has_mechanical_connection(load_id):
            continue

        load_text = component_text(load)
        ranked_candidates = []

        for actuator in actuators:
            actuator_id = actuator.get("id")

            if not actuator_id or actuator_id == load_id:
                continue

            actuator_text = component_text(actuator)
            score = 0
            reasons = []

            if appear_together(actuator_id, load_id):
                score += 6
                reasons.append(
                    "actuator and mechanical load appear together in a workflow step"
                )

            if (
                has_any(load_text, [
                    "propeller",
                    "prop ",
                    "props",
                    "rotor",
                    "blade",
                ])
                and has_any(actuator_text, [
                    "motor",
                    "brushless",
                    "bldc",
                    "shaft output",
                    "rotary drive",
                ])
            ):
                score += 8
                reasons.append(
                    "propeller/rotor load matches a motor actuator"
                )

            if (
                has_any(load_text, ["wheel", "tire"])
                and has_any(actuator_text, ["motor", "servo", "drive"])
            ):
                score += 7
                reasons.append(
                    "wheel load matches a drive actuator"
                )

            if (
                has_any(load_text, [
                    "gear",
                    "pulley",
                    "belt",
                    "linkage",
                    "shaft",
                ])
                and has_any(actuator_text, [
                    "motor",
                    "servo",
                    "actuator",
                ])
            ):
                score += 6
                reasons.append(
                    "mechanical transmission load matches an actuator"
                )

            if score > 0:
                ranked_candidates.append({
                    "score": score,
                    "component": actuator,
                    "reasons": reasons,
                })

        ranked_candidates.sort(
            key=lambda item: (
                -item["score"],
                str(item["component"].get("id") or ""),
            )
        )

        if not ranked_candidates:
            continue

        best = ranked_candidates[0]

        selected_candidates = [best]
        tied = [item for item in ranked_candidates if item["score"] == best["score"]]
        if len(tied) > 1:
            # Repeated identical actuators feeding one aggregate mechanical-load
            # set are not an architecture ambiguity.  A quadcopter commonly has
            # four separately represented motors and one propeller-set node with
            # quantity four.  Connect every symmetric motor to that set while
            # retaining aggregate-member provenance.  Different actuator types
            # or mismatched quantities remain unresolved rather than guessed.
            load_quantity = component_quantity(load)
            identities = []
            for item in tied:
                candidate = item["component"]
                identity = normalize_short_text(first_nonempty(
                    candidate.get("part_id"),
                    candidate.get("exact_part"),
                    candidate.get("label"),
                    candidate.get("name"),
                ))
                identity = re.sub(r"\b(?:motor|actuator)[ _-]*[1-9]\d*\b", "motor", identity)
                identities.append(identity)
            symmetric_aggregate = bool(
                load_quantity == len(tied)
                and len(set(identities)) == 1
                and all(item["score"] >= 6 for item in tied)
            )
            if symmetric_aggregate:
                selected_candidates = tied
            elif best["score"] - ranked_candidates[1]["score"] < 2:
                continue

        if best["score"] < 6:
            continue

        load_interface_id = ensure_component_mechanical_interface(
            load,
            "Mechanical load coupling",
            "mechanical_coupling",
        )

        for member_index, selected in enumerate(selected_candidates, start=1):
            actuator = selected["component"]
            actuator_id = actuator.get("id")
            actuator_interface_id = ensure_component_mechanical_interface(
                actuator,
                "Mechanical output/shaft",
                "mechanical_output",
            )
            edge = {
                "id": clean_id(
                    f"inferred_mechanical_{actuator_id}_to_{load_id}"
                ),
                "from": actuator_id,
                "to": load_id,
                "from_component_id": actuator_id,
                "to_component_id": load_id,
                "label": "MECHANICAL_COUPLING",
                "interface": "Mechanical attachment/coupling",
                "wire_kind": "mechanical",
                "kind": "mechanical",
                "primary_kind": "mechanical",
                "direction": "output",
                "from_pin": "MECHANICAL_OUTPUT",
                "to_pin": "LOAD_COUPLING",
                "from_interface_id": actuator_interface_id,
                "to_interface_id": load_interface_id,
                "wire": "",
                "description": (
                    "Deterministically inferred mechanical coupling between "
                    "the actuator and its mechanical load."
                ),
                "compatibility_status": "unverified",
                "reason": "; ".join(selected["reasons"]),
                "assumptions": [],
                "confidence": 0.82,
                "inferred": True,
                "show_inline_label": False,
            }
            if len(selected_candidates) > 1:
                edge["aggregate_member_index"] = member_index
                edge["aggregate_member_count"] = len(selected_candidates)
                edge["aggregate_load_quantity"] = component_quantity(load, len(selected_candidates))
                edge["reason"] += "; symmetric repeated actuator set matches aggregate load quantity"
            elif component_quantity(actuator) > 1 or component_quantity(load) > 1:
                actuator_quantity = component_quantity(actuator)
                load_quantity = component_quantity(load)
                if actuator_quantity == load_quantity:
                    edge["aggregate_member_count"] = actuator_quantity
                    edge["aggregate_load_quantity"] = load_quantity
                    edge["reason"] += "; aggregate actuator quantity matches aggregate mechanical-load quantity"
            connections.append(edge)

    architecture["connections"] = connections
    return architecture

def apply_authoritative_deterministic_architecture_repairs(architecture):
    """Apply the single deterministic preprocessing contract used by every validator.

    Production generation, automatic recovery, manual recovery, and the Auditor
    must never see different graphs solely because they run different first-pass
    helpers.  For model-authored graphs this routine only performs operations
    whose endpoints/ownership are already selected or whose presence is already
    required by the architecture/BOM.  It does not choose a branded part, invent
    a regulator/rail/protocol, or add an optional subsystem.
    """
    architecture = deepcopy(dict(architecture or {}))
    model_authored = str(
        architecture.get("synthesis_mode")
        or ("model_authored" if architecture.get("topology_author") == "maverick_generation_model" else "")
    ).strip().lower() == "model_authored"

    architecture = backfill_specific_component_labels(architecture)
    architecture = normalize_material_display_categories(architecture)
    architecture = normalize_component_display_types(architecture)
    architecture["connections"] = normalize_connections_wire_fields(
        architecture.get("connections", [])
    )
    architecture = normalize_connection_component_endpoints(architecture)
    architecture = collapse_non_graph_live_nodes(architecture)

    if not model_authored:
        # Compatibility path for historical/compiler-owned graphs.
        architecture = ensure_external_power_source_node(architecture)
        architecture = normalize_material_display_categories(architecture)
        architecture = normalize_component_display_types(architecture)
        architecture = expand_multichannel_driver_outputs(architecture)
        architecture = apply_first_pass_engineering_defaults(architecture)
        architecture = infer_unambiguous_structure_mount_edges(architecture)
        architecture = infer_unambiguous_mechanical_load_edges(architecture)
        architecture["normalization_authority"] = "legacy_topology_completion"
    else:
        # Safe model-authored completion.  These operations are deliberately a
        # strict subset of the legacy first-pass compiler: no provisional BOM
        # choice or power-budget sizing is allowed here.
        before_connection_ids = {
            str(item.get("id") or "")
            for item in as_list(architecture.get("connections"))
            if isinstance(item, dict)
        }
        before_component_ids = {
            str(item.get("id") or "")
            for item in as_list(architecture.get("components"))
            if isinstance(item, dict)
        }

        # Normalize an already-selected physical power-switch role before
        # completing its unambiguous coil/main-contact conductors.
        architecture = normalize_series_power_switches(architecture)
        architecture = repair_unambiguous_peripheral_harnesses(architecture)

        # A required passive already present in the BOM/workflow is not a new
        # architecture choice. Materialize it into the live graph so the
        # authoritative validator and the Auditor cannot disagree about whether
        # that required protection/support exists. Unknown values remain
        # verification obligations.
        architecture = materialize_required_passives(architecture)
        architecture = repair_unambiguous_peripheral_harnesses(architecture)

        # Structural/mechanical relations are added only when the existing
        # component identities and quantities make the pairing unambiguous.
        architecture = infer_unambiguous_structure_mount_edges(architecture)
        architecture = infer_unambiguous_mechanical_load_edges(architecture)

        after_connection_ids = {
            str(item.get("id") or "")
            for item in as_list(architecture.get("connections"))
            if isinstance(item, dict)
        }
        after_component_ids = {
            str(item.get("id") or "")
            for item in as_list(architecture.get("components"))
            if isinstance(item, dict)
        }
        added_relation_ids = sorted(after_connection_ids - before_connection_ids)
        added_component_ids = sorted(after_component_ids - before_component_ids)
        changed = bool(added_relation_ids or added_component_ids)
        architecture["normalization_authority"] = (
            "authoritative_safe_deterministic_completion"
            if changed
            else "representation_only"
        )
        history = architecture.setdefault("generation_repair_history", [])
        entry = {
            "tier": "authoritative_deterministic_preprocess",
            "status": architecture["normalization_authority"],
            "reason": (
                "Generation, recovery, and the Auditor share this deterministic preprocessing contract. "
                "Only unambiguous mandatory harness/structural relations, already-required live passives, "
                "and safe power-switch normalization are applied; no branded part, optional subsystem, "
                "new protocol, regulator, or rail voltage is selected."
            ),
            "added_connection_ids": added_relation_ids,
            "added_component_ids": added_component_ids,
        }
        # Idempotent validation must not grow the repair history forever.
        if not history or history[-1] != entry:
            history.append(entry)

    if isinstance(architecture.get("system_model"), dict):
        commit_system_model(
            architecture,
            revision=int(architecture["system_model"].get("revision") or architecture.get("architecture_revision") or 1),
        )

    architecture["connections"] = normalize_connections_wire_fields(
        architecture.get("connections", [])
    )
    architecture = backfill_specific_component_labels(architecture)
    architecture = normalize_material_display_categories(architecture)
    architecture = normalize_component_display_types(architecture)
    return architecture


def preprocess_architecture_for_validation(architecture):
    """Compatibility name for the authoritative deterministic preprocessing pass."""
    return apply_authoritative_deterministic_architecture_repairs(architecture)


def issue_text_lower(issue):
    return normalize_short_text(issue)


def is_soft_endpoint_uncertainty(issue):
    text = issue_text_lower(issue)
    return (
        "endpoint interface was inferred by normalization" in text
        and not has_any(text, [
            "incompatible",
            "voltage mismatch",
            "current mismatch",
            "polarity mismatch",
            "mechanical mismatch",
            "wrong interface",
            "cannot connect",
        ])
    )


def issue_is_verification_only(issue):
    text = issue_text_lower(issue)

    if is_soft_endpoint_uncertainty(text):
        return True

    if is_review_only_issue(text):
        return True

    verification_terms = [
        "needs_datasheet",
        "needs datasheet",
        "datasheet",
        "check datasheet",
        "verify product page",
        "may need verification",
        "must be verified",
        "verify",
        "verification",
        "unverified",
        "not verified",
        "verification_status unverified",
        "verification_status uncertain",
        "generated text contains unresolved uncertainty",
        "exact current draw unknown",
        "exact pin name inferred",
        "interface mode uncertainty",
        "sbus inversion",
        "unknown rating",
        "current capability",
        "supply 12v",
        "rds(on)",
        "vgs=3.3v",
        "rated continuous current",
        "external usb-c pd charger",
        "confirm external",
        "confirm your external",
        "actual current",
        "fan current",
        "inrush current",
        "exact pad name",
        "exact pad names",
        "pad name inferred",
        "pad names inferred",
        "bec current",
        "bec current rating",
        "bec output current",
        "vtx voltage range",
        "vtx input voltage",
        "vtx supply voltage",
    ]

    hard_failure_terms = [
        "schema invalid",
        "truncated",
        "incomplete generation",
        "incompatible",
        "unsafe",
        "contradictory",
        "not allowed",
        "voltage mismatch",
        "current mismatch",
        "polarity mismatch",
        "power source missing",
        "missing source path after cleanup",
        "architecture must include",
        "connection references missing component",
        "component/bom link missing",
        "functional input/source missing",
        "connector/adapter/interface missing",
        "conversion/driver/processing stage missing",
        "requested output/load missing",
        "control path missing",
        "driver power missing",
        "driver input/control missing",
        "driver output missing",
        "missing driver/load path after cleanup",
        "load driver path missing",
        "sensor processing missing",
        "external interface connector path missing",
        "functional input path incomplete",
        "output/load path incomplete",
        "visible important live node isolated after cleanup",
        "missing edge endpoint after cleanup",
        "mechanical structure connection error",
        "support part used as active path",
        "external tool placement error",
        "missing power path",
        "missing endpoint",
        "missing edge endpoint",
        "missing driver path",
        "isolated important node",
    ]

    return has_any(text, verification_terms) and not has_any(text, hard_failure_terms)


def issue_is_nonblocking_bom_review(issue):
    text = issue_text_lower(issue)

    # These are real review items, but they should not force "Blocked until questions answered"
    # when the graph is structurally valid and the user can still inspect/use the draft.
    if has_any(text, [
        "unresolved bom choice",
        "unresolved bom uncertainty",
        "selected architecture depends on unresolved bom item",
        "validation requirement not satisfied",
    ]):
        return not has_any(text, [
            "missing required",
            "component/bom link missing",
            "no exact material",
            "fake part",
            "wrong part",
            "unsafe",
            "incompatible",
        ])

    return False

STRUCTURAL_ISSUE_PATTERNS = {
    "schema_invalid": (
        "schema invalid",
        "incomplete generation",
        "truncated",
    ),
    "missing_connection_endpoint": (
        "connection references missing component",
        "missing edge endpoint",
    ),
    "power_source_missing": (
        "power source missing",
        "missing power source",
    ),
    "power_path_missing": (
        "power path missing",
        "missing power path",
        "missing source path after cleanup",
    ),
    "required_component_isolated": (
        "important component is isolated",
        "requested output/load is isolated",
        "isolated important node",
    ),
    "driver_output_missing": (
        "driver output missing",
        "load driver path missing",
        "missing driver/load path",
    ),
    "control_path_missing": (
        "control path missing",
        "driver input/control missing",
    ),
    "mechanical_path_missing": (
        "mechanical path missing",
        "mechanical structure connection error",
    ),
    "hardware_incompatible": (
        "voltage mismatch",
        "current mismatch",
        "polarity mismatch",
        "incompatible",
        "unsafe",
    ),
}

STRUCTURAL_ISSUE_IDS = set(STRUCTURAL_ISSUE_PATTERNS)

def normalized_issue_id(issue):
    if isinstance(issue, dict):
        explicit_id = (
            issue.get("id")
            or issue.get("issue_id")
            or issue.get("code")
        )

        if explicit_id:
            return clean_id(explicit_id)

    text = issue_text_lower(issue)

    for issue_id, patterns in STRUCTURAL_ISSUE_PATTERNS.items():
        if has_any(text, patterns):
            return issue_id

    return clean_id(
        re.sub(r":.*$", "", text),
        "architecture_issue",
    )

def issue_blocks_buildability(issue):
    if isinstance(issue, dict) and issue.get("blocking") is not None:
        return bool(issue.get("blocking"))

    issue_id = normalized_issue_id(issue)

    # Structural identity must be checked before generic verification wording.
    if issue_id in STRUCTURAL_ISSUE_IDS:
        return True

    text = issue_text_lower(issue)

    if not text:
        return False

    if is_soft_endpoint_uncertainty(text):
        return False

    if issue_is_verification_only(text):
        return False

    if issue_is_nonblocking_bom_review(text):
        return False

    if is_review_only_issue(text):
        return False

    return False

    # Only block on structural graph failures, unsafe/incompatible hardware, invalid schema,
    # or genuinely missing required roles.
    blocking_terms = [
        "schema invalid",
        "truncated",
        "incomplete generation",
        "architecture must include",
        "connection references missing component",
        "component/bom link missing",
        "power source missing",
        "missing source path after cleanup",
        "functional input/source missing",
        "connector/adapter/interface missing",
        "conversion/driver/processing stage missing",
        "requested output/load missing",
        "requested output/load is isolated",
        "important component is isolated",
        "control path missing",
        "driver power missing",
        "driver input/control missing",
        "driver output missing",
        "missing driver/load path after cleanup",
        "load driver path missing",
        "sensor processing missing",
        "external interface connector path missing",
        "functional input path incomplete",
        "output/load path incomplete",
        "mechanical path missing",
        "visible important live node isolated after cleanup",
        "missing edge endpoint after cleanup",
        "mechanical structure connection error",
        "support part used as active path",
        "support-only part is wired as live electrical graph node",
        "external tool placement error",
        "incompatible",
        "unsafe",
        "contradictory",
        "not allowed",
        "voltage mismatch",
        "current mismatch",
        "polarity mismatch",
        "fake part",
        "wrong part",
        "missing endpoint",
        "missing edge endpoint",
        "missing power path",
        "missing driver path",
        "isolated important node",
    ]

    if has_any(text, ["open design question unanswered"]):
        # Only true architecture-choice questions should block.
        return has_any(text, [
            "must choose",
            "which exact architecture",
            "ac or dc",
            "battery or wall",
            "12v or 24v",
            "mutually exclusive",
            "cannot proceed",
            "unsafe without",
        ])

    return has_any(text, blocking_terms)


def blocking_issues_from(issues):
    output = []
    for issue in unique_issue_values(issues):
        explicit_structural = (
            isinstance(issue, dict)
            and classify_issue_severity(issue) == "structural_blocker"
        )
        if explicit_structural or (not isinstance(issue, dict) and issue_blocks_buildability(issue)):
            output.append(issue)
    return output


def review_issues_from(issues):
    return unique_issue_values(issues)

def structured_review_warning(issue):
    text = str(issue or "").strip()
    lowered = text.lower()
    blocks = issue_blocks_buildability(text)
    needs_verification = any(term in lowered for term in ["unverified", "uncertain", "needs_datasheet", "datasheet", "unknown rating", "verify"])
    if "interface" in lowered:
        affected = "interface"
        category = "compatibility"
    elif "bom" in lowered or "material" in lowered or "part" in lowered:
        affected = "material"
        category = "bom"
    elif "workflow" in lowered:
        affected = "workflow"
        category = "workflow"
    elif "component" in lowered or "graph" in lowered:
        affected = "component"
        category = "functional_chain"
    elif any(term in lowered for term in ["voltage", "current", "power", "regulated", "source"]):
        affected = "architecture"
        category = "electrical"
    elif any(term in lowered for term in ["mechanical", "mount", "structure", "clearance"]):
        affected = "architecture"
        category = "mechanical"
    elif "schema" in lowered:
        affected = "architecture"
        category = "schema"
    else:
        affected = "architecture"
        category = "uncertainty" if needs_verification else "model_quality"
    code = clean_id(re.sub(r":.*$", "", lowered), "architecture_issue").upper()
    repairability = "true_blocker" if blocks else "needs_lookup" if needs_verification else "review"
    return {
        "code": code,
        "severity": "blocker" if blocks else "warning",
        "category": category,
        "affected_type": affected,
        "affected": affected,
        "affected_ids": [],
        "problem": text,
        "why_it_matters": "The architecture should not be treated as build-ready until this item is resolved or explicitly verified.",
        "suggested_resolution": "Check the referenced component, interface, BoM item, or requirement and update the architecture with exact verified data.",
        "repairability": repairability,
        "blocks_buildability": blocks,
    }

def strip_unsupported_schema_keys(parsed):
    """Preserve forward-compatible engineering metadata.

    The old boundary silently deleted evidence, traceability, package, channel,
    internal-subcomponent, and decision fields merely because the local allow
    list lagged the model contract.  Downstream canonical normalizers already
    ignore fields they do not understand, so destructive stripping reduced
    accuracy without improving safety. Required shape/type validation remains
    authoritative; unknown metadata is retained for later projections.
    """
    return parsed

def lookup_fields_for_issue(issue):
    text = str(issue or "").lower()
    fields = []
    if any(term in text for term in ["voltage", "source", "regulated"]):
        fields.append("input_voltage")
    if any(term in text for term in ["current", "rating", "load", "driver"]):
        fields.append("max_current")
    if "connector" in text:
        fields.append("connector_type")
    if any(term in text for term in ["protocol", "data", "signal", "control", "interface"]):
        fields.extend(["protocol", "logic_level"])
    if any(term in text for term in ["mechanical", "mount", "structure", "clearance"]):
        fields.append("mount_pattern")
    return list(dict.fromkeys(fields)) or ["compatibility_evidence"]


def build_lookup_requests(architecture, issues, max_items=8):
    requests = []
    for index, issue in enumerate(as_list(issues), start=1):
        text = str(issue or "")
        lowered = text.lower()
        if not any(term in lowered for term in ["unverified", "uncertain", "datasheet", "unknown", "verify", "rating", "endpoint"]):
            continue
        requests.append({
            "id": clean_id(f"lookup_{index}_{text[:32]}", f"lookup_{index}"),
            "target": "architecture",
            "needed_fields": lookup_fields_for_issue(text),
            "reason": text,
            "blocks_buildability": issue_blocks_buildability(text),
        })
        if len(requests) >= max_items:
            break
    return requests


def layout_role_for_component(component):
    kind = component_kind(component)
    return {
        "power_source": "source",
        "external_power_source": "source",
        "power_distribution": "protection",
        "regulator": "regulator",
        "charger": "regulator",
        "battery charger": "regulator",
        "charging module": "regulator",
        "charge controller": "regulator",
        "controller": "controller",
        "computer": "processor",
        "driver": "driver",
        "sensor": "input",
        "connector": "external",
        "external_interface": "external",
        "communication": "communication",
        "display": "output",
        "actuator": "output",
        "mechanical_load": "output",
        "mechanical_structure": "mechanical_anchor",
        "support": "support",
        "passive": "support",
        "external_tool": "support",
    }.get(kind, "support")


def anchor_priority_for_layout_role(role):
    return {
        "controller": 100,
        "processor": 95,
        "driver": 80,
        "source": 70,
        "protection": 65,
        "regulator": 60,
        "input": 55,
        "output": 50,
        "communication": 45,
        "external": 40,
        "mechanical_anchor": 35,
        "support": 10,
    }.get(role, 10)


def bucket_nonblocking_issues(issues):
    """Split legacy review strings into the three public non-blocking buckets.

    The validators still emit a mixture of legacy strings and structured issue
    objects.  Keep the public arrays stable while using the shared deterministic
    classifier so bring-up notes do not inflate the verification count.
    """
    buckets = {
        "verification_items": [],
        "build_time_tests": [],
        "advisories": [],
        "informational": [],
    }
    seen = set()
    for issue in as_list(issues):
        if isinstance(issue, dict):
            message = str(
                issue.get("message")
                or issue.get("problem")
                or issue.get("issue")
                or issue.get("reason")
                or ""
            ).strip()
        else:
            message = str(issue or "").strip()
        if not message or message in seen:
            continue
        seen.add(message)
        severity = classify_issue_severity(issue)
        bucket = {
            "verification": "verification_items",
            "build_time_test": "build_time_tests",
            "advisory": "advisories",
            "informational": "informational",
        }.get(severity)
        if bucket:
            buckets[bucket].append(message)
    return buckets


def finalize_architecture_display_contract(architecture, issues=None, messages=None):
    architecture = architecture or {}
    issues = unique_issue_values(issues)
    existing_review_issues = []

    for warning in as_list(architecture.get("review_warnings")):
        if isinstance(warning, dict):
            warning_text = (
                warning.get("problem")
                or warning.get("issue")
                or warning.get("message")
                or ""
            )
        else:
            warning_text = str(warning or "")

        warning_text = str(warning_text).strip()

        if warning_text and warning_text not in existing_review_issues:
            existing_review_issues.append(warning_text)

    architecture["edge_visual_legend"] = {
        "resource": "resource, supply, power, material, or consumable flow",
        "signal": "analog or discrete signal relationship",
        "control": "command, control, enable, or actuation relationship",
        "data": "data, communication, bus, protocol, or software exchange",
        "mechanical": "mechanical mounting, coupling, movement, structure, or physical attachment",
        "dependency": "dependency, lifecycle, safety, human interaction, or verification relationship",
    }
    architecture["graph_instances_are_final"] = True
    architecture["do_not_auto_render_materials"] = True

    for material in architecture.get("materials", []):
        material["render_in_graph"] = bool(material.get("render_in_graph", material_should_render_in_graph(material)))

    architecture = normalize_material_display_categories(architecture)
    architecture = normalize_component_display_types(architecture)
    architecture["connections"] = normalize_connections_wire_fields(
        architecture.get("connections", [])
    )
    # Apply the same deterministic display-graph recovery before the final
    # engine pass.  build_display_graph() is then a pure projection and cannot
    # invent edge IDs absent from the returned architecture graph.
    architecture = repair_obvious_self_loops(
        promote_required_mechanical_load_materials(architecture)
    )
    architecture = prune_non_graph_components(architecture)
    # Service-level deterministic projection edits (for example replacing a
    # temporary bench fixture with its live bypass) must be committed before
    # the electrical engine reprojects from the canonical system model.
    if isinstance(architecture.get("system_model"), dict):
        commit_system_model(
            architecture,
            revision=int(architecture["system_model"].get("revision") or architecture.get("architecture_revision") or 1),
        )
    # This is the sole authoritative normalize/repair/validate/design-gate
    # pass. Any earlier screening pass operated on an isolated copy.
    architecture = run_production_electronic_engine(architecture)

    # The multidisciplinary map is a parallel display/traceability contract.
    # Re-normalize it after electrical-projection repair so proxy references stay
    # aligned, but never feed map diagnostics into electronic buildability.
    system_map, system_map_diagnostics = normalize_or_derive_system_map(
        architecture,
        raw_map=architecture.get("system_map"),
        planning_contract=architecture.get("planning_contract"),
    )
    architecture["system_map"] = system_map
    architecture["system_map_diagnostics"] = system_map_diagnostics
    architecture["system_map_validation"] = validate_system_map(
        system_map,
        architecture=architecture,
        planning_contract=architecture.get("planning_contract"),
    )
    # Commit all normalized domain data into the canonical system model, then
    # regenerate the legacy electrical architecture and system-map projections.
    commit_system_model(architecture, revision=int(architecture.get("architecture_revision") or 1))

    # Virtual Prototype is a separate, explicitly generated artifact.
    # Normal architecture generation must not create or persist one implicitly.
    architecture.pop("virtual_prototype", None)
    architecture.pop("virtual_prototype_diagnostics", None)
    architecture.pop("virtual_prototype_validation", None)

    power_order = {"source": 1, "protection": 2, "regulator": 3, "controller": 4, "processor": 4, "driver": 5, "output": 6}
    for component in architecture.get("components", []):
        role = component.get("layout_role") or layout_role_for_component(component)
        component["layout_role"] = role
        component["anchor_priority"] = int(component.get("anchor_priority") or anchor_priority_for_layout_role(role))
        if role in power_order:
            component["power_stage_order"] = int(component.get("power_stage_order") or power_order[role])

    architecture["connections"] = add_parallel_lane_metadata(architecture["connections"])

    render_source_connections = normalize_connections_wire_fields(
        deepcopy(architecture["connections"])
    )
    architecture["render_connections"] = build_render_connections(render_source_connections)
    architecture["render_connections"] = add_parallel_lane_metadata(architecture["render_connections"])

    architecture["connection_review"] = build_connection_review(architecture["connections"])
    architecture["render_connection_review"] = build_connection_review(architecture["render_connections"])

    for connection in architecture.get("connections", []) + architecture.get("render_connections", []):
        style = edge_visual_contract(connection)
        connection["visual_role"] = style["visual_role"]
        connection["edge_color_token"] = style["edge_color_token"]
        connection["edge_style"] = style["edge_style"]
        connection["show_inline_label"] = True

        connection["short_label"] = (
            connection.get("wire_label")
            or connection.get("net_name")
            or short_edge_display_label(connection)
        )

        connection["detailed_label"] = str(
            connection.get("detailed_label")
            or connection.get("net_name")
            or connection.get("wire_label")
            or connection.get("label")
            or connection.get("interface")
            or connection.get("description")
            or ""
        )

    architecture["display_graph"] = build_display_graph(architecture)
    display_graph = architecture.get("display_graph") or {}
    display_diagnostics = display_graph.get("diagnostics") or {}
    live_connection_ids = {
        str(connection.get("id"))
        for connection in architecture.get("connections") or []
        if connection.get("id")
    }
    display_only_edges = [
        edge for edge in display_graph.get("edges") or []
        if str(edge.get("id") or "") not in live_connection_ids
    ]
    if display_only_edges:
        display_graph["edges"] = [
            edge for edge in display_graph.get("edges") or []
            if str(edge.get("id") or "") in live_connection_ids
        ]
        display_graph.setdefault("skipped_edges", []).extend({
            "id": edge.get("id"),
            "from": edge.get("from"),
            "to": edge.get("to"),
            "reason": "Display-only inferred edge omitted because it is not in the authoritative live graph.",
        } for edge in display_only_edges)

    typed_report = architecture.get("validation_report") or {}
    # Pre-gate role/topology findings are part of the authoritative report.
    # Always carry them forward; the report builder deduplicates them against
    # typed-engine findings. Dropping them when messages were present forced a
    # separate full validation preview and made generation perform the same
    # expensive normalize/repair/validate pipeline several times.
    supplemental_issues = as_list(issues)
    # Re-evaluate all role/path invariants on the final engine-normalized graph.
    # This replaces stale raw-graph missing-path diagnostics while retaining
    # true unresolved mechanical, control, sensor, source, and driver defects.
    supplemental_issues.extend(validate_role_paths(architecture))

    # Electrical validation alone cannot prove that a compiler-owned graph
    # represents the requested product. Re-run semantic acceptance against the
    # final, engine-normalized graph and include its blockers in the one
    # authoritative report. Previously these blockers were present during the
    # repair loop but were dropped whenever ``messages`` was supplied, allowing
    # a graph with duplicate/missing functional blocks to be labeled buildable.
    if architecture.get("compiler_owned_topology"):
        semantic_prompt = (
            prompt_latest_user_message(messages or [])
            or str(architecture.get("compiler_source_prompt") or "")
        )
        semantic_audit = _pattern_compiler_api().audit_compiler_semantics(
            semantic_prompt,
            architecture,
            architecture.get("compiler_contract")
            if isinstance(architecture.get("compiler_contract"), dict)
            else None,
        )
        architecture["compiler_semantic_audit"] = semantic_audit
        architecture["compiler_acceptance_passed"] = bool(semantic_audit.get("passed"))
        supplemental_issues.extend(as_list(semantic_audit.get("blockers")))

    validation_result = {"mode": "architecture", "architecture": architecture}
    supplemental_issues.extend(validate_generic_build_readiness(validation_result))
    supplemental_issues.extend(validate_graph_cardinality_generic(architecture))
    supplemental_issues.extend(validate_model_quality_guard(validation_result, messages))

    supplemental_issues.extend(as_list(architecture.get("review_warnings")))
    supplemental_issues.extend(as_list(architecture.get("support_tool_warnings")))
    supplemental_issues.extend(
        structured_service_issue(
            issue,
            severity="structural_blocker",
            category="display_graph",
            index=index,
        )
        for index, issue in enumerate(as_list(display_diagnostics.get("structural_blockers")))
        if issue_message_text(issue)
    )
    supplemental_issues.extend(
        structured_service_issue(
            issue,
            category="display_graph",
            index=index,
        )
        for index, issue in enumerate(as_list(display_diagnostics.get("review_only_warnings")))
        if issue_message_text(issue)
    )
    structured_supplemental = [
        structured_service_issue(issue, index=index)
        for index, issue in enumerate(supplemental_issues)
        if issue_message_text(issue)
    ]
    report = build_electronic_validation_report(
        deduplicate_public_issues(
            as_list(typed_report.get("issues")) + structured_supplemental
        )
    )
    architecture["graph_fingerprint"] = graph_fingerprint(architecture)
    architecture = apply_authoritative_validation_report(architecture, report)

    blocking_issues = architecture["structural_blockers"]
    verification_items = architecture["verification_items"]
    build_time_tests = architecture["build_time_tests"]
    advisories = architecture["advisories"]
    informational = architecture["informational"]
    all_nonblocking = verification_items + build_time_tests + advisories + informational

    architecture["status_label"] = (
        "Needs structural fix"
        if blocking_issues
        else "Needs verification"
        if verification_items
        else "Ready for build checks"
        if build_time_tests
        else "Buildable draft"
    )
    architecture["readiness_level"] = architecture["status_label"]
    architecture["render_mode"] = "blocked" if blocking_issues else "normal"

    architecture["blocked"] = bool(blocking_issues)
    architecture["blocked_title"] = architecture["status_label"] if blocking_issues else ""
    architecture["blockers"] = (
        build_blockers([issue_message_text(issue) for issue in blocking_issues])
        if blocking_issues and debug_validation_enabled()
        else []
    )

    architecture["can_autofix"] = bool(blocking_issues)
    architecture["display_graph"]["diagnostics"]["structural_blockers"] = blocking_issues
    architecture["display_graph"]["diagnostics"]["review_only_warnings"] = all_nonblocking
    architecture["validation_warnings"] = [issue_message_text(issue) for issue in verification_items[:12]] if debug_validation_enabled() else []
    architecture["compatibility_warnings"] = [issue_message_text(issue) for issue in verification_items[:12]] if debug_validation_enabled() else []
    architecture["review_warnings"] = [
        structured_review_warning(issue_message_text(issue))
        for issue in all_nonblocking[:12]
    ]
    architecture["internally_repairable_issues"] = [
        issue
        for issue in blocking_issues
        if isinstance(issue, dict)
        and str(issue.get("repairability") or "") in {"deterministic", "constrained_llm"}
    ]
    architecture.setdefault("retryable_generation_failures", [])
    architecture.setdefault("schema_failures", [])
    # Report identity is stamped after display derivation; no semantic graph
    # mutation is permitted below this point.
    architecture["validation_report"]["graph_fingerprint"] = architecture["graph_fingerprint"]
    architecture["electronic_gate_applied"] = True

    return architecture


def validate_graph_cardinality_generic(architecture):
    """Generic duplicate/quantity sanity checks.

    This avoids product-specific rules while still catching common graph/BOM problems:
    matrix-expanded nodes, aggregate set nodes rendered alongside instance nodes,
    duplicated labels, and quantity text in visual labels.
    """
    issues = []
    components = architecture.get("components", [])
    seen_ids = set()
    seen_labels = {}
    for component in components:
        cid = str(component.get("id") or "")
        label = str(component.get("label") or "")
        if not cid:
            issues.append("Graph component missing id.")
            continue
        if cid in seen_ids:
            issues.append(f"Duplicate graph component id: {cid}.")
        seen_ids.add(cid)

        normalized_label = normalize_short_text(label)
        if normalized_label:
            seen_labels.setdefault(normalized_label, []).append(cid)

        if label_has_quantity_artifact(label):
            issues.append(f"Graph label contains duplicated quantity text: {label}.")

        # Catch accidental matrix IDs like motor_1_3, led_2_4, sensor_1_1.
        if re.search(r"_[0-9]+_[0-9]+$", cid):
            issues.append(f"Matrix-expanded graph node is not allowed unless explicitly justified: {cid}.")

    component_by_id = {str(component.get("id") or ""): component for component in components}
    for label, ids in seen_labels.items():
        if len(ids) <= 1 or len(components) <= 1:
            continue
        duplicate_components = [component_by_id[item_id] for item_id in ids if item_id in component_by_id]
        part_ids = {
            str(component.get("part_id") or component.get("bom_part_id") or component.get("_source_material_id") or "")
            for component in duplicate_components
        }
        part_ids.discard("")
        explicit_instance_ids = []
        instance_stems = []
        for component in duplicate_components:
            component_id = str(component.get("id") or "")
            # Common physical-instance suffixes and numeric indices are
            # canonical station identifiers, not duplicate-node evidence.
            match = re.match(
                r"^(.*?)(?:_(?:fl|fr|rl|rr|front_left|front_right|rear_left|rear_right|left|right|front|rear|upper|lower|top|bottom|[0-9]+))$",
                component_id,
                flags=re.IGNORECASE,
            )
            if match:
                explicit_instance_ids.append(component_id)
                instance_stems.append(match.group(1))
            elif component.get("instance_index") or component.get("physical_instance_id") or component.get("station"):
                explicit_instance_ids.append(component_id)
                instance_stems.append(str(component.get("instance_family_id") or component.get("part_id") or component.get("type") or label))

        same_declared_part = len(part_ids) == 1
        positional_instance_family = bool(
            len(explicit_instance_ids) == len(duplicate_components)
            and len(set(instance_stems)) == 1
            and len({component_kind(component) for component in duplicate_components}) == 1
        )
        repeated_physical_instances = bool(
            len(duplicate_components) == len(ids)
            and all(normalize_quantity_value(component.get("quantity"), 1) == 1 for component in duplicate_components)
            and len(set(ids)) == len(ids)
            and (same_declared_part or positional_instance_family)
        )
        if repeated_physical_instances:
            # Repeated motors, speakers, sensors, fans, and other purchased
            # units may legitimately share one exact part label.  Distinct
            # canonical station/instance ids preserve physical identity even
            # when an upstream model omitted the shared BOM part id.
            continue
        issues.append(f"Duplicate visual component label '{label}' appears on nodes {ids}; use unique physical instances or one aggregate node, not both.")

    material_ids = {str(material.get("id") or "") for material in architecture.get("materials", [])}
    represented_materials = set()
    for component in components:
        for key in ("part_id", "bom_part_id", "_source_material_id"):
            value = str(component.get(key) or "")
            if value in material_ids:
                represented_materials.add(value)

    for material in architecture.get("materials", []):
        material_id = str(material.get("id") or "")
        if not material_id:
            continue
        if material.get("render_in_graph") is False:
            continue
        quantity = int(material.get("quantity") or 1)
        # If a live material has quantity > 1 and only one graph node represents it,
        # require the label/role to make clear that it is an aggregate set, otherwise
        # frontends often multiply it incorrectly.
        matching = [
            c for c in components
            if material_id in {str(c.get("part_id") or ""), str(c.get("bom_part_id") or ""), str(c.get("_source_material_id") or "")}
        ]
        if quantity > 1 and len(matching) == 1:
            component = matching[0]
            ctext = text_blob(component.get("label"), component.get("role"), component.get("quantity_role"))
            graph_quantity = normalize_quantity_value(component.get("graph_quantity"), 1)
            active_quantity = normalize_nonnegative_quantity(component.get("active_quantity"), graph_quantity)
            spare_quantity = normalize_nonnegative_quantity(component.get("spare_quantity"), 0)
            semantics_explain_quantity = bool(
                component.get("aggregate_node")
                or graph_quantity > 1
                or spare_quantity > 0
                or active_quantity + spare_quantity == quantity
                or normalize_quantity_value(component.get("bom_quantity") or quantity, quantity) == quantity
            )
            if not semantics_explain_quantity and not has_any(ctext, [
                "set", "array", "bank", "pack", "module with", "assembly", "group",
                "4x", "4×", "qty 4", "quantity 4", "(x4)", "(4x)", "set of 4",
                "4pcs", "4 pcs", "four"
            ]):
                issues.append(
                    f"Quantity representation ambiguous: BOM item {material_id} has quantity {quantity}, "
                    "but the graph has one matching node that is not clearly labeled as an aggregate set."
                )
    return list(dict.fromkeys(issues))



def clean_external_interface_phrase(phrase):
    phrase = str(phrase or "").strip(" .,:;!?()[]{}\"'")
    phrase = re.sub(r"\s+", " ", phrase)
    return phrase.lower()


def looks_like_named_external_target(phrase):
    phrase = clean_external_interface_phrase(phrase)
    if not phrase or len(phrase) > 60:
        return False

    useless_targets = {
        "fun", "me", "myself", "practice", "learning", "school", "homework",
        "a project", "the project", "testing", "cheap", "beginner", "beginners",
        "simple", "basic", "later",
    }
    if phrase in useless_targets:
        return False

    if re.fullmatch(r"\d+(?:\.\d+)?\s*(?:v|a|w|ohm|ohms|mah|mm|cm|in|inch|inches|s)", phrase):
        return False

    tokens = [
        token for token in re.findall(r"[a-z0-9+.#-]{2,}", phrase)
        if token not in STOPWORD_TERMS
    ]
    if not tokens or len(tokens) > 7:
        return False

    named_device_terms = [
        "phone", "iphone", "ipad", "android", "tablet", "laptop", "macbook",
        "computer", "pc", "host", "console", "switch", "camera", "printer",
        "router", "tv", "monitor", "raspberry pi", "arduino", "esp32", "esp8266",
        "stm32", "pico", "jetson", "board", "sbc", "platform", "controller",
        "vehicle", "car", "bike", "bicycle", "drone", "robot", "room", "outdoor",
        "garden", "greenhouse", "workbench", "wall", "desk", "environment",
    ]
    if has_any(phrase, named_device_terms):
        return True

    # Model numbers are a useful generic signal only when attached to a short target.
    return len(tokens) <= 4 and any(re.search(r"\d", token) for token in tokens)


def extract_requested_external_interfaces(prompt):
    """Generic extraction of named external things the build must interface with.

    This deliberately does not build product templates. It catches explicit
    interface language plus cautious "for X" phrasing when X looks like a named
    device, platform, board, or environment rather than a filler phrase.
    """
    prompt = str(prompt or "").lower()
    patterns = [
        (r"plug(?:ged)?\s+into\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"connect(?:ed)?\s+to\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"interface\s+with\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"receive(?:s|d)?\s+from\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"play(?:s|ing)?\s+from\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"charge(?:s|d|ing)?\s+from\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"control(?:led)?\s+by\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"measure(?:s|ing)?\s+(?:from\s+)?(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"send(?:s|ing)?\s+to\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", False),
        (r"\bfor\s+(?:my\s+|a\s+|an\s+|the\s+)?([a-z0-9 +.#\-/]+)", True),
    ]
    stop_at = re.compile(r"\b(that|which|with|and|to|so|while|using|through|via|because|when|where|but|if|please)\b")
    interfaces = []
    for pattern, cautious in patterns:
        for match in re.finditer(pattern, prompt, flags=re.IGNORECASE):
            phrase = clean_external_interface_phrase(stop_at.split(match.group(1))[0])
            if not phrase or len(phrase) > 60:
                continue
            if cautious and not looks_like_named_external_target(phrase):
                continue
            tokens = [t for t in re.findall(r"[a-z0-9+.#-]{2,}", phrase) if t not in STOPWORD_TERMS]
            if tokens and phrase not in interfaces:
                interfaces.append(phrase)
    return interfaces[:6]

def prompt_requests_external_interface(prompt):
    return bool(extract_requested_external_interfaces(prompt))


def prompt_requests_output_or_result(prompt):
    text = str(prompt or "").lower()
    # Broad verbs/nouns for a user-facing result. This is intentionally general:
    # it catches sound, light, motion, heat, display, data, charge, communication, etc.
    return bool(re.search(
        r"\b(speaker|sound|audio|music|voice|light|led|lamp|display|screen|motor|move|motion|pump|heat|heater|cool|fan|charge|charger|power|measure|sense|detect|record|log|send|receive|communicate|alarm|buzzer|actuate|open|close|lock|unlock|output)\b",
        text,
        flags=re.IGNORECASE,
    ))


def component_mentions_any(component, terms):
    blob = text_blob(
        component.get("id"), component.get("label"), component.get("type"),
        component.get("role"), component.get("part_id"), component.get("bom_part_id"),
        component.get("_source_material_id"), " ".join(as_list(component.get("interfaces")))
    )
    return any(term in blob for term in terms)


def validate_requested_interfaces_present(result, messages):
    latest = prompt_latest_user_message(messages)
    requested = extract_requested_external_interfaces(latest)
    if not requested:
        return []

    arch_text = architecture_search_text(result)
    issues = []
    for interface in requested:
        tokens = [
            token for token in re.findall(r"[a-z0-9+.#-]{2,}", interface.lower())
            if token not in STOPWORD_TERMS
        ]
        # Require at least one distinctive token, or two tokens when possible.
        if not tokens:
            continue
        required = 1 if len(tokens) <= 2 else 2
        matched = [token for token in tokens if token in arch_text]
        if len(matched) < required:
            issues.append(
                f"Requested interface missing: latest prompt references '{interface}', but the architecture does not include a matching external device, input connector, adapter, or interface node."
            )
    return issues


def graph_neighbors(architecture):
    incoming = {}
    outgoing = {}
    for connection in architecture.get("connections", []):
        source = connection.get("from")
        target = connection.get("to")
        incoming.setdefault(target, []).append(connection)
        outgoing.setdefault(source, []).append(connection)
    return incoming, outgoing


def connection_is_power(connection):
    kind = connection_wire_kind_token(connection)
    if kind == "power":
        return True

    text = connection_text(connection)
    return has_any(text, [
        "vbat",
        "vin",
        "vcc",
        "5v",
        "3.3v",
        "12v",
        "24v",
        "gnd",
        "ground",
        "battery",
        "power",
        "supply",
        "bec",
        "ubec",
        "phase",
        "motor phases",
        "load output",
    ])


def connection_is_signal_like(connection):
    wire_kind = str(connection.get("wire_kind") or "").strip().lower()
    kind = str(connection.get("kind") or connection.get("primary_kind") or "").strip().lower()
    if wire_kind in {"data", "signal", "control"}:
        return True
    if kind in {"data", "signal", "control", "software_api", "human_interaction"}:
        return True
    text = connection_text(connection)
    return bool(re.search(r"\b(signal|control|input|data|audio|analog|digital|pwm|uart|i2c|spi|can|usb|rx|tx|sbus|dshot|video)\b", text, flags=re.IGNORECASE))

LOAD_DRIVE_TERMS = [
    "out+", "out-", "out_l", "out_r", "output", "load output",
    "speaker output", "speaker+", "speaker-", "speaker_pos", "speaker_neg",

    # Motors / ESCs
    "motor phase", "motor phases", "phase wire", "phase wires",
    "phase_a", "phase_b", "phase_c",
    "phase a", "phase b", "phase c",
    "phase u", "phase v", "phase w",
    "m1a", "m1b", "m1c",
    "m2a", "m2b", "m2c",
    "m3a", "m3b", "m3c",
    "m4a", "m4b", "m4c",
    "esc_m1", "esc_m2", "esc_m3", "esc_m4",
    "motor1_phases", "motor2_phases", "motor3_phases", "motor4_phases",
    "three-phase", "3-phase",

    # Generic loads
    "coil", "drive", "drives", "switched", "switched return",
    "led output", "heater output", "pump output", "fan output",
    "actuator output", "bt_load", "btl", "bridge tied load",
]

def connection_is_load_drive(connection):
    text = connection_text(connection)

    if connection_is_power(connection):
        return True

    if connection_is_output_like(connection):
        return True

    return has_any(text, LOAD_DRIVE_TERMS)

def component_is_driver_like(component):
    if not component:
        return False

    kind = component_kind(component)
    text = component_text(component)

    return (
        kind == "driver"
        or has_any(text, [
            "driver",
            "motor driver",
            "esc",
            "electronic speed controller",
            "4-in-1 esc",
            "4 in 1 esc",
            "h-bridge",
            "mosfet",
            "relay",
            "triac",
            "opto-triac",
            "optotriac",
            "ac switch",
            "solid state relay",
            "power stage",
            "load driver",
        ])
    )


def edge_is_driver_output_to_load(edge):
    text = connection_text(edge)
    kind = connection_wire_kind_token(edge)
    structured_role = normalize_short_text(
        edge.get("wire_role")
        or edge.get("signal_role")
        or edge.get("classification")
        or edge.get("connection_kind")
    ).replace("-", "_").replace(" ", "_")
    structured_roles = {
        normalize_short_text(value).replace("-", "_").replace(" ", "_")
        for value in as_list(edge.get("signal_roles"))
    }
    if structured_role in {
        "load_output", "motor_output", "actuator_output", "phase_output",
        "switched_output", "driver_output",
    } or structured_roles & {
        "load_output", "motor_output", "actuator_output", "phase_output",
        "switched_output", "driver_output",
    }:
        return True

    if kind == "power" and has_any(text, [
        "motor",
        "phase",
        "phases",
        "output",
        "load",
        "drive",
        "driver",
        "esc",
        "speaker",
        "heater",
        "pump",
        "fan",
        "led",
        "actuator",
    ]):
        return True

    if connection_is_output_like(edge):
        return True

    return has_any(text, LOAD_DRIVE_TERMS)


def component_is_inline_driver_path_monitor(component):
    """Return true for a transparent measurement/protection element in a load path.

    Three-phase current shunts/Hall sensors and similar series monitors sit
    physically between the inverter and motor.  Requiring a fictitious direct
    inverter-to-motor edge would bypass that real current path and duplicate
    conductors in the canonical graph.
    """
    if not component:
        return False
    capabilities = {
        normalize_short_text(
            value.get("name") or value.get("kind") or value.get("id")
            if isinstance(value, dict)
            else value
        ).replace("-", "_").replace(" ", "_")
        for value in as_list(component.get("capabilities"))
    }
    if capabilities & {
        "inline_power_monitor", "phase_current_sensor", "bus_current_sensor",
        "current_path_monitor", "power_path_monitor",
    }:
        return True
    identity = component_text(component)
    return bool(
        re.search(r"\b(?:phase|bus|dc[- ]?link)\s+current\b", identity, re.I)
        and re.search(r"\b(?:sensor|monitor|measurement|shunt|hall)\b", identity, re.I)
    )


def load_has_driver_output_path(architecture, load_id):
    by_id = component_by_id(architecture)

    for edge in component_edges(architecture, load_id):
        other = by_id.get(connection_other_id(edge, load_id))
        if component_is_driver_like(other) and edge_is_driver_output_to_load(edge):
            return True

        # Accept one compiler-owned transparent monitor between a physical
        # driver and its load. Both edges must still be output/power-like.
        if not component_is_inline_driver_path_monitor(other) or not edge_is_driver_output_to_load(edge):
            continue
        intermediary_id = str((other or {}).get("id") or "")
        for upstream_edge in component_edges(architecture, intermediary_id):
            if upstream_edge is edge or str(upstream_edge.get("id") or "") == str(edge.get("id") or ""):
                continue
            upstream = by_id.get(connection_other_id(upstream_edge, intermediary_id))
            if component_is_driver_like(upstream) and edge_is_driver_output_to_load(upstream_edge):
                return True

    return False

def connection_is_output_like(connection):
    if str(connection.get("wire_kind") or "").lower() == "mechanical":
        return True
    text = connection_text(connection)
    return bool(re.search(r"\b(output|load|speaker|motor|actuator|led|lamp|heater|pump|fan|drive|drives|phase|power out|out[+-])\b", text, flags=re.IGNORECASE))


FUNCTIONAL_INPUT_KINDS = {"communication", "connector", "external_interface", "external_power_source", "sensor", "controller", "computer"}
FUNCTIONAL_PROCESSING_KINDS = {"driver", "controller", "computer", "regulator", "communication"}
FUNCTIONAL_OUTPUT_KINDS = {
    "actuator",
    "mechanical_load",
    "display",
    "communication",
}
POWER_PATH_KINDS = {"power_source", "external_power_source", "power_distribution", "regulator"}
POWERED_MODULE_KINDS = {"driver", "controller", "computer", "sensor", "display", "communication", "regulator", "actuator"}


def interface_tokens(interface):
    return [
        token for token in re.findall(r"[a-z0-9+.#-]{2,}", str(interface or "").lower())
        if token not in STOPWORD_TERMS
    ]


def component_matches_requested_interface(component, interface):
    tokens = interface_tokens(interface)
    if not tokens:
        return False
    ctext = component_text(component)
    required = 1 if len(tokens) <= 2 else 2
    return sum(1 for token in tokens if token in ctext) >= required


def requested_external_component_ids(architecture, requested):
    matches = []
    for component in architecture.get("components", []):
        if any(component_matches_requested_interface(component, interface) for interface in requested):
            matches.append(component.get("id"))
    return [component_id for component_id in matches if component_id]


def connector_component_ids(architecture):
    return [
        component.get("id") for component in architecture.get("components", [])
        if component.get("id") and (component_kind(component) in {"connector", "external_interface"} or text_has_connector(component_text(component)))
    ]


def processing_component_ids(architecture):
    ids = []
    for component in architecture.get("components", []):
        cid = component.get("id")
        if not cid:
            continue
        kind = component_kind(component)
        ctext = component_text(component)
        if kind in FUNCTIONAL_PROCESSING_KINDS or text_has_driver_stage(ctext) or has_any(ctext, ["processor", "converter", "conversion", "power stage"]):
            ids.append(cid)
    return ids


def output_load_component_ids(architecture, latest_prompt=""):
    ids = []
    prompt_text = str(latest_prompt or "").lower()

    charge_or_power_output = bool(re.search(
        r"\b(charge|charger|power|supply)\b",
        prompt_text,
        flags=re.IGNORECASE,
    ))

    for component in architecture.get("components", []):
        cid = component.get("id")

        if not cid:
            continue

        kind = component_kind(component)
        ctext = component_text(component)

        if component_is_nonpower_external(component):
            continue

        if kind in FUNCTIONAL_OUTPUT_KINDS:
            ids.append(cid)
            continue

        # Defensive fallback for acoustic/electrical loads.
        if text_is_raw_speaker_load(ctext):
            ids.append(cid)
            continue

        if kind == "connector" and charge_or_power_output and has_any(ctext, ["output", "load", "charge", "device", "usb-c", "barrel"]):
            ids.append(cid)

    return ids

def component_is_nonpower_external(component):
    """True for context devices that operate without product power wiring.

    This includes handheld radios, internally powered monitors, and standalone
    Remote ID beacons. A self-powered backup device that still exposes an
    operating 5V/VIN input (for example a recovery buzzer) remains a live
    electrical component and is not exempted.
    """

    kind = component_kind(component)

    if kind == "external_power_source":
        return False

    selected_status = str(component.get("selected_status") or "").strip().lower()
    if kind == "external_interface" or selected_status == "external":
        return True

    capabilities = set(infer_capabilities(component))
    if "self_powered" not in capabilities:
        return False

    terminal_text = text_blob(
        component.get("pins"),
        component.get("interfaces"),
        component.get("voltage"),
    ).lower()
    has_operating_supply_input = bool(re.search(
        r"(?:^|[^a-z0-9])(?:vin|vcc|vdd|vbat|bat\+|b\+|3v3|5v|9v|12v|24v|dc input|power input|supply input)(?:$|[^a-z0-9])",
        terminal_text,
    ))
    return not has_operating_supply_input

def connected_component_ids(architecture):
    ids = set()
    for connection in architecture.get("connections", []):
        if connection.get("from"):
            ids.add(connection.get("from"))
        if connection.get("to"):
            ids.add(connection.get("to"))
    return ids


def component_by_id(architecture):
    return {
        component.get("id"): component
        for component in architecture.get("components", [])
        if component.get("id")
    }


def connection_other_id(connection, component_id):
    if connection.get("from") == component_id:
        return connection.get("to")
    if connection.get("to") == component_id:
        return connection.get("from")
    return None


def component_edges(architecture, component_id):
    return [
        connection for connection in architecture.get("connections", [])
        if connection.get("from") == component_id or connection.get("to") == component_id
    ]

FUNCTIONAL_MATING_TERMS = [
    "plug", "jack", "socket", "receptacle", "connector", "adapter",
    "cable", "trs", "trrs", "3.5mm", "audio", "usb", "usb-c",
    "lightning", "hdmi", "rca", "barrel", "mating", "mates",
]

def connection_is_functional_mating_edge(architecture, connection):
    if connection_wire_kind_token(connection) != "mechanical":
        return False

    text = connection_text(connection)
    if not has_any(text, FUNCTIONAL_MATING_TERMS):
        return False

    by_id = component_by_id(architecture)
    from_component = by_id.get(connection.get("from"))
    to_component = by_id.get(connection.get("to"))

    if not from_component or not to_component:
        return False

    endpoint_kinds = {
        component_kind(from_component),
        component_kind(to_component),
    }

    endpoint_text = text_blob(
        component_text(from_component),
        component_text(to_component),
        text,
    )

    connectorish = {"connector", "external_interface", "communication"}

    return (
        bool(endpoint_kinds & connectorish)
        and has_any(endpoint_text, FUNCTIONAL_MATING_TERMS)
    )


def connection_allowed_for_path(architecture, connection, allowed_wire_kinds=None):
    allowed_wire_kinds = set(allowed_wire_kinds or [])

    if not allowed_wire_kinds:
        return True

    token = connection_wire_kind_token(connection)

    if token in allowed_wire_kinds:
        return True

    # A physical connector/cable mating can be part of an information path.
    # Example: Lightning adapter mechanically accepts a TRS cable, then that cable carries audio.
    if "data" in allowed_wire_kinds and connection_is_functional_mating_edge(architecture, connection):
        return True

    return False

def graph_path_exists(architecture, start_ids, target_ids, allowed_wire_kinds=None):
    start_ids = {component_id for component_id in start_ids if component_id}
    target_ids = {component_id for component_id in target_ids if component_id}
    if not start_ids or not target_ids:
        return False
    if start_ids & target_ids:
        return True

    allowed_wire_kinds = set(allowed_wire_kinds or [])
    adjacency = {}
    for connection in architecture.get("connections", []):
        if not connection_allowed_for_path(architecture, connection, allowed_wire_kinds):
            continue
        source = connection.get("from")
        target = connection.get("to")
        if not source or not target:
            continue
        adjacency.setdefault(source, set()).add(target)
        adjacency.setdefault(target, set()).add(source)

    visited = set(start_ids)
    queue = list(start_ids)
    while queue:
        current = queue.pop(0)
        for neighbor in adjacency.get(current, set()):
            if neighbor in target_ids:
                return True
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append(neighbor)
    return False

def connection_is_ground_only_power_edge(connection):
    if not connection_is_power(connection):
        return False

    text = connection_text(connection)

    has_ground = has_any(text, [
        "gnd", "ground", "common ground", "gnd_common", "negative return",
    ])

    has_positive_power = has_any(text, [
        "5v", "3.3v", "12v", "24v", "vcc", "vin", "vout",
        "vbat", "bat+", "positive", "v+", "out+", "reg_out",
    ])

    return has_ground and not has_positive_power


def regulator_feeds_driver_positive_power(architecture):
    by_id = component_by_id(architecture)

    for connection in architecture.get("connections", []):
        if not connection_is_power(connection):
            continue

        if connection_is_ground_only_power_edge(connection):
            continue

        from_component = by_id.get(connection.get("from"))
        to_component = by_id.get(connection.get("to"))

        if not from_component or not to_component:
            continue

        endpoint_kinds = {component_kind(from_component), component_kind(to_component)}

        if endpoint_kinds == {"regulator", "driver"}:
            return True

    return False

def mechanical_load_has_valid_path(architecture, load_id):
    by_id = component_by_id(architecture)

    for edge in component_edges(architecture, load_id):
        if connection_wire_kind_token(edge) != "mechanical":
            continue

        other = by_id.get(connection_other_id(edge, load_id))
        if not other:
            continue

        if component_kind(other) in {"actuator", "mechanical_structure"}:
            return True

    return False

def component_has_neighbor_kind(architecture, component_id, neighbor_kinds, wire_kind=None):
    by_id = component_by_id(architecture)
    neighbor_kinds = set(neighbor_kinds)
    for edge in component_edges(architecture, component_id):
        if wire_kind and str(edge.get("wire_kind") or "").lower() != wire_kind:
            continue
        other = by_id.get(connection_other_id(edge, component_id))
        if other and component_kind(other) in neighbor_kinds:
            return True
    return False


SENSOR_DOWNSTREAM_KINDS = {
    "controller", "computer", "communication", "display", "driver",
    "regulator", "connector", "external_interface",
}


def connection_is_information_family(connection):
    kind = normalize_connection_kind_from_text(
        connection.get("kind") or connection.get("primary_kind") or connection.get("wire_kind") or connection.get("interface"),
        connection,
    )
    return connection_family_label(kind) in {"signal", "data", "control"} or connection_is_signal_like(connection)


def sensor_has_valid_information_output(architecture, sensor_id):
    by_id = component_by_id(architecture)
    for edge in component_edges(architecture, sensor_id):
        if not connection_is_information_family(edge):
            continue
        other = by_id.get(connection_other_id(edge, sensor_id))
        if not other:
            continue
        if component_kind(other) not in SENSOR_DOWNSTREAM_KINDS:
            continue

        # Treat information edges as valid regardless of generated direction.
        # LLMs often describe "FC receives video from camera" as FC -> camera even
        # though the functional information path is camera -> FC. Camera -> FC -> VTX
        # should therefore stay valid as long as the edge is signal/data/control/video.
        return True
    return False


def component_is_self_contained_powered_module(component):
    capabilities = {
        normalize_short_text(
            capability.get("name") or capability.get("kind") or capability.get("id")
            if isinstance(capability, dict)
            else capability
        ).replace("-", "_").replace(" ", "_")
        for capability in as_list(component.get("capabilities"))
    }
    if capabilities & {
        "self_contained_powered_module", "integrated_driver", "active_module",
    }:
        return True
    if component.get("self_contained_powered_module") is True:
        return True

    identity = component_text(component)
    if has_any(identity, [
        "self contained", "self-contained", "standalone", "powered module",
        "integrated driver", "built-in driver", "built in driver", "active module",
    ]):
        return True

    # A three-terminal recovery/lost-model beeper with explicit operating
    # supply, return, and logic/control is an active module, not a raw piezo
    # load.  This remains conservative: a two-terminal passive buzzer will not
    # satisfy the signature and still requires a qualified driver path.
    normalized_pins = {
        re.sub(r"[^A-Z0-9]+", "", str(pin or "").upper())
        for pin in as_list(component.get("pins"))
        if not isinstance(pin, dict)
    }
    typed_pin_text = " ".join(
        str(interface.get("pin") or interface.get("name") or interface.get("signal_role") or "")
        for interface in as_list(component.get("typed_interfaces"))
        if isinstance(interface, dict)
    ).upper()
    terminal_text = " ".join(sorted(normalized_pins)) + " " + typed_pin_text
    has_supply = bool(re.search(r"\b(?:3V3|5V|9V|12V|24V|VIN|VCC|VDD|VBAT|POWER|PWR)\b", terminal_text))
    has_return = bool(re.search(r"\b(?:GND|GROUND|0V|VSS)\b", terminal_text))
    has_control = bool(re.search(r"\b(?:BUZ(?:Z)?|BZ|BEEP|CTRL|CONTROL|SIGNAL|ENABLE|EN)(?:NEG|POS)?\b", terminal_text))
    recovery_identity = bool(re.search(
        r"\b(?:lost[ -]?model|recovery|finder|self[ -]?powered)\b[^.;,]{0,60}\b(?:buzzer|beeper)\b|"
        r"\b(?:active buzzer|powered beeper|buzzer module|beeper module)\b",
        identity,
        flags=re.IGNORECASE,
    ))
    return bool(recovery_identity and has_supply and has_return and has_control)


def component_is_passive_contact(component):
    """Return true for unpowered contact closures used as signal sources.

    Capability metadata is authoritative.  The small identity fallback exists
    for legacy graphs that only supplied labels/pins; it deliberately requires
    contact-specific evidence so powered Hall sensors and active modules are not
    accidentally exempted from power validation.
    """
    capabilities = {
        normalize_short_text(
            capability.get("name") or capability.get("kind") or capability.get("id")
            if isinstance(capability, dict)
            else capability
        )
        for capability in as_list(component.get("capabilities"))
    }
    if capabilities & {"dry contact", "dry_contact", "passive contact", "passive_contact"}:
        return True

    text = component_text(component)
    pins = normalize_short_text(" ".join(str(pin) for pin in as_list(component.get("pins"))))
    contact_identity = has_any(text, [
        "reed switch", "reed sensor", "reed contact", "dry contact", "push button",
        "pushbutton", "mechanical limit switch", "relay contact",
    ])
    contact_pins = has_any(pins, [" no ", " nc ", " com "]) or {
        "no", "nc", "com"
    } & set(pins.split())
    active_evidence = has_any(text, [
        "hall effect", "hall-effect", "powered sensor", "active module",
        "vcc", "vdd", "supply input",
    ])
    return bool(contact_identity and (contact_pins or "dry contact" in text) and not active_evidence)

def validate_driver_interface_invariants(result, messages):
    """Generic driver/power-stage rule.

    Normal drivers usually need power input, control/input, and load output.
    Low-side MOSFET switches are valid when they have:
    controller/control path -> gate, load negative -> drain, source -> ground,
    and the load positive is fed from a source/distribution rail.
    """
    architecture = result.get("architecture") or {}
    components = architecture.get("components", [])
    by_id = component_by_id(architecture)
    incoming, outgoing = graph_neighbors(architecture)
    issues = []

    def connection_is_ground_reference(edge):
        text = connection_text(edge)
        return bool(re.search(
            r"\b("
            r"mosfet_source_gnd|source\s*(?:to|->)?\s*(?:gnd|ground)|"
            r"common\s+ground|gnd_common|ground\s+reference|source\s+ground"
            r")\b",
            text,
            flags=re.IGNORECASE,
        ))

    def connection_is_switched_load_return(edge):
        text = connection_text(edge)
        return has_any(text, [
            "drain", "switched return", "switched negative",
            "negative switched", "load negative", "fan negative",
            "motor negative", "fan_neg_switched", "low-side", "low side",
        ])

    def driver_has_control_path(driver_id):
        # Direct controller/computer -> driver path.
        if has_path_between_kinds(
            architecture,
            from_kinds={"controller", "computer", "communication", "sensor", "external_interface"},
            to_kinds={"driver"},
            wire_kinds={"data"},
            max_hops=4,
            allow_transparent=True,
        ):
            return True

        # Fallback: inspect local edges for gate/control language.
        for edge in incoming.get(driver_id, []) + outgoing.get(driver_id, []):
            edge_text = connection_text(edge)
            # Do not let words in compatibility prose (for example
            # "input directions") turn a power edge into a control edge.
            if connection_wire_kind_token(edge) == "data" and connection_is_signal_like(edge) and has_any(edge_text, [
                "gate", "gpio", "pwm", "enable", "control", "drive signal",

                # Generic driver input terms
                "input", "in_l", "in_r", "l_in", "r_in", "vin_l", "vin_r",
                "audio", "line level", "line-level", "analog", "signal in",
                "left input", "right input", "trs", "tip", "ring", "sleeve",
            ]):
                return True

        return False

    def driver_has_output_path(driver_id):
        for edge in incoming.get(driver_id, []) + outgoing.get(driver_id, []):
            other = by_id.get(connection_other_id(edge, driver_id))
            other_kind = component_kind(other) if other else "other"
            other_text = component_text(other) if other else ""
            edge_text = connection_text(edge)

            cascaded_driver_stage = (
                other_kind == "driver"
                and connection_is_signal_like(edge)
                and has_any(edge_text, [
                    "txd",
                    "rxd",
                    "logic output",
                    "logic input",
                    "transceiver",
                    "pre-driver",
                    "predriver",
                    "gate drive",
                    "physical layer",
                ])
            )

            other_is_output_endpoint = (
                other_kind in {
                    "actuator",
                    "display",
                    "communication",
                    "external_interface",
                    "connector",
                    "mechanical_load",
                }
                or text_is_raw_speaker_load(other_text)
                or is_live_external_interface(other)
                or has_any(edge_text, [
                    "canh",
                    "canl",
                    "differential",
                    "external bus",
                    "bus connector",
                    "motor phase",
                    "load output",
                ])
            )

            if other_is_output_endpoint:
                if edge_operating_kind(edge) in {
                    "power",
                    "data",
                    "mechanical",
                }:
                    return True

            other_is_output_endpoint = (
                cascaded_driver_stage
                or other_kind in {
                    "actuator",
                    "display",
                    "communication",
                    "external_interface",
                    "connector",
                    "mechanical_load",
                }
                or text_is_raw_speaker_load(other_text)
                or is_live_external_interface(other)
                or has_any(edge_text, [
                    "canh",
                    "canl",
                    "differential",
                    "external bus",
                    "bus connector",
                    "motor phase",
                    "load output",
                ])
            )

            if connection_is_switched_load_return(edge):
                return True

        return False

    def driver_has_direct_power_input(driver_id):
        for edge in incoming.get(driver_id, []) + outgoing.get(driver_id, []):
            # Ground/reference alone is not a positive supply input.
            if connection_is_ground_only_power_edge(edge):
                continue

            other = by_id.get(connection_other_id(edge, driver_id))
            other_kind = component_kind(other) if other else "other"
            edge_text = connection_text(edge)

            if not connection_is_power(edge):
                continue

            # Direct source/distribution/regulator feed.
            if other_kind in POWER_PATH_KINDS:
                return True

            # A controller may provide a regulated rail, such as ESP32 3V3
            # powering a CAN transceiver.
            if (
                edge.get("to") == driver_id
                and has_any(edge_text, [
                    "power input",
                    "supply input",
                    "vin",
                    "vcc",
                    "vbat",
                    "3.3v",
                    "3v3",
                    "5v",
                    "12v",
                    "24v",
                ])
            ):
                return True

        return False

    def driver_has_ground_reference(driver_id):
        return any(
            connection_is_ground_reference(edge)
            for edge in incoming.get(driver_id, []) + outgoing.get(driver_id, [])
        )

    def driver_has_switched_return(driver_id):
        return any(
            connection_is_switched_load_return(edge)
            for edge in incoming.get(driver_id, []) + outgoing.get(driver_id, [])
        )

    def load_positive_is_powered_near_driver(driver_id):
        # For low-side switching, the driver does not receive VIN directly.
        # The load positive is powered, and the load negative returns through the driver.
        driver_edges = incoming.get(driver_id, []) + outgoing.get(driver_id, [])
        load_ids = set()

        for edge in driver_edges:
            other_id = connection_other_id(edge, driver_id)
            other = by_id.get(other_id)
            if other and component_kind(other) in {"actuator", "mechanical_load"}:
                load_ids.add(other_id)

        for edge in architecture.get("connections", []):
            source = edge.get("from")
            target = edge.get("to")
            if source not in load_ids and target not in load_ids:
                continue

            other_id = target if source in load_ids else source
            other = by_id.get(other_id)
            other_kind = component_kind(other) if other else "other"

            if connection_is_power(edge) and (
                other_kind in POWER_PATH_KINDS
                or has_any(connection_text(edge), ["12v", "24v", "5v", "fused", "source", "power", "v+"])
            ):
                return True

        return False

    for component in components:
        if component_kind(component) != "driver":
            continue
        if is_safety_control_component(component):
            # A safety interlock/supervisor switches a permission or protected
            # power path; it is not an actuator driver. Dedicated power and
            # safety-chain validation owns this topology.
            continue

        cid = component.get("id")
        label = component.get("label") or cid
        self_contained = component_is_self_contained_powered_module(component)

        has_power = driver_has_direct_power_input(cid)
        has_signal = driver_has_control_path(cid)
        has_output = driver_has_output_path(cid)
        has_ground_reference = driver_has_ground_reference(cid)
        has_switched_return = driver_has_switched_return(cid)

        low_side_switch_ok = (
            has_signal
            and has_output
            and has_ground_reference
            and has_switched_return
            and load_positive_is_powered_near_driver(cid)
        )

        if not has_power and not low_side_switch_ok:
            issues.append(f"Driver power missing: {label} needs a power input, or a valid low-side switched load path with powered load positive and source-to-ground return.")

        if not has_signal and not self_contained:
            issues.append(f"Driver input/control missing: {label} needs a user input, sensor/controller signal, communication input, or stated self-contained control path.")

        if not has_output:
            issues.append(f"Driver output missing: {label} needs an output/load connection.")

    return issues

def validate_user_functional_chain(result, messages):
    """Deprecated compatibility shim; model contracts own functional topology."""
    return []

def validate_io_chain_generic(result, messages):
    """Deprecated compatibility shim; model contracts own I/O relationships."""
    return []

def has_bad_4s_5v_battery_label(text):
    text = str(text or "").lower()

    bad_patterns = [
        r"\b4s\s+5v\s+(?:lipo|battery|pack|power source)\b",
        r"\b5v\s+4s\s+(?:lipo|battery|pack|power source)\b",
        r"\b(?:lipo|battery|pack|power source)[^.;\n]{0,40}\b4s\b[^.;\n]{0,20}\b5v\b",
        r"\b(?:lipo|battery|pack|power source)[^.;\n]{0,40}\b5v\b[^.;\n]{0,20}\b4s\b",
    ]

    return any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in bad_patterns)

ESC_WITH_BEC_TERMS = [
    "4-in-1 esc",
    "4 in 1 esc",
    "electronic speed controller",
    "blheli",
    "dshot",
    "esc with bec",
    "esc/bec",
    "integrated esc",
    "integrated bec",
    "built-in bec",
    "built in bec",
    "esc provides",
    "bec output",
    "5v bec output",
    "powers flight controller",
    "powers fc",
]


def text_describes_integrated_driver_regulator(text):
    text = str(text or "").lower()
    if has_any(text, [
        "not an esc", "incorrectly used as esc", "treated as esc",
        "masquerading as esc", "without verification",
    ]):
        return False
    return has_any(text, ESC_WITH_BEC_TERMS)


def validate_model_quality_guard(result, messages=None):
    """Catch obvious model hallucinations that should never be self-certified."""
    architecture = (result or {}).get("architecture") or {}
    issues = []
    all_text = architecture_search_text(result)

    if has_bad_4s_5v_battery_label(all_text):
        issues.append("Model quality guard: incompatible battery label such as '4S 5V' appears in the architecture.")
    for material in architecture.get("materials", []):
        mtext = material_text(material)
        explicit = explicit_kind_from_category(material.get("category"))
        if explicit == "power_source" and text_has_battery_holder(mtext):
            issues.append("Model quality guard: a battery holder/clip/snap is labeled as a Power Source instead of support hardware.")
        if explicit in {"controller", "computer"} and has_any(mtext, ["transmitter", "radio transmitter", "handheld transmitter"]):
            issues.append("Model quality guard: a transmitter is being treated as a controller/flight controller.")
        if (
            explicit == "driver"
            and "bec" in mtext
            and not text_describes_integrated_driver_regulator(mtext)
        ):
            issues.append("Model quality guard: a BEC/regulator is being treated as an ESC/driver without verification.")

    by_id = component_by_id(architecture)
    for component in architecture.get("components", []):
        cid = component.get("id")
        ctext = component_text(component)
        explicit = explicit_kind_from_category(component.get("type"))
        kind = component_kind(component)

        if explicit == "power_source" and text_has_battery_holder(ctext):
            issues.append("Model quality guard: a battery holder/clip/snap component is labeled as a Power Source instead of support hardware.")
        if (explicit in {"controller", "computer"} or kind in {"controller", "computer"}) and has_any(ctext, ["transmitter", "radio transmitter", "handheld transmitter"]):
            issues.append("Model quality guard: a transmitter component is being treated as a controller/flight controller.")
        if (
            explicit == "driver"
            and "bec" in ctext
            and not text_describes_integrated_driver_regulator(ctext)
        ):
            issues.append("Model quality guard: a BEC/regulator component is being treated as an ESC/driver without verification.")
        if kind == "external_tool" and component_edges(architecture, cid):
            issues.append("Model quality guard: a charger/programmer/tool appears in the active graph.")
        if kind == "support":
            support_text = component_text(component)
            allowed_inline_support = has_any(support_text, [
                "terminal block", "bus", "ground bus", "testpoint", "test point",
                "jst", "connector", "header", "socket", "plug",
            ])

            for edge in component_edges(architecture, cid):
                if str(edge.get("wire_kind") or "").lower() in {"power", "data"} and not allowed_inline_support:
                    issues.append("Model quality guard: a support-only part is wired as a live electrical graph node.")

        # Passive parts are allowed to appear in electrical paths when they are explicit
        # circuit elements: resistors, pullups, pulldowns, TVS diodes, capacitors, etc.

    if messages is not None:
        latest = prompt_latest_user_message(messages)
        if prompt_requests_external_interface(latest) and prompt_requests_output_or_result(latest):
            has_signal = any(connection_is_signal_like(connection) for connection in architecture.get("connections", []))
            if not has_signal:
                issues.append("Requested interface missing: functional input/source missing and functional signal path missing between the requested external source and output/load.")

    return list(dict.fromkeys(issues))

PRE_GATE_ROLE_MISUSE_PREFIXES = (
    "Mechanical structure connection error:",
    "Support part used as active path:",
    "External tool placement error:",
)


def collect_pre_gate_architecture_issues(result):
    """Preserve only raw role misuse that normalization could erase.

    Missing driver, sensor, control, source, and mechanical paths are *not*
    carried forward from the raw graph. The authoritative engine may complete
    an unambiguous harness or mandatory relation, so those conditions must be
    evaluated against the final repaired graph. Carrying the raw finding into
    ``additional_issues`` created stale blockers that the later auditor could
    clear without changing the underlying design.
    """
    normalized = normalize_architecture_response(deepcopy(result))
    architecture = normalized.get("architecture") or {}
    return unique_issue_values([
        issue
        for issue in validate_role_paths(architecture)
        if str(issue or "").startswith(PRE_GATE_ROLE_MISUSE_PREFIXES)
    ])


_ARCHITECTURE_VALIDATION_TRANSIENT_KEYS = {
    "generation_repair_history",
    "repair_guard_history",
    "recovery_context",
    "resolution_ledger",
    "auditor_runs",
    "automatic_auditor_recovery",
    "candidate_quality",
    "canonical_pipeline_diagnostics",
    "display_graph",
    "render_connections",
    "connection_review",
    "render_connection_review",
    "validation_report",
    "validation_warnings",
    "compatibility_warnings",
    "blockers",
    "blocked_title",
    "validation_elapsed_seconds",
    "graph_fingerprint",
}

_ARCHITECTURE_VALIDATION_RUNTIME_KEYS = {
    "generation_repair_history",
    "repair_guard_history",
    "recovery_context",
    "resolution_ledger",
    "auditor_runs",
    "automatic_auditor_recovery",
    "registered_resolver_outcomes",
    "recovery_state",
    "automatic_repair_in_progress",
}


def _architecture_validation_projection(result):
    """Return only current design authority plus lightweight request metadata.

    Recovery/audit history can grow by hundreds of kilobytes during a long
    closure run. None of that history is an input to electrical topology
    validation, but the old path deep-copied and normalized it on every pass.
    Strip derived/history state before the expensive gate and reattach current
    runtime metadata afterward.
    """
    if not isinstance(result, dict):
        return deepcopy(result)
    projected = {}
    for key, value in result.items():
        if key in {
            "message", "repair_guard_history", "generation_repair_history",
            "recovery_context", "resolution_ledger", "auditor_runs",
        }:
            continue
        if key == "architecture" and isinstance(value, dict):
            projected_architecture = {
                arch_key: deepcopy(arch_value)
                for arch_key, arch_value in value.items()
                if arch_key not in _ARCHITECTURE_VALIDATION_TRANSIENT_KEYS
            }
            projected["architecture"] = projected_architecture
        else:
            projected[key] = deepcopy(value)
    return projected


def _restore_architecture_runtime_metadata(gated, source):
    if not isinstance(gated, dict) or not isinstance(source, dict):
        return gated
    target_architecture = gated.get("architecture")
    source_architecture = source.get("architecture")
    if not isinstance(target_architecture, dict) or not isinstance(source_architecture, dict):
        return gated
    for key in _ARCHITECTURE_VALIDATION_RUNTIME_KEYS:
        if key in source_architecture:
            target_architecture[key] = deepcopy(source_architecture.get(key))
    # Response-level recovery metadata is also diagnostic rather than design
    # authority. Preserve it without forcing the validator to copy it.
    for key in ("recovery_state", "automatic_repair_in_progress"):
        if key in source:
            gated[key] = deepcopy(source.get(key))
    return gated


def _architecture_validation_cache_key(result, messages=None):
    architecture = (result or {}).get("architecture") if isinstance(result, dict) else {}
    architecture = architecture if isinstance(architecture, dict) else {}
    fingerprint = graph_fingerprint(architecture)
    intent_hash = str(
        (result or {}).get("design_intent_content_hash")
        or architecture.get("design_intent_content_hash")
        or ""
    )
    prompt = prompt_latest_user_message(messages or []) if messages is not None else ""
    prompt_hash = hashlib.sha256(str(prompt or "").encode("utf-8")).hexdigest()[:12]
    return f"{ARCHITECTURE_VALIDATION_CACHE_VERSION}:{fingerprint}:{intent_hash}:{prompt_hash}"


def validate_and_gate_architecture(
    result,
    messages=None,
    additional_issues=None,
    *,
    validation_cache=None,
):
    """Run one authoritative architecture validation/design-gate pass.

    Validation now runs against a compact current-authority projection and may
    reuse a per-generation semantic-graph cache.  Recovery/audit history is not
    an engineering input and must not make later validations progressively more
    expensive.
    """
    started = time.monotonic()
    cache_key = None
    if isinstance(validation_cache, dict) and not additional_issues:
        try:
            cache_key = _architecture_validation_cache_key(result, messages)
            cached = validation_cache.get(cache_key)
        except Exception:
            cached = None
        if isinstance(cached, dict) and isinstance(cached.get("gated"), dict):
            gated = _restore_architecture_runtime_metadata(
                deepcopy(cached["gated"]),
                result,
            )
            architecture = (gated or {}).get("architecture") or {}
            blockers = deepcopy(as_list(cached.get("blockers")))
            architecture["validation_elapsed_seconds"] = 0.0
            architecture["validation_cache_hit"] = True
            print(
                "ARCHITECTURE AUTHORITATIVE VALIDATION CACHE HIT:",
                f"components={len(as_list(architecture.get('components')))}",
                f"connections={len(as_list(architecture.get('connections')))}",
                f"blockers={len(blockers)}",
            )
            return gated, blockers

    projected = _architecture_validation_projection(result)
    pre_gate_issues = deduplicate_mixed_issues(
        as_list(additional_issues) + collect_pre_gate_architecture_issues(projected)
    )
    gated = apply_design_gate(
        projected,
        pre_gate_issues,
        messages=messages,
    )
    architecture = (gated or {}).get("architecture") or {}
    blockers = as_list(architecture.get("structural_blockers"))
    elapsed = time.monotonic() - started
    architecture["validation_elapsed_seconds"] = round(elapsed, 3)
    architecture["validation_cache_hit"] = False
    if isinstance(validation_cache, dict) and cache_key:
        validation_cache[cache_key] = {
            "gated": deepcopy(gated),
            "blockers": deepcopy(blockers),
        }
        # A closure run should never accumulate an unbounded cache when models
        # keep producing novel candidates. The best current graphs are few.
        while len(validation_cache) > 16:
            validation_cache.pop(next(iter(validation_cache)))
    gated = _restore_architecture_runtime_metadata(gated, result)
    print(
        "ARCHITECTURE AUTHORITATIVE VALIDATION PASS:",
        f"elapsed={elapsed:.2f}s",
        f"components={len(as_list(architecture.get('components')))}",
        f"connections={len(as_list(architecture.get('connections')))}",
        f"blockers={len(blockers)}",
    )
    return gated, blockers


def reconcile_final_release_authority(result, historical_issues=None, messages=None):
    """Return release blockers for the exact final graph, never historical state.

    If the exact semantic graph already carries a validation report stamped with
    the same fingerprint, that report is authoritative and a second 15-45 second
    validator pass is unnecessary. Any graph mutation changes the semantic hash
    and automatically falls back to a fresh validation pass.
    """
    architecture = (result or {}).get("architecture") if isinstance(result, dict) else {}
    architecture = architecture if isinstance(architecture, dict) else {}
    try:
        current_fingerprint = graph_fingerprint(architecture)
    except Exception:
        current_fingerprint = ""
    report = architecture.get("validation_report") if isinstance(architecture.get("validation_report"), dict) else {}
    report_fingerprint = str(report.get("graph_fingerprint") or "")
    if (
        current_fingerprint
        and report_fingerprint == current_fingerprint
        and architecture.get("electronic_gate_applied") is True
    ):
        reconciled = deepcopy(result)
        reconciled_architecture = reconciled.get("architecture") or {}
        reconciled_architecture["final_release_validation_reused"] = True
        reconciled_architecture["final_release_validation_fingerprint"] = current_fingerprint
        return reconciled, deepcopy(as_list(reconciled_architecture.get("structural_blockers")))

    gated, blockers = validate_and_gate_architecture(
        result,
        messages,
    )
    architecture = (gated or {}).get("architecture") or {}
    architecture["final_release_validation_reused"] = False
    authoritative = as_list(architecture.get("structural_blockers"))
    return gated, authoritative


def finalize_generated_architecture_canonical_authority(result, messages=None):
    """Create the canonical schema-v7 release contract for a generated graph.

    The model-authored/electronic validation path historically returned a
    structurally clear legacy projection but did not always run the canonical
    architecture pipeline.  The frontend and every downstream generator
    correctly require that canonical completion gate, so a zero-blocker design
    could appear ready in System Design while Schematic, Firmware, and Physical
    Design remained locked.

    Run the deterministic canonical projection once, after the authoritative
    graph has reached its final fixed point and before the candidate release
    contract is applied.  No additional model repair is performed here; any
    canonical blocker is merged into the same structural-blocker ledger and
    therefore prevents downstream release honestly.
    """
    if not isinstance(result, dict):
        return result
    architecture = result.get("architecture")
    if not isinstance(architecture, dict):
        return result

    failure_type = str(
        result.get("failure_type")
        or architecture.get("failure_type")
        or ""
    ).strip()
    if failure_type in {
        "schema_invalid", "truncated_json", "retryable_generation_failure",
        "generation_failed",
    }:
        return result

    # Canonical projection is a release handoff, not a second repair engine.
    # Running it on an electronically blocked graph duplicates each missing
    # conductor across components, rails, requirements, and verification
    # obligations.  One sparse FPV graph therefore expanded from 15 useful
    # electronic findings to 138 misleading canonical findings.  Preserve the
    # authoritative electronic ledger and defer canonical release projection
    # until that graph is structurally clear.
    legacy_blockers = as_list(architecture.get("structural_blockers"))
    if legacy_blockers:
        deferred = deepcopy(result)
        deferred_architecture = deferred.setdefault("architecture", {})
        deferred_architecture["canonical_release_deferred"] = True
        deferred_architecture["canonical_release_deferred_reason"] = (
            "Electronic architecture has unresolved structural blockers; canonical release projection "
            "will run after the authoritative graph reaches zero blockers."
        )
        deferred_architecture["canonical_completion_gate"] = {
            "complete": False,
            "deferred": True,
            "blocker_count": len(legacy_blockers),
            "reason": deferred_architecture["canonical_release_deferred_reason"],
        }
        deferred_architecture["downstream_generation_allowed"] = False
        return deferred

    original_message = result.get("message")
    try:
        final_user_prompt = prompt_latest_user_message(messages or [])
        # Recompute candidate completeness against the final normalized graph.
        # Earlier quality reports may describe the raw model response before
        # first-pass harness completion or bounded repair and must not keep a
        # now-correct candidate artificially blocked.
        final_quality = evaluate_candidate_quality(
            result,
            final_user_prompt,
            issues=[],
            model_contract=architecture.get("planning_contract") if isinstance(architecture.get("planning_contract"), dict) else None,
        )
        architecture["candidate_quality"] = final_quality
        result["architecture"] = architecture
        canonicalized, diagnostics = run_canonical_release_handoff(
            result,
            user_prompt=final_user_prompt,
            quality_report=final_quality,
        )
        canonical_architecture = canonicalized.get("architecture") or {}
        canonical_architecture["canonical_pipeline_diagnostics"] = diagnostics
        canonicalized["architecture"] = canonical_architecture
        # The canonical pipeline authors the machine authority. Preserve the
        # concise generation response already prepared for the assistant UI.
        if original_message:
            canonicalized["message"] = original_message
        return canonicalized
    except Exception as error:
        failed = deepcopy(result)
        failed_architecture = failed.setdefault("architecture", {})
        blockers = as_list(failed_architecture.get("structural_blockers"))
        blockers.append({
            "id": "CANONICAL.PIPELINE_FAILED",
            "rule_id": "CANONICAL.PIPELINE_FAILED",
            "code": "CANONICAL.PIPELINE_FAILED",
            "severity": "structural_blocker",
            "blocking": True,
            "category": "canonical_release",
            "subject_type": "architecture",
            "subject_id": "architecture",
            "message": "Maverick could not produce the canonical architecture release contract for this generated graph.",
            "repairability": "compiler_defect",
            "evidence": [{"error_type": type(error).__name__}],
        })
        failed_architecture["structural_blockers"] = deduplicate_mixed_issues(blockers)
        failed_architecture["canonical_pipeline_error"] = {
            "error_type": type(error).__name__,
            "message": str(error),
        }
        return failed


def collect_architecture_issues_isolated(result, messages=None):
    """Collect issues from an isolated copy without mutating the candidate."""
    return collect_architecture_issues(
        deepcopy(result),
        deepcopy(messages) if messages is not None else None,
    )


def collect_architecture_issues(result, messages=None):
    """Compatibility wrapper returning blockers from one authoritative pass.

    New generation code should use :func:`validate_and_gate_architecture` so it
    can reuse the gated candidate rather than discard it.
    """
    _gated, blockers = validate_and_gate_architecture(result, messages)
    return blockers


def force_ready_for_first_prompt(result, internal_issues=None, messages=None):
    """Finalize display state without replacing the design with a canned archetype.

    The old backend used hardcoded starter architectures as a fallback. That made
    random prompts collapse into the wrong project. This function now only normalizes
    and labels the model-generated architecture. It never swaps in a product-specific
    template.
    """
    internal_issues = unique_issue_values(internal_issues)
    architecture = result.get("architecture") or {}

    architecture["validation_requirements"] = derive_backend_validation_requirements(architecture, internal_issues)

    architecture = finalize_architecture_display_contract(
        architecture,
        internal_issues,
        messages=messages,
    )
    result["architecture"] = architecture
    result["questions"] = [] if not internal_issues else as_list(result.get("questions"))
    result["mode"] = "architecture"
    latest_prompt = normalize_short_text(prompt_latest_user_message(messages or []))
    structural_blockers = as_list(architecture.get("structural_blockers"))
    verification_items = as_list(architecture.get("verification_items"))
    existing_message = str(result.get("message") or "").strip()
    claims_resolution = bool(re.search(
        r"\b(?:blockers? (?:fixed|resolved)|all blockers|buildable|ready to build|structurally complete)\b",
        existing_message,
        flags=re.IGNORECASE,
    ))
    if structural_blockers and (claims_resolution or "fix the blockers" in latest_prompt):
        root_count = int(
            (architecture.get("root_cause_counts") or {}).get("structural_blockers")
            or len(architecture.get("root_cause_groups") or [])
            or len(structural_blockers)
        )
        finding_count = len(structural_blockers)
        if root_count < finding_count:
            result["message"] = (
                f"{root_count} structural root cause{' remains' if root_count == 1 else 's remain'} "
                f"after validation, affecting {finding_count} validator findings; the design is not buildable yet."
            )
        else:
            result["message"] = (
                f"{root_count} structural root cause{' remains' if root_count == 1 else 's remain'} "
                "after validation; the design is not buildable yet."
            )
    elif not structural_blockers and "fix the blockers" in latest_prompt:
        count = len(verification_items)
        result["message"] = (
            f"Structural blockers resolved. {count} verification item{' remains' if count == 1 else 's remain'}."
            if count
            else "Structural blockers resolved. The remaining steps are build-time checks."
        )
    else:
        result["message"] = existing_message or (
            "I created a validated architecture draft." if not internal_issues
            else "I created an architecture draft, but it still needs review."
        )
    return result


def apply_design_gate(result, issues=None, messages=None):
    failure_type = str(
        (result or {}).get("failure_type")
        or ((result or {}).get("architecture") or {}).get("failure_type")
        or ""
    )
    if failure_type in {
        "schema_invalid", "truncated_json", "retryable_generation_failure",
    }:
        return ensure_warning_details(result)

    result = normalize_architecture_response(result)
    architecture = preprocess_architecture_for_validation(result.get("architecture") or {})
    result["architecture"] = architecture
    return ensure_warning_details(
        force_ready_for_first_prompt(result, issues, messages=messages)
    )


def label_has_quantity_artifact(label):
    return bool(re.search(r"(^|\s)(?:\d+\s*[x×]|[x×]\s*\d+)(\s|$)", str(label or ""), flags=re.IGNORECASE))


def connection_matches(connection, source, target, connection_type=None, wire_kind=None):
    if connection.get("from") != source or connection.get("to") != target:
        return False
    if connection_type and str(connection.get("connection_type") or "") != connection_type:
        return False
    if wire_kind and str(connection.get("wire_kind") or "") != wire_kind:
        return False
    return True


def _bounded_planning_context(request_context):
    """Return a deterministic, JSON-safe context for planning and cache keys."""
    if not isinstance(request_context, dict):
        return {}
    bounded = {}
    canvas = request_context.get("current_canvas")
    if isinstance(canvas, dict):
        bounded["current_canvas"] = {
            "node_count": int(canvas.get("node_count") or len(as_list(canvas.get("nodes")))),
            "edge_count": int(canvas.get("edge_count") or len(as_list(canvas.get("edges")))),
            "nodes": as_list(canvas.get("nodes"))[:24],
            "edges": as_list(canvas.get("edges"))[:36],
            "ignored_previous_canvas": bool(canvas.get("ignored_previous_canvas")),
        }
    recent = []
    for message in as_list(request_context.get("recent_conversation"))[-8:]:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        content = str(message.get("content") or "").strip()
        if content:
            recent.append({"role": role, "content": content[:2400]})
    if recent:
        bounded["recent_conversation"] = recent
    return bounded


def _criticize_model_contract(contract, user_prompt, request_context):
    """Optionally ask a second model pass to correct only the generic contract.

    This feature is off by default, so the current architecture assistant keeps
    the same number of model calls. When enabled, it may refine requirements and
    relationships but cannot create a final architecture or use product profiles.
    """
    critic_system_prompt = """
You are reviewing a model-authored hardware functional contract.
Return only one corrected JSON contract matching the supplied schema.
Do not create a hardware architecture, choose parts, or add optional features.
Keep user-authored constraints authoritative. Correct only omissions,
contradictions, broken IDs, quantities, and relationship directionality.
"""
    critic_user_prompt = f"""
Latest user request:
{user_prompt}

Bounded request context:
{json.dumps(request_context, ensure_ascii=False, separators=(',', ':'))}

Contract schema:
{json.dumps(MODEL_CONTRACT_SCHEMA, ensure_ascii=False, separators=(',', ':'))}

Contract to review:
{json.dumps(contract, ensure_ascii=False, separators=(',', ':'))}
"""
    response_text = call_llm_json(
        system_prompt=critic_system_prompt,
        user_prompt=critic_user_prompt,
        temperature=0.0,
        max_tokens=ARCHITECTURE_PLANNING_MAX_TOKENS,
        purpose="planning_critic",
    )
    parsed = parse_json_from_llm(response_text)
    reviewed, errors = normalize_model_contract(parsed, user_prompt)
    return reviewed if not errors else contract


def plan_architecture_requirements(user_prompt, request_context=None):
    """Create or load a model-authored, domain-agnostic functional contract."""
    prompt = str(user_prompt or "").strip()
    context = _bounded_planning_context(request_context)
    # Cache identity uses the caller-visible request context exactly, matching
    # the public cache helper. The bounded copy is only for prompt size control.
    cache_context = request_context if isinstance(request_context, dict) else {}
    cache_key = model_contract_cache_key(
        prompt,
        cache_context,
        planner_version=MODEL_CONTRACT_PLANNER_VERSION,
    )

    if ENABLE_MODEL_CONTRACT_CACHE:
        cached = load_cached_model_contract(MODEL_CONTRACT_CACHE_DIR, cache_key, prompt)
        if cached is not None:
            cached["cache_hit"] = True
            cached["cache_key"] = cache_key
            return cached

    planning_system_prompt = """
You are Maverick's hardware requirements planner.
Return only one JSON object matching the supplied model-contract schema.
Do not produce the final architecture, parts list, or wiring graph.
Do not use product-class templates or keyword-based starter designs.
Derive the minimum complete functional scope from the latest user request.
Represent every requirement as a typed condition with a stable ID, bounded
subject, operator, machine-readable value, unit, tolerance, priority, source,
verification method, and structured acceptance criteria. Use
functional_capability only when no bounded quantitative subject applies.
Represent required interactions as stable relationship IDs. Optional, future,
excluded, and merely discussed features must not become required requirements.
"""
    planning_user_prompt = f"""
Latest user request, source of truth:
{prompt}

Bounded request context:
{json.dumps(context, ensure_ascii=False, separators=(',', ':'))}

Return exactly one contract matching this JSON schema:
{json.dumps(MODEL_CONTRACT_SCHEMA, ensure_ascii=False, separators=(',', ':'))}

Rules:
- Every requirement gets a unique ID and a machine-readable condition.
- Use the bounded subjects in the schema: payload_capacity, operating_runtime,
  travel_speed, project_cost, input_voltage, power_consumption, size, mass,
  operating_environment, sensing_range, accuracy, safety_behavior, or
  functional_capability.
- Use value/unit fields, never hide quantitative constraints only in description.
- Put pass/fail details in verification_method and acceptance_criteria.
- Every required interaction gets a unique relationship id whose endpoint IDs
  reference the requirements it connects.
- Use minimum_quantity/minimum_count for repeated functions or relationships.
- allow_colocated is true only when one physical module may legitimately satisfy
  both endpoint requirements internally.
- Constraints describe limits; they are not substitute requirements.
- Do not choose exact parts and do not return an architecture wrapper unless the
  JSON model forces one. The backend can safely unwrap a legacy wrapper.
"""
    response_text = call_llm_json(
        system_prompt=planning_system_prompt,
        user_prompt=planning_user_prompt,
        temperature=0.0,
        max_tokens=ARCHITECTURE_PLANNING_MAX_TOKENS,
        purpose="planning",
    )
    parsed = parse_json_from_llm(response_text)
    contract, errors = normalize_model_contract(parsed, prompt)
    if errors:
        raise ValueError("Invalid model-authored architecture contract: " + " | ".join(errors))

    if ENABLE_MODEL_PLAN_CRITIC:
        contract = _criticize_model_contract(contract, prompt, context)

    contract["cache_hit"] = False
    contract["cache_key"] = cache_key
    contract["planner_version"] = MODEL_CONTRACT_PLANNER_VERSION
    if ENABLE_MODEL_CONTRACT_CACHE:
        save_cached_model_contract(MODEL_CONTRACT_CACHE_DIR, cache_key, contract)
    return contract


def _model_pattern_selection_is_configured():
    """Return whether the compact design-choice call can run.

    Missing cloud credentials are normal in tests and offline development. The
    deterministic selector is a first-class fallback, not an error path.
    """
    return bool(
        str(os.getenv("AZURE_OPENAI_BASE_URL") or "").strip()
        and str(os.getenv("AZURE_OPENAI_MODEL") or "").strip()
        and (
            str(os.getenv("AZURE_OPENAI_API_KEY") or "").strip()
            or env_bool("AZURE_OPENAI_USE_MANAGED_IDENTITY", False)
        )
    )


def plan_architecture_patterns(user_prompt, planning_context=None, recovery_context=None):
    """Select patterns only in the explicit experimental compiler mode.

    This function is retained for offline regression coverage, migration of
    historical compiler-owned architectures, and deterministic selection of
    approved subsystem patterns in ``reference_constrained`` mode.
    """
    compiler = _pattern_compiler_api()
    fallback = compiler.deterministic_pattern_selection(user_prompt, planning_context)
    current = (
        (recovery_context or {}).get("current_architecture")
        if isinstance(recovery_context, dict)
        else None
    )
    if isinstance(current, dict) and isinstance(current.get("compiler_contract"), dict):
        locked = compiler.normalize_pattern_selection(
            current.get("compiler_contract"), user_prompt, planning_context,
        )
        locked["compiler_source"] = "locked_compiler_contract"
        return locked

    if not ENABLE_MODEL_PATTERN_SELECTION or not _model_pattern_selection_is_configured():
        return fallback

    system_prompt, selection_prompt = compiler.pattern_selection_prompt(
        user_prompt, planning_context,
    )
    try:
        response_text = call_llm_json(
            system_prompt=system_prompt,
            user_prompt=selection_prompt,
            temperature=0.0,
            max_tokens=ARCHITECTURE_PATTERN_SELECTION_MAX_TOKENS,
            purpose="architecture_pattern_selection",
            json_schema=compiler.ARCHITECTURE_PATTERN_SELECTION_SCHEMA,
            reasoning_effort="low",
            max_retries=1,
        )
        parsed = parse_json_from_llm(response_text)
        return compiler.normalize_pattern_selection(parsed, user_prompt, planning_context)
    except Exception as selection_error:
        print(
            "ARCHITECTURE PATTERN SELECTION MODEL FAILED; USING DETERMINISTIC DEFAULTS:",
            repr(selection_error),
        )
        fallback.setdefault("selection_warnings", []).append(
            "The experimental model design-choice pass failed; Maverick used deterministic defaults."
        )
        return fallback


def compile_architecture_candidate_from_patterns(
    user_prompt,
    planning_context=None,
    recovery_context=None,
    reference_bundle=None,
):
    compiler = _pattern_compiler_api()
    selection = plan_architecture_patterns(
        user_prompt,
        planning_context=planning_context,
        recovery_context=recovery_context,
    )
    reference_bundle = reference_bundle if isinstance(reference_bundle, dict) else {}
    selected_references = [
        item for item in as_list(reference_bundle.get("references"))
        if isinstance(item, dict)
    ]
    selection["reference_ids"] = [
        item.get("reference_id") for item in selected_references
        if item.get("reference_id")
    ]
    selection["reference_topology_patterns"] = [
        deepcopy(pattern)
        for item in selected_references
        for pattern in as_list(item.get("topology_patterns"))
        if isinstance(pattern, dict)
    ]
    selection["reference_support_component_rules"] = [
        str(rule)
        for item in selected_references
        for rule in as_list(item.get("support_component_rules"))
        if str(rule or "").strip()
    ]
    selection["reference_safety_rules"] = [
        str(rule)
        for item in selected_references
        for rule in as_list(item.get("safety_rules"))
        if str(rule or "").strip()
    ]
    if not compiler.pattern_compiler_supports(user_prompt, selection):
        return None, selection
    candidate = compiler.compile_pattern_architecture(
        user_prompt,
        selection,
        planning_contract=planning_context,
    )
    architecture = candidate.get("architecture") or {}
    architecture["compiler_contract"] = deepcopy(selection)
    architecture["compiler_version"] = compiler.PATTERN_COMPILER_VERSION
    architecture["compiler_owned_topology"] = True
    architecture["synthesis_mode"] = architecture_synthesis_mode()
    architecture["topology_author"] = "deterministic_reference_pattern_compiler"
    architecture["architecture_authority_contract"] = (
        "Approved reference patterns constrain topology; deterministic compilation and validation own release readiness."
    )
    architecture["reference_topology_contracts"] = deepcopy(selection["reference_topology_patterns"])
    architecture["reference_support_component_rules"] = list(selection["reference_support_component_rules"])
    architecture["reference_safety_rules"] = list(selection["reference_safety_rules"])
    architecture.update(stamp_reference_provenance({}, reference_bundle))
    return candidate, selection


def _planning_authority_summary(planning_context, fallback=""):
    """Render a compact human-readable source of truth from the locked contract."""
    if not isinstance(planning_context, dict):
        return str(fallback or "").strip()
    lines = []
    for item in as_list(planning_context.get("explicit_requirements") or planning_context.get("requirements")):
        if not isinstance(item, dict):
            continue
        statement = str(item.get("statement") or item.get("description") or "").strip()
        if statement and statement not in lines:
            lines.append(statement)
    for label, key in (
        ("Constraint", "constraints"),
        ("Prohibition", "prohibitions"),
        ("Preference", "preferences"),
    ):
        for item in as_list(planning_context.get(key)):
            if not isinstance(item, dict):
                continue
            statement = str(item.get("statement") or item.get("description") or "").strip()
            if statement:
                lines.append(f"{label}: {statement}")
    if not lines:
        return str(fallback or planning_context.get("scope_summary") or "").strip()
    return "\n".join(f"- {line}" for line in lines[:80])


def _bounded_advisory_conversation(messages):
    """Keep useful chat context without granting it requirement authority."""
    records = []
    remaining = max(0, int(MAX_ARCHITECTURE_ADVISORY_CONTEXT_CHARS or 0))
    if remaining <= 0:
        return []
    for message in reversed(as_list(messages)[-10:]):
        if not isinstance(message, dict):
            continue
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        # Do not duplicate a serialized canonical revision inside advisory
        # context.  It is already supplied separately and content-addressed.
        if "Generate the architecture for this exact committed DesignIntentRevision" in content:
            continue
        clipped = content[-min(len(content), remaining):]
        records.append({
            "role": str(message.get("role") or "user"),
            "content": clipped,
        })
        remaining -= len(clipped)
        if remaining <= 0:
            break
    records.reverse()
    return records


def _compact_existing_infrastructure(architecture):
    """Return only stable inventory/relationship facts from an existing graph."""
    if not isinstance(architecture, dict):
        return {}
    compact = {
        "title": architecture.get("title"),
        "summary": architecture.get("summary"),
        "architecture_revision": architecture.get("architecture_revision"),
        "components": [
            {
                "id": item.get("id"),
                "label": item.get("label"),
                "type": item.get("type"),
                "role": item.get("role"),
                "part_id": item.get("part_id") or item.get("canonical_bom_item_id"),
                "quantity": item.get("quantity", 1),
                "interfaces": item.get("typed_interfaces") or item.get("interfaces") or [],
                "selected_status": item.get("selected_status"),
                "verification_status": item.get("verification_status"),
                "evidence_state": item.get("evidence_state"),
                "confidence": item.get("confidence"),
                "evidence_ids": item.get("evidence_ids") or [],
                "requirement_ids": item.get("requirement_ids") or [],
                "obligation_ids": item.get("obligation_ids") or [],
                "decision_ids": item.get("decision_ids") or [],
                "traceability_paths": item.get("traceability_paths") or [],
            }
            for item in as_list(architecture.get("components"))
            if isinstance(item, dict)
        ],
        "connections": [
            {
                "id": item.get("id"),
                "from": item.get("from"),
                "to": item.get("to"),
                "from_interface": item.get("from_interface"),
                "to_interface": item.get("to_interface"),
                "wire_kind": item.get("wire_kind") or item.get("classification"),
                "label": item.get("label"),
                "from_interface_id": item.get("from_interface_id"),
                "to_interface_id": item.get("to_interface_id"),
                "compatibility_status": item.get("compatibility_status"),
                "verification_status": item.get("verification_status"),
                "requirement_ids": item.get("requirement_ids") or [],
                "obligation_ids": item.get("obligation_ids") or [],
                "decision_ids": item.get("decision_ids") or [],
            }
            for item in as_list(architecture.get("connections"))
            if isinstance(item, dict)
        ],
        "materials": [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "exact_part": item.get("exact_part"),
                "quantity": item.get("quantity"),
                "selected_status": item.get("selected_status"),
                "verification_status": item.get("verification_status"),
                "evidence_state": item.get("evidence_state"),
                "evidence_ids": item.get("evidence_ids") or [],
                "requirement_ids": item.get("requirement_ids") or [],
                "obligation_ids": item.get("obligation_ids") or [],
                "decision_ids": item.get("decision_ids") or [],
            }
            for item in as_list(architecture.get("materials"))
            if isinstance(item, dict)
        ],
        "decisions": [
            {
                "id": item.get("id"),
                "summary": item.get("summary") or item.get("label"),
                "rationale": item.get("rationale") or item.get("reason"),
                "status": item.get("status"),
                "decision_slot_id": item.get("decision_slot_id"),
                "selected_option": item.get("selected_option"),
                "requirement_ids": item.get("requirement_ids") or item.get("satisfies_requirement_ids") or [],
                "obligation_ids": item.get("obligation_ids") or item.get("satisfies_obligation_ids") or [],
                "affected_ids": item.get("affected_ids") or item.get("component_ids") or [],
                "confidence": item.get("confidence"),
                "evidence_ids": item.get("evidence_ids") or [],
            }
            for item in as_list(architecture.get("decisions"))
            if isinstance(item, dict)
        ],
        "evidence": [
            {
                "id": item.get("id"),
                "claim": item.get("claim") or item.get("statement") or item.get("summary"),
                "status": item.get("status") or item.get("verification_status"),
                "source_type": item.get("source_type") or item.get("source"),
                "source_reference": item.get("source_reference") or item.get("url"),
                "related_ids": item.get("related_ids") or item.get("affected_ids") or [],
            }
            for item in as_list(architecture.get("evidence"))[:40]
            if isinstance(item, dict)
        ],
    }
    raw = json.dumps(compact, ensure_ascii=False, default=str, separators=(",", ":"))
    limit = max(0, int(MAX_EXISTING_INFRASTRUCTURE_CONTEXT_CHARS or 0))
    if limit and len(raw) > limit:
        # Preserve valid JSON and prioritize the physical inventory over prose.
        compact["connections"] = compact["connections"][:80]
        compact["components"] = compact["components"][:80]
        compact["materials"] = compact["materials"][:80]
        compact["decisions"] = compact["decisions"][:40]
        compact["evidence"] = compact["evidence"][:40]
        compact["context_truncated"] = True
    return compact


def build_architecture_prompt(
    messages,
    canvas,
    planning_context=None,
    *,
    advisory_messages=None,
    existing_architecture=None,
    evidence_context=None,
    reference_bundle=None,
    architecture_operation="new",
):
    """Build one compact, authority-safe reference-constrained prompt.

    The prior production prompt serialized the same design intent as a prose
    contract, a full JSON contract, and advisory chat while also including all
    domain contracts for every project.  Besides wasting tokens, that made
    generic examples compete with the actual request.  This builder includes
    the committed intent once and selects only relevant domain contracts.
    """
    fallback_request = prompt_latest_user_message(messages)
    latest_user_prompt = _planning_authority_summary(planning_context, fallback_request)
    canonical_intent = compact_design_intent(planning_context)
    advisory_context = _bounded_advisory_conversation(advisory_messages or messages)
    safe_canvas = safe_canvas_for_generation(advisory_messages or messages, canvas)
    infrastructure = _compact_existing_infrastructure(existing_architecture)
    evidence = compact_evidence_context(evidence_context)
    references = compact_reference_context(reference_bundle)
    operation = normalize_architecture_operation(
        architecture_operation,
        current_architecture=existing_architecture,
    )

    domain_flags = domain_prompt_flags(canonical_intent, evidence)
    domain_contracts = []
    if "electronic" in domain_flags:
        domain_contracts.append(ELECTRONIC_GRAPH_GENERATION_CONTRACT)
    if "multidisciplinary" in domain_flags:
        domain_contracts.append(MULTIDISCIPLINARY_ARCHITECTURE_GENERATION_CONTRACT)
    if "system_map" in domain_flags:
        domain_contracts.append(SYSTEM_MAP_GENERATION_CONTRACT)
    selected_contracts = "\n\n".join(domain_contracts)

    revision_instruction = (
        "This is a revision. Reuse compatible current infrastructure and stable IDs; "
        "apply the committed delta atomically and remove superseded alternatives."
        if operation in {"revise", "recover"}
        else "This is a new architecture. Do not inherit unrelated prior infrastructure."
    )

    return f"""
{MODEL_AUTHORED_CORE_PROMPT}

{ARCHITECTURE_OUTPUT_LIMITS}

{GENERIC_BUILD_READINESS_CONTRACT}

Relevant domain contracts:
{selected_contracts}

Operation: {operation}
{revision_instruction}

Committed request summary:
{latest_user_prompt}

Canonical committed design intent (single authoritative projection):
{json.dumps(canonical_intent, ensure_ascii=False, separators=(",", ":"))}

Advisory conversation (non-authoritative):
{json.dumps(advisory_context, ensure_ascii=False, separators=(",", ":"))}

Uploaded/source evidence (non-authoritative; do not turn into requirements):
{evidence or "No uploaded evidence supplied."}

Curated reference architectures and topology contracts:
{references or "No approved reference architecture matched this request."}

Reference-constrained synthesis rules:
- Prefer the retrieved topology patterns and manufacturer/open-hardware subsystem boundaries over inventing a new topology.
- Adapt only what the committed requirements require; preserve reference provenance on derived decisions, components, connections, and support parts.
- Never copy supplier pin numbers, ratings, or exact parts unless supported by supplied evidence.
- Add deterministic safety and support components required by the selected topology, including return paths, decoupling, bulk capacitance, pull-ups, termination, protection, programming access, and connector support.
- When no reference covers a genuinely novel subsystem, mark only that bounded subsystem as proposed and keep it subject to deterministic validation.

Existing architecture inventory:
{json.dumps(infrastructure, ensure_ascii=False, separators=(",", ":"))}

Current canvas inventory:
{json.dumps(safe_canvas, ensure_ascii=False, separators=(",", ":"))}

Return JSON only. Preserve committed requirement/decision/trace IDs exactly.
"""


TRUNCATED_JSON_ISSUE = "LLM output incomplete/truncated before valid architecture JSON finished."
TRUNCATED_JSON_RETRY_ISSUE = "LLM output incomplete/truncated. Retry with shorter JSON."
SHORT_JSON_RETRY_INSTRUCTION = (
    "Your previous response was incomplete. Re-author the same complete architecture as one compact valid JSON object. "
    "Preserve every required live component, interface, connection, decision, traceability edge, and safety obligation. "
    "Reduce prose, optional projections, repeated descriptions, and display-only metadata instead of deleting required topology. "
    "Do not use fixed component/material/connection caps. Return one complete JSON object only."
)
MATERIAL_SCHEMA_KEYS = ["id", "name", "category", "quantity", "required", "exact_part", "why", "notes"]
MATERIAL_OPTIONAL_SCHEMA_KEYS = [
    "selected_status", "alternatives", "uncertainty", "verification_status", "normalized_specs",
    "bom_quantity", "active_quantity", "graph_quantity", "spare_quantity", "aggregate_node",
    "quantity_role", "render_in_graph", "quantity_unit", "units_per_package",
    "requirement_ids",
    "units_per_set", "total_unit_quantity", "installed_quantity",
    "manufacturer", "mpn", "manufacturer_part_number", "model", "model_number", "part_number",
    "product", "product_name", "product_family", "package_variant", "orderable_variant",
    "implementation_level", "user_locked_identity", "display_description", "normalized_identity",
    "part_search_query", "selection_policy", "preferred_candidates", "selection_constraints",
    "hard_constraints", "soft_constraints", "required_proof", "proof_requirements",
    "taxonomy", "component_class", "component_requirement",
    "package", "lifecycle_status", "availability_status",
    "evidence", "evidence_ids", "evidence_state", "source", "source_url", "confidence",
    "traceability_paths", "obligation_ids", "decision_ids", "canonical_bom_item_id", "bom_item_id",
]
MATERIAL_ALLOWED_SCHEMA_KEYS = set(MATERIAL_SCHEMA_KEYS + MATERIAL_OPTIONAL_SCHEMA_KEYS)
COMPONENT_SCHEMA_KEYS = ["id", "label", "type", "layer", "role", "part_id", "voltage", "interfaces", "pins"]
COMPONENT_OPTIONAL_SCHEMA_KEYS = [
    "quantity", "description", "capabilities", "constraints", "assumptions", "uncertainty",
    "verification_status", "typed_interfaces", "selected_status", "normalized_specs", "layout_role",
    "anchor_priority", "power_stage_order", "render_in_graph", "bom_quantity", "active_quantity",
    "graph_quantity", "spare_quantity", "aggregate_node", "quantity_role",
    "requirement_ids", "requirement_quantities", "obligation_ids", "decision_ids",
    "evidence", "evidence_ids", "evidence_state", "confidence", "traceability_paths",
    "canonical_bom_item_id", "bom_item_id", "manufacturer", "mpn", "manufacturer_part_number",
    "model", "model_number", "part_number", "product", "product_name", "product_family",
    "package_variant", "orderable_variant", "implementation_level", "user_locked_identity",
    "display_description", "normalized_identity", "exact_part", "part_search_query",
    "selection_policy", "preferred_candidates", "selection_constraints", "hard_constraints",
    "soft_constraints", "required_proof", "proof_requirements", "taxonomy", "component_class",
    "component_requirement", "package",
    "channel_count", "host_component_id", "internal_subcomponent", "connection_scope",
    "software_only", "external_boundary", "electrical_role", "mechanical_role", "thermal_role",
    "self_contained_powered_module", "integrated_driver", "active_module",
]
COMPONENT_ALLOWED_SCHEMA_KEYS = set(COMPONENT_SCHEMA_KEYS + COMPONENT_OPTIONAL_SCHEMA_KEYS)
ARCHITECTURE_SCHEMA_LIST_FIELDS = [
    "materials",
    "components",
    "connections",
    "workflow_steps",
    "validation_requirements",
]
SCHEMA_INVALID_TOP_LEVEL_ISSUE = "Schema invalid: top-level architecture object is missing."
EXPECTED_ARCHITECTURE_SHAPE_ISSUE = (
    "Expected shape: { mode, message, questions, architecture: { materials, components, "
    "connections, workflow_steps, validation_requirements } }"
)
SCHEMA_FIX_INSTRUCTION = """
Your previous JSON was valid but used the wrong schema. Return one complete JSON object using exactly this top-level shape:
{
  "mode": "architecture",
  "message": "...",
  "questions": [],
  "architecture": {
    "title": "...",
    "summary": "...",
    "difficulty": "Beginner | Intermediate | Advanced",
    "estimated_build_time": "...",
    "assumptions": [],
    "materials": [],
    "components": [],
    "connections": [],
    "system_map": {"version":1,"nodes":[],"relationships":[]},
    "workflow_steps": [],
    "safety_notes": [],
    "next_steps": [],
    "validation_requirements": []
  }
}

Every material must include:
id, name, category, quantity, required, exact_part, why, notes.
Optional generic material fields are allowed when known:
selected_status, alternatives, uncertainty, verification_status.

Every component must include:
id, label, type, layer, role, part_id, voltage, interfaces, pins.
Optional generic component fields are allowed when known:
quantity, description, capabilities, constraints, assumptions, uncertainty, verification_status, typed_interfaces.

Return only valid JSON. No planning object. No alternate keys. No markdown.
""".strip()


def log_architecture_block_state(parsed_ok, parse_error=None, raw_response=None, issue_classification="unknown"):
    if raw_response is None:
        ended_cleanly = bool(parsed_ok)
    else:
        ended_cleanly = raw_response_ended_cleanly(raw_response)
    print(f"parsed_ok {str(bool(parsed_ok)).lower()}")
    print(f"parse_error {parse_error or ''}")
    print(f"raw_response_ended_cleanly {str(bool(ended_cleanly)).lower()}")
    print(f"issue_classification: {issue_classification}")


def architecture_incomplete_result(parse_error, raw_response, issue=TRUNCATED_JSON_RETRY_ISSUE):
    log_architecture_block_state(False, parse_error, raw_response, "truncated_json")
    public_issue = {
        "id": "architecture_json_truncated",
        "severity": "retryable_generation_failure",
        "category": "generation",
        "subject_type": "generation_response",
        "subject_id": "architecture",
        "message": issue,
        "blocking": False,
        "retryable": True,
    }
    return {
        "mode": "architecture",
        "message": issue,
        "questions": [],
        "failure_type": "retryable_generation_failure",
        "generation_failure_reason": "truncated_json",
        "design_status": "generation_error",
        "retryable": True,
        "buildable": False,
        "structural_blockers": [],
        "verification_items": [],
        "build_time_tests": [],
        "advisories": [],
        "informational": [],
        "informational_items": [],
        "retryable_generation_failures": [public_issue],
        "schema_failures": [],
        "internally_repairable_issues": [],
        "architecture": {
            "title": "Architecture Generation Incomplete",
            "summary": f"{TRUNCATED_JSON_ISSUE} {issue}",
            "difficulty": "Beginner",
            "estimated_build_time": "N/A",
            "assumptions": [],
            "materials": [],
            "components": [],
            "connections": [],
            "workflow_steps": [],
            "safety_notes": ["The model response ended before a complete architecture JSON object was available."],
            "next_steps": ["Retry with a shorter request or increase JSON_RETRY_MAX_TOKENS."],
            "validation_requirements": [],
            "validation_warnings": [],
            "compatibility_warnings": [],
            "design_status": "generation_error",
            "status_label": "Generation incomplete",
            "readiness_level": "Generation incomplete",
            "render_mode": "blocked",
            "blocked": True,
            "blocked_title": "Architecture JSON incomplete",
            "blockers": [],
            "can_autofix": True,
            "failure_type": "retryable_generation_failure",
            "generation_failure_reason": "truncated_json",
            "retryable": True,
            "buildable": False,
            "structural_blockers": [],
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
            "informational_items": [],
            "retryable_generation_failures": [public_issue],
            "schema_failures": [],
            "internally_repairable_issues": [],
            "parse_error": str(parse_error or ""),
            "raw_response_ended_cleanly": raw_response_ended_cleanly(raw_response),
        },
    }


def architecture_result_has_substantial_graph(result):
    architecture = (result or {}).get("architecture") or {}
    components = as_list(architecture.get("components"))
    connections = as_list(architecture.get("connections"))
    return bool(components) and (len(components) == 1 or bool(connections))


def architecture_result_is_fundamentally_incomplete(result):
    """Return True only when there is no inspectable operating graph.

    Candidate-quality score and blocker count are intentionally excluded. A
    zero-score candidate may still be a useful working architecture whose
    blockers must stay visible while the agent continues repair.
    """
    architecture = (result or {}).get("architecture") or {}
    components = as_list(architecture.get("components"))
    connections = as_list(architecture.get("connections"))
    return not components or (len(components) > 1 and not connections)


def should_run_quality_generation_retry(
    result, *, recommended, attempts, synthesis_mode=None,
):
    """Run a bounded replacement whenever the candidate is not releasable.

    A working graph may still stream to the workspace, but it is not an excuse
    to skip replacement.  Deterministic closure runs first; when the quality
    gate requests regeneration Maverick must try another reference/topology
    candidate instead of treating a substantial blocker-bearing graph as the
    final product contract.
    """
    if not recommended or int(attempts or 0) <= 0:
        return False
    return True


def architecture_quality_incomplete_result(quality_report, selected_result=None):
    failures = [
        item for item in as_list((quality_report or {}).get("failures"))
        if isinstance(item, dict)
    ]
    messages = [str(item.get("message") or item.get("code") or "") for item in failures]
    messages = [value for value in messages if value]
    summary = " ".join(messages[:3]) or "The generated candidate did not satisfy Maverick's architecture-completeness contract."
    public_issue = {
        "id": "architecture_candidate_incomplete",
        "severity": "retryable_generation_failure",
        "category": "generation_quality",
        "subject_type": "generation_response",
        "subject_id": "architecture",
        "message": summary,
        "blocking": False,
        "retryable": True,
        "evidence": {
            "quality_score": (quality_report or {}).get("score"),
            "failure_codes": [item.get("code") for item in failures],
        },
    }
    if architecture_result_has_substantial_graph(selected_result):
        # Defense in depth: never replace a useful generated architecture with
        # an empty error shell. Preserve the graph, block build release, and
        # let the deterministic audit/repair surfaces resolve the actual issue.
        preserved = deepcopy(selected_result)
        architecture = preserved.setdefault("architecture", {})
        existing = [
            item for item in as_list(architecture.get("structural_blockers"))
            if isinstance(item, dict)
        ]
        if not any(item.get("id") == public_issue["id"] for item in existing):
            existing.append({**public_issue, "blocking": True, "severity": "structural_blocker"})
        architecture.update({
            "candidate_quality": quality_report or {},
            "structural_blockers": existing,
            "retryable_generation_failures": [],
        })
        preserved.update({
            "failure_type": "",
            "generation_failure_reason": "",
            "retryable": True,
            "candidate_quality": quality_report or {},
            "structural_blockers": existing,
            "retryable_generation_failures": [],
        })
        # A quality-held graph is an inspectable candidate, never an active
        # architecture. Use the same contract as the normal generation path so
        # no helper can revive the legacy ``needs_structural_fix`` release.
        return apply_candidate_release_contract(
            preserved,
            generation_attempts=[{
                "tier": "quality_gate",
                "status": "blocked",
                "reason": summary,
                "after_blockers": len(existing),
            }],
        )
    return {
        "mode": "architecture",
        "message": "Maverick could not produce a complete architecture after its automatic quality retry. Please regenerate or add one design constraint.",
        "questions": [],
        "failure_type": "retryable_generation_failure",
        "generation_failure_reason": "candidate_incomplete",
        "design_status": "generation_error",
        "retryable": True,
        "buildable": False,
        "structural_blockers": [],
        "verification_items": [],
        "build_time_tests": [],
        "advisories": [],
        "informational": [],
        "informational_items": [],
        "retryable_generation_failures": [public_issue],
        "schema_failures": [],
        "internally_repairable_issues": [],
        "candidate_quality": quality_report or {},
        "architecture": {
            "title": "Architecture Candidate Incomplete",
            "summary": summary,
            "difficulty": "N/A",
            "estimated_build_time": "N/A",
            "assumptions": [],
            "materials": [],
            "components": [],
            "connections": [],
            "workflow_steps": [],
            "safety_notes": ["No incomplete or ground-only candidate was released as a build architecture."],
            "next_steps": ["Regenerate once or add a scope constraint such as size, power source, or intended environment."],
            "validation_requirements": [],
            "validation_warnings": [],
            "compatibility_warnings": [],
            "design_status": "generation_error",
            "status_label": "Generation incomplete",
            "readiness_level": "Generation incomplete",
            "render_mode": "blocked",
            "blocked": True,
            "blocked_title": "Architecture candidate incomplete",
            "blockers": [],
            "can_autofix": True,
            "failure_type": "retryable_generation_failure",
            "generation_failure_reason": "candidate_incomplete",
            "retryable": True,
            "buildable": False,
            "structural_blockers": [],
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
            "informational_items": [],
            "retryable_generation_failures": [public_issue],
            "schema_failures": [],
            "internally_repairable_issues": [],
            "candidate_quality": quality_report or {},
        },
    }


def build_truncated_json_retry_prompt(
    messages,
    canvas,
    planning_context=None,
    *,
    authoritative_prompt=None,
):
    latest_user_prompt = prompt_latest_user_message(messages)
    safe_canvas = safe_canvas_for_generation(messages, canvas)
    if authoritative_prompt:
        return f"""
Return ONLY one valid JSON object. No markdown, comments, or prose outside JSON.

{SHORT_JSON_RETRY_INSTRUCTION}

The exact authority-safe generation prompt is repeated below. Follow it without
changing scope, dropping revision continuity, or promoting evidence into user
requirements:

{authoritative_prompt}
"""
    return f"""
Return ONLY valid JSON. No markdown. No comments. No text outside JSON.

{SHORT_JSON_RETRY_INSTRUCTION}

Latest user request, source of truth:
{latest_user_prompt}

Current canvas context:
{json.dumps(safe_canvas, separators=(",", ":"))}

Planning pass context, if any:
{json.dumps(planning_context or {}, separators=(",", ":"))}

Required top-level shape:
{{"mode":"architecture","message":"string","questions":[],"architecture":{{"title":"string","summary":"string","difficulty":"Beginner | Intermediate | Advanced","estimated_build_time":"string","assumptions":[],"materials":[],"components":[],"connections":[],"system_map":{"version":1,"nodes":[],"relationships":[]},"workflow_steps":[],"safety_notes":[],"next_steps":[],"validation_requirements":[]}}}}

Every material MUST include at least: id, name, category, quantity, required, exact_part, why, notes.
Every component MUST include at least: id, label, type, layer, role, part_id, voltage, interfaces, pins.
Components may include typed_interfaces, capabilities, constraints, assumptions, uncertainty, and verification_status when known.
Do not use alternate keys like component.name or component.category.
Do not use fixed material/component/connection caps. Preserve every required live topology element. Compress prose and omit optional display projections first.
Keep tools and optional accessories out of the graph unless the user asked for tools.
Do not add optional subsystems, sensors, payloads, storage, indicators, or tools unless requested or necessary for the requested function.
"""


def schema_issues_with_expected_shape(issues):
    cleaned = [str(issue) for issue in as_list(issues) if str(issue or "").strip()]
    if cleaned and EXPECTED_ARCHITECTURE_SHAPE_ISSUE not in cleaned:
        cleaned.append(EXPECTED_ARCHITECTURE_SHAPE_ISSUE)
    return list(dict.fromkeys(cleaned))


def looks_like_bare_architecture_object(parsed):
    if not isinstance(parsed, dict) or isinstance(parsed.get("architecture"), dict):
        return False
    return all(isinstance(parsed.get(key), list) for key in ["materials", "components", "connections", "workflow_steps"])


def salvage_architecture_envelope(parsed):
    if not looks_like_bare_architecture_object(parsed):
        return parsed
    message = parsed.get("summary") or parsed.get("title") or "I created a hardware architecture."
    return {
        "mode": "architecture",
        "message": str(message),
        "questions": [],
        "architecture": parsed,
    }




def schema_nonempty_string(value):
    return isinstance(value, str) and bool(value.strip())


def pop_blank_schema_values(item):
    values = []
    for key in list(item.keys()):
        if isinstance(key, str) and not key.strip():
            value = item.pop(key)
            if schema_nonempty_string(value):
                values.append(value.strip())
    return values


def schema_text_kind(*values):
    return component_kind({
        "id": "",
        "label": " ".join(str(value or "") for value in values),
        "type": "",
        "layer": "",
        "role": " ".join(str(value or "") for value in values),
        "part_id": "",
        "voltage": "",
        "interfaces": [],
        "pins": [],
    })


def schema_text_is_mechanical_load(text):
    return has_any(str(text or "").lower(), [
        "propeller", "prop ", "props", "blade", "wheel", "gear", "pulley",
        "belt", "chain", "linkage", "shaft load", "mechanical load", "load",
    ])


def normalize_material_category_schema(category, material):
    raw = str(category or "").strip()
    raw_key = raw.lower().replace("-", " ").replace("_", " ")
    text = text_blob(
        material.get("id"),
        material.get("name"),
        material.get("exact_part"),
        material.get("why"),
        material.get("notes"),
    )

    if "flight controller" in raw_key or raw_key in {"controller module", "control module"}:
        return "Controller"
    if "motor driver" in raw_key or raw_key in {"driver module", "controller and driver"}:
        return "Driver"
    if raw_key in {"power connector", "battery connector", "signal connector"}:
        return "Connector"
    if raw_key == "power":
        return "Power Source"
    if raw_key == "protection":
        if has_any(text, ["fuse", "breaker", "switch", "bms", "protection", "distribution", "pdb", "terminal"]):
            return "Power Distribution"
        return "Support"
    if raw_key == "electronics":
        inferred = schema_text_kind(text)
        return canonical_type_for_kind(inferred) if inferred != "other" else "Other"
    if raw_key in {"motor", "motors"}:
        return "Actuator"
    if raw_key == "mechanical":
        return "Mechanical Load" if schema_text_is_mechanical_load(text) else "Mechanical Structure"
    if raw_key in {"accessory", "accessories"}:
        return "Mechanical Load" if schema_text_is_mechanical_load(text) else "Support"

    explicit_kind = explicit_kind_from_category(raw)
    if explicit_kind:
        return canonical_type_for_kind(explicit_kind)

    return raw or "Other"


def normalize_component_type_schema(type_value, component):
    raw = str(type_value or "").strip()
    raw_key = raw.lower().replace("-", " ").replace("_", " ")
    text = text_blob(
        component.get("id"),
        component.get("label"),
        component.get("name"),
        component.get("role"),
        component.get("part_id"),
        component.get("voltage"),
        " ".join(str(item) for item in as_list(component.get("interfaces"))),
    )

    synonym_kind = {
        "controller": "controller",
        "power": "power_source",
        "power source": "power_source",
        "driver": "driver",
        "sensor": "sensor",
        "display": "display",
    }.get(raw_key)
    if synonym_kind:
        return canonical_type_for_kind(synonym_kind)

    if raw_key == "mechanical":
        return "Mechanical Load" if schema_text_is_mechanical_load(text) else "Mechanical Structure"
    if raw_key == "main":
        if has_any(text, ["process", "processing", "control", "controller", "mcu", "microcontroller", "flight controller", "autopilot"]):
            return "Controller"
        inferred = schema_text_kind(text)
        return canonical_type_for_kind(inferred) if inferred != "other" else "Other"
    if raw_key == "peripheral":
        inferred = schema_text_kind(text)
        return canonical_type_for_kind(inferred) if inferred != "other" else "Other"
    if raw_key in {"accessory", "accessories"}:
        return "Mechanical Load" if schema_text_is_mechanical_load(text) else "Support"

    explicit_kind = explicit_kind_from_category(raw)
    if explicit_kind:
        return canonical_type_for_kind(explicit_kind)

    inferred = schema_text_kind(text)
    return canonical_type_for_kind(inferred) if inferred != "other" else (raw or "Other")


def normalize_component_layer_schema(layer_value, component):
    raw = str(layer_value or "").strip()
    raw_key = raw.lower().replace("-", " ").replace("_", " ")
    normalized_type = component.get("type") or "Other"

    if raw_key in {"logic", "control", "processing", "processor"}:
        return "compute"
    if raw_key == "power":
        return "power"
    if raw_key == "output":
        return "display" if str(normalized_type).lower() == "display" else "actuator"
    if raw_key == "mechanical":
        return "mechanical"
    if raw_key in {"compute", "sensor", "actuator", "display", "communication"}:
        return raw_key

    explicit_kind = explicit_kind_from_category(normalized_type)
    if explicit_kind:
        return canonical_layer_for_kind(explicit_kind)

    inferred = schema_text_kind(component.get("label"), component.get("role"), normalized_type)
    return canonical_layer_for_kind(inferred) if inferred != "other" else (raw or "other")


def salvage_material_schema(material):
    if not isinstance(material, dict):
        return material

    material = salvage_legacy_material_evidence(material)

    blank_values = pop_blank_schema_values(material)
    if not schema_nonempty_string(material.get("name")):
        for value in blank_values:
            material["name"] = value
            break

    quantity = material.get("quantity")
    if isinstance(quantity, str) and re.fullmatch(r"\s*\d+\s*", quantity):
        material["quantity"] = int(quantity.strip())

    material["category"] = normalize_material_category_schema(material.get("category"), material)

    if "required" not in material:
        material["required"] = True
    elif isinstance(material.get("required"), str):
        required_text = material["required"].strip().lower()
        if required_text in {"true", "yes", "1"}:
            material["required"] = True
        elif required_text in {"false", "no", "0"}:
            material["required"] = False

    role_value = material.pop("role", "")
    description_value = material.pop("description", "")

    if "exact_part" not in material and schema_nonempty_string(material.get("name")):
        material["exact_part"] = material["name"]
    if "why" not in material:
        material["why"] = role_value or description_value or material.get("name") or ""
    if "notes" not in material:
        material["notes"] = ""

    extra_notes = []
    for detail_key in ["voltage", "current", "power", "rating", "ratings"]:
        if detail_key in material:
            detail_value = material.pop(detail_key)
            if str(detail_value or "").strip():
                extra_notes.append(f"{detail_key}: {detail_value}")
    if extra_notes:
        material["notes"] = " ".join(str(part).strip() for part in [material.get("notes"), *extra_notes] if str(part or "").strip())

    return material


def salvage_component_schema(component):
    if not isinstance(component, dict):
        return component

    pop_blank_schema_values(component)

    if "label" not in component and schema_nonempty_string(component.get("name")):
        component["label"] = component.get("name")
    if "type" not in component and schema_nonempty_string(component.get("category")):
        component["type"] = component.get("category")

    component["type"] = normalize_component_type_schema(component.get("type"), component)
    component["layer"] = normalize_component_layer_schema(component.get("layer"), component)

    if "role" not in component:
        component["role"] = component.get("label") or component.get("name") or ""
    if "part_id" not in component and component.get("id"):
        component["part_id"] = component.get("id")
    if "voltage" not in component:
        component["voltage"] = ""
    if "interfaces" not in component or component.get("interfaces") is None:
        component["interfaces"] = []
    elif not isinstance(component.get("interfaces"), list):
        component["interfaces"] = [str(component.get("interfaces"))]
    if "pins" not in component or component.get("pins") is None:
        component["pins"] = []
    elif not isinstance(component.get("pins"), list):
        component["pins"] = [str(component.get("pins"))]

    for alternate_key in ["name", "category"]:
        if alternate_key in component:
            component.pop(alternate_key, None)

    return component


def short_schema_title(value, fallback="Step"):
    text = re.sub(r"\s+", " ", str(value or "").strip())
    if not text:
        return fallback
    first_sentence = re.split(r"[.;:\n]", text, maxsplit=1)[0].strip()
    return (first_sentence or text)[:80].strip() or fallback


def salvage_workflow_steps_schema(workflow_steps):
    if isinstance(workflow_steps, str):
        workflow_steps = [workflow_steps]
    if not isinstance(workflow_steps, list):
        return workflow_steps

    salvaged = []
    for index, step in enumerate(workflow_steps):
        if isinstance(step, str):
            title = short_schema_title(step, f"Step {index + 1}")
            salvaged.append({
                "order": index + 1,
                "title": title,
                "goal": step,
                "description": step,
                "component_ids": [],
                "material_ids": [],
                "connections_to_make": [],
                "test": "Verify this step is complete before continuing.",
            })
        else:
            salvaged.append(step)
    return salvaged


def salvage_validation_requirements_schema(validation_requirements):
    if isinstance(validation_requirements, str):
        validation_requirements = [validation_requirements]
    if not isinstance(validation_requirements, list):
        return validation_requirements

    salvaged = []
    for requirement in validation_requirements:
        if isinstance(requirement, str):
            title = short_schema_title(requirement, "validation_requirement")
            salvaged.append({
                "id": clean_id(title, "validation_requirement"),
                "requirement": requirement,
                "status": "needs_datasheet",
                "reason": "Converted from model-provided validation text; requires verification.",
                "related_material_ids": [],
                "related_component_ids": [],
            })
        else:
            salvaged.append(requirement)
    return salvaged


def salvage_architecture_schema(parsed):
    parsed = salvage_architecture_envelope(parsed)
    if not isinstance(parsed, dict):
        return parsed
    architecture = parsed.get("architecture")
    if not isinstance(architecture, dict):
        return parsed

    if isinstance(architecture.get("materials"), list):
        architecture["materials"] = [salvage_material_schema(material) for material in architecture.get("materials", [])]
    if isinstance(architecture.get("components"), list):
        architecture["components"] = [salvage_component_schema(component) for component in architecture.get("components", [])]

    if "workflow_steps" in architecture:
        architecture["workflow_steps"] = salvage_workflow_steps_schema(architecture.get("workflow_steps"))
    if "validation_requirements" in architecture:
        architecture["validation_requirements"] = salvage_validation_requirements_schema(architecture.get("validation_requirements"))

    return parsed

def architecture_schema_invalid_result(schema_issues, parse_error="", raw_response=None):
    issues = schema_issues_with_expected_shape(schema_issues or [SCHEMA_INVALID_TOP_LEVEL_ISSUE])
    public_issues = [
        {
            "id": clean_id(f"schema_failure_{index + 1}", "schema_failure"),
            "severity": "schema_failure",
            "category": "schema",
            "subject_type": "generation_response",
            "subject_id": "architecture",
            "message": issue,
            "blocking": False,
            "retryable": True,
        }
        for index, issue in enumerate(issues)
    ]
    log_architecture_block_state(True, parse_error, raw_response, "schema_invalid")
    result = {
        "mode": "architecture",
        "message": "Schema invalid: architecture JSON used the wrong shape.",
        "questions": [],
        "design_status": "schema_error",
        "failure_type": "schema_invalid",
        "retryable": True,
        "buildable": False,
        "structural_blockers": [],
        "verification_items": [],
        "build_time_tests": [],
        "advisories": [],
        "informational": [],
        "informational_items": [],
        "retryable_generation_failures": [],
        "schema_failures": public_issues,
        "internally_repairable_issues": [],
        "architecture": {
            "title": "Architecture Schema Invalid",
            "summary": "The model returned valid JSON, but it did not match the architecture response schema.",
            "difficulty": "Beginner",
            "estimated_build_time": "N/A",
            "assumptions": [],
            "materials": [],
            "components": [],
            "connections": [],
            "workflow_steps": [],
            "safety_notes": [],
            "next_steps": ["Retry with the architecture schema-fix prompt."],
            "validation_requirements": [],
            "validation_warnings": [],
            "compatibility_warnings": [],
            "design_status": "schema_error",
            "status_label": "Schema invalid",
            "readiness_level": "Schema invalid",
            "render_mode": "blocked",
            "blocked": True,
            "blocked_title": "Architecture schema invalid",
            "blockers": [],
            "can_autofix": True,
            "failure_type": "schema_invalid",
            "retryable": True,
            "buildable": False,
            "structural_blockers": [],
            "verification_items": [],
            "build_time_tests": [],
            "advisories": [],
            "informational": [],
            "informational_items": [],
            "retryable_generation_failures": [],
            "schema_failures": public_issues,
            "internally_repairable_issues": [],
            "parse_error": str(parse_error or ""),
            "raw_response_ended_cleanly": raw_response_ended_cleanly(raw_response) if raw_response is not None else True,
        },
    }
    return result


def build_schema_fix_retry_prompt(parsed, messages, canvas, schema_issues):
    latest_user_prompt = prompt_latest_user_message(messages)
    safe_canvas = safe_canvas_for_generation(messages, canvas)
    return f"""
Return ONLY valid JSON. No markdown. No comments. No text outside JSON.

{SCHEMA_FIX_INSTRUCTION}

Local output compactness rules:
- No fixed max component count.
- Include all functionally necessary components.
- Do not merge distinct active modules into generic group nodes.
- Aggregate only truly identical repeated components using quantity > 1.
- Keep support parts/tools/passives in materials unless they are central live graph blocks.
- Required inline/across-net protection or filtering passives are central live graph blocks and must have components plus terminal-level connections.
- Use 6-12 workflow_steps when project complexity warrants it; max 12 workflow steps, and never exceed 12.
- Max 4 validation_requirements.
- Keep descriptions short.
- Keep tools and optional accessories out of the graph unless the user asked for tools.
- Do not add optional subsystems, sensors, payloads, storage, indicators, or tools unless requested or necessary for the requested function.

Schema issues to fix:
{json.dumps(schema_issues_with_expected_shape(schema_issues), indent=2)}

Latest user request, source of truth:
{latest_user_prompt}

Current canvas context:
{json.dumps(safe_canvas, separators=(",", ":"))}

Previous valid JSON with wrong schema:
{json.dumps(parsed, ensure_ascii=False, separators=(',', ':'))[:MAX_SCHEMA_RETRY_PREVIOUS_JSON_CHARS]}
"""


def retry_architecture_schema_once(parsed, messages, canvas, schema_issues):
    retry_prompt = build_schema_fix_retry_prompt(parsed, messages, canvas, schema_issues)
    retry_text = call_llm_json(
        retry_prompt,
        temperature=0.02,
        max_tokens=ARCHITECTURE_JSON_RETRY_MAX_TOKENS,
        purpose="schema_retry",
        validate_json=False,
    )
    retry_parsed = parse_json_from_llm(retry_text)
    return salvage_architecture_schema(retry_parsed), retry_text

def validate_raw_architecture_schema(parsed):
    parsed = salvage_architecture_schema(parsed)
    parsed = strip_unsupported_schema_keys(parsed)
    issues = []
    if not isinstance(parsed, dict):
        return schema_issues_with_expected_shape(["Schema invalid: LLM output was not a JSON object."])
    architecture = parsed.get("architecture")
    if not isinstance(architecture, dict):
        return schema_issues_with_expected_shape([SCHEMA_INVALID_TOP_LEVEL_ISSUE])

    for field in ARCHITECTURE_SCHEMA_LIST_FIELDS:
        if not isinstance(architecture.get(field), list):
            issues.append(f"Schema invalid: architecture.{field} must be a list.")

    materials = architecture.get("materials") if isinstance(architecture.get("materials"), list) else []
    for index, material in enumerate(materials):
        if not isinstance(material, dict):
            issues.append(f"Schema invalid: material {index + 1} is not an object.")
            continue
        missing = [key for key in MATERIAL_SCHEMA_KEYS if key not in material]
        label = material.get("id") or material.get("name") or f"material {index + 1}"
        if missing:
            issues.append(f"Schema invalid: material {label} missing required schema fields: {', '.join(missing)}.")

    components = architecture.get("components") if isinstance(architecture.get("components"), list) else []
    for index, component in enumerate(components):
        if not isinstance(component, dict):
            issues.append(f"Schema invalid: component {index + 1} is not an object.")
            continue
        missing = [key for key in COMPONENT_SCHEMA_KEYS if key not in component]
        label = component.get("id") or component.get("label") or component.get("name") or f"component {index + 1}"
        if missing:
            issues.append(f"Schema invalid: component {label} missing required schema fields: {', '.join(missing)}.")

    return schema_issues_with_expected_shape(issues)


def parse_architecture_json_or_retry(
    response_text,
    messages,
    canvas,
    planning_context=None,
    *,
    retry_base_prompt=None,
):
    try:
        return parse_json_from_llm(response_text)
    except Exception as first_error:
        if not looks_like_truncated_json(response_text):
            raise

        log_architecture_block_state(False, first_error, response_text, "truncated_json")
        retry_prompt = build_truncated_json_retry_prompt(
            messages,
            canvas,
            planning_context,
            authoritative_prompt=retry_base_prompt,
        )
        retry_text = call_llm_json(
            retry_prompt,
            temperature=0.05,
            max_tokens=ARCHITECTURE_JSON_RETRY_MAX_TOKENS,
            purpose="architecture_generation_retry",
            validate_json=False,
        )
        try:
            return parse_json_from_llm(retry_text)
        except Exception as retry_error:
            if looks_like_truncated_json(retry_text) or not raw_response_ended_cleanly(retry_text):
                raise RuntimeError(TRUNCATED_JSON_RETRY_ISSUE) from retry_error
            raise


def repair_architecture_json(bad_json_text, error_message):
    repair_prompt = f"""
You returned invalid JSON.

Parser error:
{error_message}

Fix it into ONE complete valid JSON object that matches the required architecture schema.
Do not add markdown.
Do not explain anything.
Do not include text outside JSON.
Close all strings, arrays, and objects.

Invalid JSON:
{bad_json_text[:12000]}
"""

    fixed_text = call_llm_json(repair_prompt, temperature=0, max_tokens=ARCHITECTURE_REPAIR_MAX_TOKENS, purpose="repair")
    return parse_json_from_llm(fixed_text)



def validation_issues_require_full_rebuild(issues):
    trigger_text = text_blob(*as_list(issues))
    return has_any(trigger_text, [
        "requested interface missing",
        "input/source component missing",
        "input/interface path missing",
        "functional input/source missing",
        "functional signal path missing",
        "functional input path incomplete",
        "external interface connector path missing",
        "output/load path incomplete",
        "prompt intent mismatch",
        "stale",
    ])

TRULY_BLOCKING_TERMS = [
    "model quality guard",
    "4s 5v",
    "incompatible battery",
    "contradictory",
    "impossible",
    "voltage mismatch",
    "current mismatch",
    "interface compatibility incompatible",
    "compatibility failed",
    "unsafe",
    "fake part",
    "wrong part",
    "bec/regulator",
    "bec used as esc",
    "transmitter",
    "flight controller",
    "battery holder",
    "support part used as active path",
    "mechanical structure connection error",
    "external tool placement error",
    "tool placement error",
]

NEEDS_EXTERNAL_LOOKUP_TERMS = [
    "needs_datasheet",
    "needs datasheet",
    "missing datasheet",
    "datasheet",
    "spec verification",
    "not verified",
    "unknown rating",
    "missing critical ratings",
    "current draw unknown",
    "manufacturer rating",
    "external lookup",
    "validation requirement not satisfied",
    "exact pad name",
    "exact pad names",
    "bec current",
    "bec current rating",
    "vtx voltage range",
    "vtx input voltage",
    "vtx supply voltage",
]

NEEDS_USER_CLARIFICATION_TERMS = [
    "open design question unanswered",
    "unresolved bom choice",
    "mutually exclusive",
    "choose one",
    "selected architecture depends on unresolved bom item",
]

INTERNALLY_REPAIRABLE_TERMS = [
    "connection references missing component",
    "connection references missing component and was dropped",
    "architecture must include connections",
    "important component is isolated",
    "requested output/load is isolated",
    "output/load path incomplete",
    "connection modeling error",
    "workflow step",
    "workflow steps",
    "component_ids",
    "material_ids",
    "connections_to_make",
    "quantity artifact",
    "duplicate",
    "graph cardinality",
    "interface endpoint missing",
    "connection kind invalid",
    "connection kind unknown",
    "self-connection",
    "same component",
    "component/bom link missing",
    "bom item naming error",
    "bom rationale missing",
    "vague bom item",
    "vague visual component",
    "quantity mismatch",
    "validation requirements missing",
    "load driver path missing",
    "control path missing",
    "driver power path missing",
    "sensor data path missing",
    "functional signal path missing",
    "functional input/source missing",
    "requested interface missing",
]

REPAIRABLE_BY_LLM_TERMS = INTERNALLY_REPAIRABLE_TERMS
UNREPAIRABLE_REVIEW_TERMS = TRULY_BLOCKING_TERMS + NEEDS_EXTERNAL_LOOKUP_TERMS + NEEDS_USER_CLARIFICATION_TERMS


def issue_requires_lookup_or_user_review(issue):
    issue_text = str(issue or "").lower()
    return (
        issue_needs_external_lookup(issue_text)
        or issue_needs_user_clarification(issue_text)
        or issue_truly_blocking(issue_text)
    ) and not issue_internally_repairable(issue_text)


def issue_repairable_by_llm(issue):
    return issue_internally_repairable(issue)


def issue_needs_external_lookup(issue):
    return has_any(str(issue or "").lower(), NEEDS_EXTERNAL_LOOKUP_TERMS)


def issue_needs_user_clarification(issue):
    return has_any(str(issue or "").lower(), NEEDS_USER_CLARIFICATION_TERMS)


def issue_truly_blocking(issue):
    issue_text = str(issue or "").lower()
    # A model-quality contradiction is structural even if its explanatory
    # wording also says "without verification".  The LLM cannot downgrade an
    # impossible identity (for example a regulator used as a motor driver) by
    # adding review language.
    if "model quality guard" in issue_text and has_any(issue_text, TRULY_BLOCKING_TERMS):
        return True
    if is_soft_endpoint_uncertainty(issue_text) or issue_is_verification_only(issue_text) or is_review_only_issue(issue_text):
        return False
    return has_any(issue_text, TRULY_BLOCKING_TERMS)


def issue_internally_repairable(issue):
    if isinstance(issue, dict):
        repairability = route_repair_strategy(issue)
        if repairability in {"deterministic", "constrained_llm"}:
            # The authoritative validator has already classified this as a
            # bounded topology repair. Route it through generation repair even
            # though the finding is build-blocking until that repair succeeds.
            return True
    issue_text = str(issue or "").lower()
    if issue_truly_blocking(issue_text):
        return False
    if issue_needs_external_lookup(issue_text) and not has_any(issue_text, ["interface endpoint", "connection", "workflow", "graph"]):
        return False
    if issue_needs_user_clarification(issue_text):
        return False
    return has_any(issue_text, INTERNALLY_REPAIRABLE_TERMS)


def issue_classification_label(issues):
    issue_text = text_blob(*as_list(issues))
    if has_any(issue_text, ["llm output incomplete/truncated"]):
        return "truncated_json"
    if has_any(issue_text, ["schema invalid", "required schema fields", "unsupported keys"]):
        return "schema_invalid"
    if any(issue_repairable_by_llm(issue) for issue in as_list(issues)):
        return "repairable_graph_cleanup"
    if any(issue_needs_user_clarification(issue) for issue in as_list(issues)):
        return "needs_user_clarification"
    if any(issue_needs_external_lookup(issue) for issue in as_list(issues)):
        return "needs_lookup"
    if any(issue_truly_blocking(issue) for issue in as_list(issues)):
        return "unsafe_hardware"
    return "none" if not as_list(issues) else "unsafe_hardware"


def _dedupe_issue_values(values):
    """Deduplicate mixed legacy strings and structured issue dictionaries."""
    output = []
    seen = set()
    for value in as_list(values):
        if isinstance(value, dict):
            key = (
                "dict",
                str(value.get("rule_id") or value.get("code") or value.get("id") or ""),
                str(value.get("subject_id") or value.get("component_id") or ""),
                str(value.get("message") or value.get("description") or ""),
                json.dumps(value, sort_keys=True, default=str),
            )
        else:
            key = ("scalar", str(value))
        if key in seen:
            continue
        seen.add(key)
        output.append(value)
    return output


def classify_architecture_issues(issues):
    classification = issue_classification_label(issues)

    if classification in {"schema_invalid", "truncated_json"}:
        return {
            "internally_repairable": [],
            "needs_external_lookup": [],
            "needs_user_clarification": [],
            "truly_blocking": [],
            "repairable_by_llm": [],
            # Generation/schema failures are retryable transport failures, not
            # hardware review blockers.
            "blocked_needs_lookup_or_user_review": [],
            "issue_classification": classification,
        }

    routed = partition_findings_by_strategy(_dedupe_issue_values(issues))
    internally_repairable = []
    needs_external_lookup = []
    needs_user_clarification = []
    truly_blocking = []
    review_only = []

    for issue in _dedupe_issue_values(issues):
        # Route by repairability/evidence source first.  Whether a legacy
        # message currently blocks rendering must not hide a deterministic
        # graph repair from the constrained repair pass.
        if issue_internally_repairable(issue):
            internally_repairable.append(issue)
        elif issue_needs_user_clarification(issue):
            needs_user_clarification.append(issue)
        elif issue_needs_external_lookup(issue):
            needs_external_lookup.append(issue)
        elif issue_truly_blocking(issue) or issue_blocks_buildability(issue):
            truly_blocking.append(issue)
        else:
            review_only.append(issue)

    # Repairable graph issues are sent to the one bounded repair pass.  Only
    # unresolved facts, user decisions, and genuine contradictions remain in
    # the review-blocked group.
    blocked = _dedupe_issue_values(needs_external_lookup + needs_user_clarification + truly_blocking)

    constrained_patch_issues = [
        issue
        for issue in internally_repairable
        if (
            not isinstance(issue, dict)
            or route_repair_strategy(issue) == "constrained_llm"
            or str(issue.get("rule_id") or issue.get("code") or issue.get("id") or "").strip().upper()
            in {"MECHANICAL.PATH_MISSING", "MECHANICAL.MOUNT_MISSING"}
        )
    ]

    return {
        "internally_repairable": internally_repairable,
        "needs_external_lookup": _dedupe_issue_values(needs_external_lookup),
        "needs_user_clarification": needs_user_clarification,
        "truly_blocking": truly_blocking,
        "review_only": review_only,
        "repairable_by_llm": constrained_patch_issues,
        "repair_strategies": routed,
        "deterministic": routed["deterministic"],
        "constrained_llm": routed["constrained_llm"],
        "topology_regeneration": routed["topology_regeneration"],
        "requires_user_decision": routed["requires_user_decision"],
        "compiler_defect": routed["compiler_defect"],
        "not_repairable": routed["not_repairable"],
        "blocked_needs_lookup_or_user_review": blocked,
        "issue_classification": classification,
    }


def repair_architecture_with_validation(result, issues, messages, canvas):
    latest_user_prompt = prompt_latest_user_message(messages)
    history = "\n".join(
        f"{msg.get('role', 'user').upper()}: {msg.get('content', '')}"
        for msg in as_list(messages)[-MAX_REPAIR_HISTORY_MESSAGES:]
    )

    force_full_rebuild = validation_issues_require_full_rebuild(issues)
    invalid_architecture_section = (
        "Current invalid architecture omitted because validation indicates a stale/missing functional chain. Rebuild from the latest user request only."
        if force_full_rebuild
        else f"Current invalid architecture:\n{json.dumps(result, separators=(',', ':'))[:MAX_REPAIR_ARCHITECTURE_CHARS]}"
    )
    rebuild_mode = (
        "Discard the stale graph completely and regenerate from the latest prompt."
        if force_full_rebuild
        else "Regenerate the full architecture and only reuse old parts that still match the latest prompt and functional chain."
    )

    repair_prompt = f"""
{ARCHITECTURE_SYSTEM_PROMPT}

{ARCHITECTURE_OUTPUT_LIMITS}

You generated a hardware architecture, but it failed backend validation.

Repair mode:
{rebuild_mode}

Latest user request, source of truth:
{latest_user_prompt}

Validation issues to fix:
{json.dumps(issues, indent=2)}

Current canvas context:
{json.dumps(safe_canvas_for_generation(messages, canvas), separators=(",", ":"))}

Recent conversation:
{history}

Regenerate the FULL architecture JSON object from the latest user request.
Do not patch around a stale or wrong design. If the generated architecture does not match the latest request, rebuild it from scratch.

Important:
- Preserve the latest user request as the source of truth; do not carry forward stale project type, stale canvas nodes, or stale functional assumptions.
- Use universal hardware reasoning, not project-specific templates.
- Re-extract the functional chain from the latest prompt before editing the old graph.
- If the old graph lacks the requested input/source, external interface, output/load, or conversion path, discard it and regenerate from scratch.
- Infer the functional chain from the prompt: source/input -> connector/adapter/interface -> protection/distribution/regulation -> controller/computer only if needed -> driver/power/conversion stage if needed -> output/load -> mechanical/enclosure/support/tools.
- Do not invent a microcontroller/computer when the correct build can be analog, passive, direct, or module-based.
- Pick exact purchasable modules/parts and include voltage/current/power/interface ratings when relevant.
- Keep support items, tools, loose wiring, chargers, screws, and loose passives out of the main visual graph unless they are central live architecture blocks.
- Separate power, data/control/audio/communication, and mechanical connections using wire_kind.
- Give every powered component its own explicit positive power edge; never imply several powered loads in one connection description.
- Preserve live external bus interfaces such as CANH/CANL terminals in the operating graph.
- Keep external power sources separate from external data interfaces when checking the functional signal chain.
- Ensure every connection references real component IDs from the regenerated components list.
- Ensure every workflow step references real component_ids and material_ids from the regenerated architecture.
- Do not merge power and data/control into one connection.
- Do not ask follow-up questions. Resolve missing details by choosing conservative safe defaults.
- Never convert needs_datasheet, uncertain, or unverified facts into passed
  unless the current architecture contains deterministic evidence supporting
  the claim.
- Preserve external facts that require a datasheet, manufacturer page,
  measurement, or user-supplied specification as nonblocking verification
  items.
- Repair graph structure deterministically, but do not fabricate ratings,
  connector pinouts, current limits, voltage ranges, or compatibility.
- Keep IDs snake_case and ensure every connection references real component IDs.
- Follow these contracts:
{GENERIC_BUILD_READINESS_CONTRACT}

{FUNCTIONAL_INTENT_CONTRACT}

{ELECTRONIC_GRAPH_GENERATION_CONTRACT}

{MULTIDISCIPLINARY_ARCHITECTURE_GENERATION_CONTRACT}

{SYSTEM_MAP_GENERATION_CONTRACT}

{invalid_architecture_section}

Return the FULL corrected JSON only. No markdown. No prose outside JSON.
"""

    repaired_text = call_llm_json(repair_prompt, temperature=0.03, max_tokens=ARCHITECTURE_REPAIR_MAX_TOKENS, purpose="repair")
    repaired = salvage_architecture_schema(parse_json_from_llm(repaired_text))
    repaired = strip_unsupported_schema_keys(repaired)
    current_planning_contract = ((result or {}).get("architecture") or {}).get("planning_contract")
    if (
        isinstance(repaired, dict)
        and isinstance(repaired.get("architecture"), dict)
        and isinstance(current_planning_contract, dict)
    ):
        repaired["architecture"].setdefault("planning_contract", deepcopy(current_planning_contract))
    schema_issues = validate_raw_architecture_schema(repaired)
    if schema_issues:
        return architecture_schema_invalid_result(schema_issues, "", repaired_text)
    return normalize_architecture_response(repaired)


def repair_architecture_with_patch(result, issues, messages, canvas):
    """Run one bounded structural patch pass without regenerating the design.

    The patch applier only accepts references to existing components,
    interfaces, nets, and buses. Unknown electrical facts therefore remain
    verification items instead of becoming fabricated model assertions.
    """
    latest_user_prompt = prompt_latest_user_message(messages)
    architecture = (result or {}).get("architecture") or {}
    repair_prompt = f"""
Return JSON only with this exact top-level shape:
{{"operations": []}}

The deterministic electronic validator found structural graph issues. Propose
only the smallest safe delta needed to repair those issues.

Latest request (context only; do not redesign it):
{latest_user_prompt}

Structured/legacy validation issues:
{json.dumps(as_list(issues), ensure_ascii=False, separators=(',', ':'))}

Normalized architecture:
{json.dumps(architecture, ensure_ascii=False, separators=(',', ':'))[:MAX_REPAIR_ARCHITECTURE_CHARS]}

{ELECTRONIC_REPAIR_PATCH_CONTRACT}

Every operation uses `op` plus the identifiers required by that operation.
Return an empty operations array when the repair is ambiguous or requires an
unknown part fact. Never return a complete architecture.
"""
    patch_text = call_llm_json(
        repair_prompt,
        temperature=0.0,
        max_tokens=min(max(ARCHITECTURE_REPAIR_MAX_TOKENS, 6000), 8000),
        purpose="architecture_repair_patch",
        reasoning_effort="low",
    )
    patch = parse_json_from_llm(patch_text)
    if not isinstance(patch, dict) or not isinstance(patch.get("operations"), list):
        raise ValueError("Constrained repair response did not contain an operations array")
    patched = apply_repair_patch(result, patch)
    return normalize_architecture_response(patched)


def ensure_warning_details(result):
    architecture = result.get("architecture") or {}
    result["architecture"] = architecture

    # The typed electronic design gate already produced authoritative public
    # buckets and status.  Do not collapse build-time tests back into legacy
    # verification strings during the compatibility pass.
    if architecture.get("electronic_gate_applied"):
        return result

    validation_warnings = list(dict.fromkeys(as_list(architecture.get("validation_warnings"))))
    compatibility_warnings = list(dict.fromkeys(as_list(architecture.get("compatibility_warnings"))))
    blockers = list(dict.fromkeys(as_list(architecture.get("blockers"))))

    all_issues = []
    for issue in validation_warnings + compatibility_warnings + blockers:
        if str(issue).strip() and issue not in all_issues:
            all_issues.append(issue)

    for warning in as_list(architecture.get("review_warnings")):
        issue = warning.get("problem") or warning.get("issue") if isinstance(warning, dict) else warning
        if str(issue or "").strip() and issue not in all_issues:
            all_issues.append(issue)

    display_diagnostics = (architecture.get("display_graph") or {}).get("diagnostics") or {}
    for issue in as_list(display_diagnostics.get("structural_blockers")):
        if str(issue or "").strip() and issue not in all_issues:
            all_issues.append(issue)
    for issue in as_list(display_diagnostics.get("review_only_warnings")):
        if str(issue or "").strip() and issue not in all_issues:
            all_issues.append(issue)

    structural_blockers = blocking_issues_from(all_issues)
    review_only = [
        issue for issue in all_issues
        if issue not in structural_blockers
    ]
    review_buckets = bucket_nonblocking_issues(review_only)
    verification_items = review_buckets["verification_items"]
    advisories = review_buckets["advisories"]
    informational = review_buckets["informational"]
    all_nonblocking = verification_items + advisories + informational

    # Store the authoritative issue arrays separately.
    architecture["structural_blockers"] = structural_blockers
    architecture["verification_items"] = verification_items
    architecture["advisories"] = advisories
    architecture["informational"] = informational

    # Set the design status using one consistent backend source of truth.
    if structural_blockers:
        architecture["design_status"] = "needs_structural_fix"
        architecture["status_label"] = "Needs structural fix"
        architecture["render_mode"] = "blocked"
        architecture["blocked"] = True
        architecture["can_autofix"] = True

    elif verification_items:
        architecture["design_status"] = "needs_verification"
        architecture["status_label"] = "Needs verification"
        architecture["render_mode"] = "normal"
        architecture["blocked"] = False
        architecture["can_autofix"] = False

    else:
        architecture["design_status"] = "buildable_draft"
        architecture["status_label"] = "Buildable draft"
        architecture["render_mode"] = "normal"
        architecture["blocked"] = False
        architecture["can_autofix"] = False

    architecture["readiness_level"] = architecture["status_label"]

    architecture["blocked_title"] = (
        architecture["status_label"]
        if architecture["blocked"]
        else ""
    )

    # Only actual structural blockers belong in the blocker array.
    architecture["blockers"] = (
        build_blockers(structural_blockers)
        if structural_blockers and debug_validation_enabled()
        else []
    )

    # Do not retain stale duplicate legacy warning arrays.
    architecture["validation_warnings"] = []
    architecture["compatibility_warnings"] = []

    # Keep a backward-compatible structured warning representation.
    architecture["review_warnings"] = [
        structured_review_warning(issue)
        for issue in (structural_blockers + all_nonblocking)[:12]
    ]

    # Datasheet and part lookups should come from verification items.
    architecture["lookup_requests"] = build_lookup_requests(
        architecture,
        verification_items,
    )

    return result


def user_prompt_text(messages):
    return "\n".join(str(msg.get("content", "")) for msg in as_list(messages)).lower()


def compiled_starter_for_first_prompt(messages):
    # Deprecated: no product-specific compiled starters. The model must reason from the prompt.
    return None


def generate_architecture_candidate_text(prompt, *, purpose="generation", temperature=0.12, max_tokens=None):
    """Make one typed architecture generation call.

    Keeping the model call in one helper makes the normal path one-call while
    allowing a single conditional quality retry only when the deterministic
    completeness gate rejects the first candidate.
    """
    return call_llm_json(
        prompt,
        temperature=temperature,
        max_tokens=max_tokens or ARCHITECTURE_GENERATION_MAX_TOKENS,
        purpose=purpose,
        validate_json=False,
        json_schema=ARCHITECTURE_RESPONSE_SCHEMA,
        reasoning_effort=ARCHITECTURE_GENERATION_REASONING_EFFORT,
    )


def compact_candidate_summary(result):
    architecture = (result or {}).get("architecture") or {}
    return {
        "title": architecture.get("title"),
        "summary": architecture.get("summary"),
        "components": [
            {
                "id": item.get("id"),
                "label": item.get("label"),
                "type": item.get("type"),
                "quantity": item.get("quantity", 1),
            }
            for item in as_list(architecture.get("components"))
            if isinstance(item, dict)
        ],
        "connections": [
            {
                "id": item.get("id"),
                "from": item.get("from"),
                "to": item.get("to"),
                "label": item.get("label"),
                "wire_kind": item.get("wire_kind"),
                "from_pin": item.get("from_pin"),
                "to_pin": item.get("to_pin"),
            }
            for item in as_list(architecture.get("connections"))
            if isinstance(item, dict)
        ],
        "materials": [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "quantity": item.get("quantity"),
            }
            for item in as_list(architecture.get("materials"))
            if isinstance(item, dict)
        ],
    }


def build_quality_retry_prompt(
    messages, canvas, planning_context, first_result, quality_report, *,
    advisory_messages=None, existing_architecture=None, evidence_context=None,
    reference_bundle=None, architecture_operation="new",
):
    base_prompt = build_architecture_prompt(
        messages,
        canvas,
        planning_context=planning_context,
        advisory_messages=advisory_messages,
        existing_architecture=existing_architecture,
        evidence_context=evidence_context,
        reference_bundle=reference_bundle,
        architecture_operation=architecture_operation,
    )
    summary_text = json.dumps(compact_candidate_summary(first_result), separators=(",", ":"))
    if MAX_QUALITY_RETRY_CONTEXT_CHARS > 0:
        summary_text = summary_text[:MAX_QUALITY_RETRY_CONTEXT_CHARS]
    return f"""
{base_prompt}

QUALITY-CONTROL RETRY — THIS REPLACES THE PREVIOUS CANDIDATE
{retry_instruction(quality_report)}

Previous candidate summary (diagnostic only; do not blindly copy it):
{summary_text}

Authoritative typed blockers that the replacement MUST eliminate:
{json.dumps(quality_report.get("authoritative_structural_issues") or quality_report.get("post_gate_structural_blockers") or [], ensure_ascii=False, separators=(",", ":"))}

Return one complete replacement JSON object using the required architecture schema.
"""


def parse_quality_retry_candidate(
    response_text,
    messages,
    canvas,
    planning_context,
    *,
    retry_base_prompt=None,
):
    try:
        parsed = parse_architecture_json_or_retry(
            response_text,
            messages,
            canvas,
            planning_context,
            retry_base_prompt=retry_base_prompt,
        )
        parsed = salvage_architecture_schema(parsed)
        schema_issues = validate_raw_architecture_schema(parsed)
        if schema_issues:
            print("QUALITY RETRY SCHEMA INVALID:")
            for issue in schema_issues:
                print("-", issue)
            return None
        if isinstance(parsed.get("architecture"), dict):
            architecture = parsed["architecture"]
            if isinstance(planning_context, dict):
                architecture["planning_contract"] = deepcopy(planning_context)
            if not architecture.get("compiler_owned_topology"):
                synthesis_mode = architecture_synthesis_mode()
                architecture["compiler_owned_topology"] = False
                architecture["synthesis_mode"] = synthesis_mode
                architecture["topology_author"] = (
                    "reference_constrained_generation_model"
                    if synthesis_mode == "reference_constrained"
                    else "maverick_generation_model"
                )
                architecture["architecture_authority_contract"] = (
                    "Approved references constrain topology; the generation model performs bounded adaptation and deterministic code owns release validation."
                    if synthesis_mode == "reference_constrained"
                    else "The generation model owns topology; deterministic code validates representation and safety."
                )
        return normalize_architecture_response(parsed)
    except Exception as error:
        print("QUALITY RETRY PARSE FAILED:", repr(error))
        return None


def regenerate_model_authored_topology(
    *,
    messages,
    canvas,
    planning_context,
    current_result,
    topology_issues,
    advisory_messages=None,
    existing_architecture=None,
    evidence_context=None,
    reference_bundle=None,
    architecture_operation="revise",
):
    """Ask Maverick for one complete replacement when topology itself is wrong."""
    current_candidate_architecture = (
        (current_result or {}).get("architecture")
        if isinstance((current_result or {}).get("architecture"), dict)
        else existing_architecture
    )
    base_prompt = build_architecture_prompt(
        messages,
        canvas,
        planning_context=planning_context,
        advisory_messages=advisory_messages,
        existing_architecture=current_candidate_architecture,
        evidence_context=evidence_context,
        reference_bundle=reference_bundle,
        architecture_operation="recover",
    )
    summary_text = json.dumps(
        compact_candidate_summary(current_result),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if MAX_QUALITY_RETRY_CONTEXT_CHARS > 0:
        summary_text = summary_text[:MAX_QUALITY_RETRY_CONTEXT_CHARS]
    issue_text = json.dumps(
        as_list(topology_issues),
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    )[:24000]
    prompt = f"""
{base_prompt}

REFERENCE-CONSTRAINED TOPOLOGY REGENERATION
The previous candidate contains architecture-selection or subsystem-topology
errors. Replace the affected design atomically using the retrieved reference
contracts and deterministic subsystem patterns before proposing new topology.
Preserve valid unrelated requirements, accepted decisions, IDs, evidence states,
and existing infrastructure when compatible.

Current candidate summary (diagnostic only):
{summary_text}

Authoritative topology findings to eliminate:
{issue_text}

Return one complete replacement architecture JSON object. Re-select mutually
compatible components, interfaces, voltage domains, quantities, support
circuitry, BOM identities, and relationships together rather than patching one
field in isolation.
"""
    response_text = generate_architecture_candidate_text(
        prompt,
        purpose="architecture_topology_regeneration",
        temperature=0.0,
        max_tokens=ARCHITECTURE_QUALITY_RETRY_MAX_TOKENS,
    )
    candidate = parse_quality_retry_candidate(
        response_text,
        messages,
        canvas,
        planning_context,
        retry_base_prompt=prompt,
    )
    if candidate is None:
        raise ValueError("Model-authored topology regeneration did not return a valid architecture.")
    architecture = candidate.get("architecture") or {}
    architecture["compiler_owned_topology"] = False
    architecture["synthesis_mode"] = architecture_synthesis_mode()
    architecture["topology_author"] = (
        "reference_constrained_generation_model"
        if architecture_synthesis_mode() == "reference_constrained"
        else "maverick_generation_model"
    )
    architecture["architecture_authority_contract"] = (
        "Approved references constrain topology; the generation model performs bounded adaptation and deterministic code owns release validation."
        if architecture_synthesis_mode() == "reference_constrained"
        else "The generation model owns topology; deterministic code validates representation and safety."
    )
    architecture.update(stamp_reference_provenance({}, reference_bundle))
    return candidate


def collect_authoritative_architecture_issues(result, issues, messages):
    """Compatibility merge without repeating the production engine.

    ``collect_architecture_issues`` is now authoritative.  When a caller passes
    an already-gated result, include its stamped blockers; otherwise preserve
    the supplied findings and let the caller use ``validate_and_gate_architecture``.
    """
    architecture = (result or {}).get("architecture") or {}
    stamped = (
        as_list(architecture.get("structural_blockers"))
        if architecture.get("electronic_gate_applied")
        else []
    )
    return deduplicate_mixed_issues(as_list(issues) + stamped)


def evaluate_quality_with_final_gate_preview(
    result, issues, messages, model_contract=None, gated_preview=None,
):
    """Evaluate candidate quality using the same post-normalization gate shown to users.

    `collect_architecture_issues` intentionally predates some service-level and
    typed-electronic checks.  Previewing the final gate on a deep copy prevents
    a candidate from scoring 100/complete while the actual response later gains
    a repairable structural blocker such as an unresolved BOM choice.
    """
    if gated_preview is not None:
        preview = gated_preview
    elif ((result or {}).get("architecture") or {}).get("electronic_gate_applied"):
        preview = result
    else:
        preview, _preview_blockers = validate_and_gate_architecture(
            result, messages, additional_issues=issues,
        )
    preview_architecture = (preview or {}).get("architecture") or {}
    preview_blockers = as_list(preview_architecture.get("structural_blockers"))
    # Preserve the established candidate-quality score on the model-facing
    # issue set. Typed post-gate blockers are attached separately below and can
    # trigger a targeted retry without turning unrelated compatibility review
    # items into a blanket generation rejection.
    quality_issues = deduplicate_mixed_issues(as_list(issues))
    report = evaluate_candidate_quality(
        result,
        user_prompt=prompt_latest_user_message(messages),
        issues=quality_issues,
        model_contract=model_contract,
    )
    report.setdefault("metrics", {})["post_gate_structural_blocker_count"] = len(preview_blockers)
    report["post_gate_structural_blockers"] = [
        issue_message_text(issue) for issue in preview_blockers[:16]
    ]
    report["authoritative_structural_issues"] = deepcopy(preview_blockers[:16])
    retryable_protocol_codes = {
        "I2C.MISSING_SDA", "I2C.MISSING_SCL", "UART.MISSING_TX_RX",
        "SPI.MISSING_SCK", "SPI.MISSING_MOSI", "SPI.MISSING_MISO", "SPI.MISSING_CS",
        "CAN.MISSING_CANH", "CAN.MISSING_CANL", "RS485.MISSING_A", "RS485.MISSING_B",
        "GRAPH.ISOLATED_LIVE_COMPONENT",
        "POWER.NO_SOURCE", "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN",
        "DRIVER.MISSING_POWER", "DRIVER.MISSING_CONTROL", "DRIVER.MISSING_OUTPUT",
        "ACTUATOR.DRIVER_PROTOCOL_MISMATCH", "INTERFACE.INCOMPATIBLE_ENDPOINTS",
        "CONTACT.MISSING_REFERENCE",
    }
    preview_codes = {
        str(issue.get("rule_id") or issue.get("code") or issue.get("id") or "").upper()
        for issue in preview_blockers
        if isinstance(issue, dict)
    }
    retryable_repairability = any(
        isinstance(issue, dict)
        and route_repair_strategy(issue) in {
            "deterministic", "constrained_llm", "topology_regeneration",
        }
        for issue in preview_blockers
    )
    topology_regeneration_pending = any(
        isinstance(issue, dict)
        and route_repair_strategy(issue) == "topology_regeneration"
        for issue in preview_blockers
    )
    hard_contract_codes = {
        "POWER.NO_SOURCE",
        "ACTUATOR.DRIVER_PROTOCOL_MISMATCH",
    }
    if preview_blockers:
        # The authoritative design gate wins over the model-facing quality
        # score. A substantial graph may remain visible as a working
        # architecture, but it is never releaseable/committable while a real
        # structural blocker remains.
        report["release_allowed"] = False
        report["complete"] = False
        report["disposition"] = "blocked_candidate"
        existing_retryable = list(report.get("retryable_validation_issues") or [])
        for blocker in preview_blockers:
            text = issue_message_text(blocker)
            if text and text not in existing_retryable:
                existing_retryable.append(text)
        report["retryable_validation_issues"] = existing_retryable[:24]

    if preview_codes & hard_contract_codes:
        report["retry_recommended"] = True

    if preview_codes & retryable_protocol_codes or retryable_repairability:
        # These are closure defects in an otherwise useful graph. Keep them
        # blocking, but do not spend another full architecture-generation call
        # before the deterministic compilers have had a chance to repair the
        # exact power, protocol, protection, and endpoint contracts.
        report["retry_recommended"] = True

    deterministic_failure_codes = {
        "POWER.DOMAIN_SOURCE_MISSING",
        "POWER.DOMAIN_RETURN_MISSING",
        "SAFETY.FUNCTION_INCOMPLETE",
        "QUALITY.DRIVER_INPUT_MISSING",
        "QUALITY.DRIVER_OUTPUT_MISSING",
    }
    failure_codes = {
        str(item.get("code") or "").upper()
        for item in report.get("failures") or []
        if isinstance(item, dict)
    }
    closure_handled_codes = retryable_protocol_codes | {
        "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
        "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
        "POWER.DOMAIN_SOURCE_MISSING",
        "POWER.DOMAIN_RETURN_MISSING",
        "SAFETY.FUNCTION_INCOMPLETE",
        "QUALITY.DRIVER_INPUT_MISSING",
        "QUALITY.DRIVER_OUTPUT_MISSING",
    }
    if architecture_result_has_substantial_graph(result) and (
        (failure_codes and failure_codes <= deterministic_failure_codes)
        or (preview_codes and preview_codes <= closure_handled_codes)
        or topology_regeneration_pending
    ):
        report["generation_retry_recommended"] = False
        report["closure_first"] = True
    return report


def select_better_architecture_candidate(first_result, first_issues, first_report, second_result, second_issues, second_report):
    if second_result is None or second_report is None:
        return first_result, first_issues, first_report, "first"
    first_rank = candidate_rank(first_report, first_issues)
    second_rank = candidate_rank(second_report, second_issues)
    if second_rank > first_rank:
        return second_result, second_issues, second_report, "retry"
    return first_result, first_issues, first_report, "first"



def _structural_blocker_signature(blockers):
    return tuple(sorted(canonical_root_cause_set(as_list(blockers))))


def run_architecture_closure_cycles(
    result,
    messages,
    *,
    progress=None,
    max_cycles=None,
    snapshot_callback=None,
    initial_issues=None,
    initial_already_gated=False,
    validation_cache=None,
):
    """Stabilize a gated candidate only when deterministic repair changed it.

    The authoritative gate already performs normalize -> deterministic repair ->
    normalize -> validate.  Older orchestration immediately repeated that full
    pass, even when the engine made no graph mutation, which accounted for most
    multi-minute architecture latency.  A second pass is useful only when the
    first deterministic repair changed the graph and may have exposed another
    dependent closure obligation.
    """
    if progress is None:
        progress = lambda stage, **_metadata: None
    cycle_limit = ARCHITECTURE_CLOSURE_MAX_CYCLES if max_cycles is None else max(1, int(max_cycles))
    working = deepcopy(result)
    history = []
    final_issues = deepcopy(as_list(initial_issues))
    accepted_working = None
    accepted_issues = []
    previous_signature = None
    previous_fingerprint = None

    architecture = working.get("architecture") or {}
    reuse_initial = bool(initial_already_gated or architecture.get("electronic_gate_applied"))
    if reuse_initial:
        if initial_issues is None:
            final_issues = deepcopy(as_list(architecture.get("structural_blockers")))
        accepted_working = deepcopy(working)
        accepted_issues = deepcopy(final_issues)
        previous_signature = _structural_blocker_signature(final_issues)
        try:
            previous_fingerprint = graph_fingerprint(architecture)
        except Exception:
            previous_fingerprint = ""
        changed_graph = bool(architecture.get("electronic_engine_changed_graph"))
        repair_count = int(architecture.get("electronic_engine_repair_count") or 0)
        baseline = {
            "tier": "deterministic_closure",
            "cycle": 0,
            "status": "clear" if not final_issues else "baseline_gated",
            "after_blockers": len(final_issues),
            "graph_fingerprint": previous_fingerprint,
            "canonical_root_causes": list(previous_signature),
            "electronic_engine_changed_graph": changed_graph,
            "electronic_engine_repair_count": repair_count,
        }
        if not final_issues:
            baseline["status"] = "not_needed"
            baseline["reason"] = "The authoritative validation pass already reached zero structural blockers."
            history.append(baseline)
            architecture.setdefault("generation_repair_history", []).extend(deepcopy(history))
            return working, final_issues, history
        if not changed_graph:
            baseline["status"] = "fixed_point_blocked"
            baseline["reason"] = (
                "The authoritative engine made no deterministic graph mutation; repeating the same pass cannot close these root causes."
            )
            history.append(baseline)
            architecture.setdefault("generation_repair_history", []).extend(deepcopy(history))
            progress("Deterministic closure skipped at an unchanged blocked fixed point", status="warning")
            return working, final_issues, history
        history.append(baseline)

    for cycle in range(1, cycle_limit + 1):
        progress(f"Running deterministic architecture stabilization cycle {cycle}", status="active")
        gated, blockers = validate_and_gate_architecture(
            working, messages, validation_cache=validation_cache
        )
        gated_architecture = gated.get("architecture") or {}
        signature = _structural_blocker_signature(blockers)
        strategy_partitions = partition_findings_by_strategy(blockers)
        try:
            fingerprint = graph_fingerprint(gated_architecture)
        except Exception:
            fingerprint = ""
        cycle_record = {
            "tier": "deterministic_closure",
            "cycle": cycle,
            "status": "clear" if not blockers else "blocked",
            "before_blockers": len(as_list((working.get("architecture") or {}).get("structural_blockers"))),
            "after_blockers": len(blockers),
            "graph_fingerprint": fingerprint,
            "canonical_root_causes": list(signature),
            "electronic_engine_changed_graph": bool(gated_architecture.get("electronic_engine_changed_graph")),
            "electronic_engine_repair_count": int(gated_architecture.get("electronic_engine_repair_count") or 0),
            "repair_strategy_counts": {
                strategy: len(findings)
                for strategy, findings in strategy_partitions.items()
            },
        }
        if accepted_working is not None and closure_fixed_point(
            previous_fingerprint,
            previous_signature,
            fingerprint,
            signature,
        ):
            cycle_record["status"] = "fixed_point_blocked"
            cycle_record["reason"] = "The authoritative graph hash and canonical root-cause set are unchanged."
            history.append(cycle_record)
            working = deepcopy(accepted_working)
            final_issues = deepcopy(accepted_issues)
            progress("Deterministic closure reached a blocked fixed point", status="warning")
            break
        if accepted_working is not None:
            assessment = assess_repair_candidate(
                accepted_working,
                accepted_issues,
                gated,
                blockers,
                operation_count=max(1, int(gated_architecture.get("electronic_engine_repair_count") or len(blockers))),
                repair_mode=DETERMINISTIC_CLOSURE,
            )
            cycle_record["transaction"] = acceptance_record(assessment, attempt=cycle)
            if not assessment.accepted:
                cycle_record["status"] = "rolled_back"
                cycle_record["reason"] = assessment.reason
                history.append(cycle_record)
                working = deepcopy(accepted_working)
                final_issues = deepcopy(accepted_issues)
                progress(
                    "Deterministic closure candidate was rolled back because it did not safely improve the candidate",
                    status="warning",
                )
                break
        history.append(cycle_record)
        working = gated
        final_issues = blockers
        accepted_working = deepcopy(working)
        accepted_issues = deepcopy(final_issues)
        if callable(snapshot_callback):
            try:
                snapshot_callback(
                    deepcopy(working),
                    deepcopy(final_issues),
                    f"deterministic_closure_{cycle}",
                )
            except Exception as snapshot_error:
                print("DETERMINISTIC CLOSURE SNAPSHOT CALLBACK FAILED:", repr(snapshot_error))
        if not blockers:
            progress(f"Deterministic closure complete after {cycle} stabilization cycle{'s' if cycle != 1 else ''}")
            break
        if not gated_architecture.get("electronic_engine_changed_graph"):
            history[-1]["status"] = "fixed_point_blocked"
            history[-1]["reason"] = "The stabilization pass made no further deterministic graph mutation."
            progress("Deterministic closure reached a blocked fixed point", status="warning")
            break
        previous_signature = signature
        previous_fingerprint = fingerprint

    architecture = working.get("architecture") or {}
    architecture.setdefault("generation_repair_history", []).extend(deepcopy(history))
    return working, final_issues, history


def _candidate_closure_graph_hash(candidate):
    architecture = (candidate or {}).get("architecture") or {}
    try:
        return str(graph_fingerprint(architecture) or "")
    except Exception:
        try:
            return str(hash(json.dumps(architecture, sort_keys=True, default=str)))
        except Exception:
            return ""


def _candidate_closure_terminal_reason(blockers):
    """Return a legitimate non-automatable stop reason, if every root is terminal."""
    structural = blocking_issues_from(blockers)
    if not structural:
        return "zero_blockers"
    automatic = []
    user_decisions = []
    external_evidence = []
    for issue in structural:
        strategy = route_repair_strategy(issue) if isinstance(issue, dict) else "not_repairable"
        explicit_repairability = (
            str(issue.get("repair_strategy") or issue.get("repairability") or "").strip().lower()
            if isinstance(issue, dict)
            else ""
        )
        # Registry-backed machine repairability is authoritative. A generic
        # phrase such as "choose one" inside explanatory text must not turn a
        # deterministic UART crossing or known return-path repair into a user
        # decision. Only explicitly non-automatable findings may pause recovery.
        if strategy in {"deterministic", "constrained_llm", "topology_regeneration"}:
            automatic.append(issue)
            continue
        if strategy == "requires_user_decision":
            user_decisions.append(issue)
            continue
        if (
            explicit_repairability in {
                "needs_lookup", "external_evidence", "requires_external_evidence", "evidence_required",
            }
            or (isinstance(issue, dict) and issue.get("requires_external_evidence") is True)
            or issue_needs_external_lookup(issue)
        ):
            external_evidence.append(issue)
            continue
        if issue_needs_user_clarification(issue):
            user_decisions.append(issue)
            continue
        automatic.append(issue)
    if automatic:
        return ""
    if user_decisions and not external_evidence:
        return "requires_user_decision"
    if external_evidence:
        return "external_evidence_required"
    return ""


def _machine_repairable_architecture_blockers(blockers):
    output = []
    for issue in blocking_issues_from(blockers):
        if not isinstance(issue, dict):
            continue
        if route_repair_strategy(issue) in {"deterministic", "constrained_llm", "topology_regeneration"}:
            output.append(issue)
    return output


def _architecture_recovery_min_seconds_for_tier(tier):
    if tier == "full_isolated_regeneration":
        return ARCHITECTURE_RECOVERY_FULL_REGEN_MIN_REMAINING_SECONDS
    if tier == "auditor_recovery":
        return ARCHITECTURE_RECOVERY_AUDITOR_MIN_REMAINING_SECONDS
    return ARCHITECTURE_RECOVERY_MIN_REMAINING_SECONDS


def _candidate_recovery_progress_message(tier, blocker_count):
    count = max(1, int(blocker_count or 0))
    if tier == "constrained_llm":
        return f"Repairing {count} remaining interface" + ("" if count == 1 else "s")
    if tier == "topology_regeneration":
        return "Regenerating affected subsystem"
    if tier == "alternate_reference_regeneration":
        return "Regenerating affected subsystem from an alternate approved reference"
    if tier == "full_isolated_regeneration":
        return "Regenerating architecture from locked requirements"
    if tier == "auditor_recovery":
        return "Running final architecture auditor recovery"
    return "Continuing automatic architecture repair"


def _stamp_recovery_state(result, state, *, in_progress=False):
    if not isinstance(result, dict):
        return result
    architecture = result.get("architecture")
    if not isinstance(architecture, dict):
        return result
    result["recovery_state"] = state
    result["automatic_repair_in_progress"] = bool(in_progress)
    architecture["recovery_state"] = state
    architecture["automatic_repair_in_progress"] = bool(in_progress)
    return result


def _promote_attempted_deterministic_survivors(
    result,
    blockers,
):
    """Preserve registered deterministic fallback routing across closure passes.

    ``run_electronic_engine`` already promotes a deterministic root after its
    resolver survives revalidation.  Candidate rollback/re-normalization used to
    lose that metadata in a few paths, causing a proven machine-repairable root
    to fall out of every recovery bucket and terminate automatic repair early.
    Reconstruct the promotion only when this exact graph records that the
    registered resolver was actually attempted.
    """
    architecture = (result or {}).get("architecture") or {}
    outcomes = architecture.get("registered_resolver_outcomes")
    outcomes = outcomes if isinstance(outcomes, dict) else {}
    output = []
    for raw in as_list(blockers):
        if not isinstance(raw, dict):
            output.append(raw)
            continue
        item = deepcopy(raw)
        code = str(item.get("rule_id") or item.get("code") or item.get("id") or "").strip().upper()
        subject = str(
            item.get("subject_id")
            or item.get("component_id")
            or item.get("connection_id")
            or item.get("interface_id")
            or "architecture"
        ).strip()
        outcome = outcomes.get(f"{code}:{subject}") if code else None
        spec = get_blocker_resolver(code) if code else None
        attempted = isinstance(outcome, dict)
        current_strategy = route_repair_strategy(item)
        if attempted and spec is not None and current_strategy in {"deterministic", "not_repairable"}:
            next_tier = str(outcome.get("next_tier") or spec.fallback_tier or "").strip()
            if next_tier in {
                "constrained_llm", "topology_regeneration",
                "alternate_reference_regeneration", "full_isolated_regeneration",
                "needs_lookup", "requires_user_decision",
            }:
                item["repair_promoted_from"] = "deterministic"
                item["repairability"] = next_tier
                item["repair_strategy"] = next_tier
                item["repair_promotion_reason"] = str(
                    outcome.get("reason")
                    or "registered_deterministic_resolver_survived_revalidation"
                )
        output.append(item)
    return output


def close_architecture_candidate(
    candidate,
    messages,
    *,
    recovery_context=None,
    progress=None,
    snapshot_callback=None,
    constrained_patch=None,
    subsystem_regeneration=None,
    alternate_reference_regeneration=None,
    full_isolated_regeneration=None,
    auditor_repair=None,
    initial_stage="initial_candidate",
    initial_issues=None,
    initial_already_gated=False,
):
    """Run every replacement candidate through one bounded closure state machine.

    Candidate-producing operations never own a terminal validation step.  They
    return a graph to this function, which always restarts at normalization,
    first-pass deterministic engineering defaults, authoritative validation,
    deterministic closure, and then the smallest remaining automatic repair
    tier.  A shared :class:`RecoveryContext` prevents retries from resetting
    budgets or forgetting graph/root-cause oscillations.
    """
    if progress is None:
        progress = lambda stage, **_metadata: None
    context = recovery_context if isinstance(recovery_context, RecoveryContext) else RecoveryContext(
        max_model_calls=ARCHITECTURE_RECOVERY_MAX_MODEL_CALLS,
        max_regenerations=ARCHITECTURE_RECOVERY_MAX_REGENERATIONS,
        max_deterministic_iterations=ARCHITECTURE_RECOVERY_MAX_DETERMINISTIC_ITERATIONS,
        max_seconds=ARCHITECTURE_RECOVERY_MAX_SECONDS,
    )
    # Older callers may construct RecoveryContext directly. Respect their
    # explicit nonzero limit; otherwise install the production deadline.
    if float(getattr(context, "max_seconds", 0) or 0) <= 0:
        context.max_seconds = ARCHITECTURE_RECOVERY_MAX_SECONDS
    validation_cache = {}
    current = deepcopy(candidate)
    locked_design_intent = {}
    initial_architecture = (candidate or {}).get("architecture") if isinstance((candidate or {}).get("architecture"), dict) else {}
    locked_revision = (candidate or {}).get("design_intent_revision") or initial_architecture.get("design_intent_revision")
    if isinstance(locked_revision, dict):
        locked_design_intent["design_intent_revision"] = deepcopy(locked_revision)
    for key in (
        "design_intent_revision_id",
        "design_intent_content_hash",
        "design_intent_schema_version",
    ):
        value = (candidate or {}).get(key) or initial_architecture.get(key)
        if value not in (None, ""):
            locked_design_intent[key] = deepcopy(value)

    def bind_locked_design_intent(value):
        if not locked_design_intent or not isinstance(value, dict):
            return value
        architecture = value.get("architecture")
        if not isinstance(architecture, dict):
            return value
        for key, locked_value in locked_design_intent.items():
            value[key] = deepcopy(locked_value)
            architecture[key] = deepcopy(locked_value)
        return value

    current = bind_locked_design_intent(current)
    history = []
    pending_parent_result = None
    pending_parent_issues = None
    pending_tier = ""
    pending_stage = initial_stage
    first_iteration = True
    reuse_current_validation_once = False
    skip_deterministic_once = False

    operation_callbacks = {
        "constrained_llm": constrained_patch,
        "topology_regeneration": subsystem_regeneration,
        "alternate_reference_regeneration": alternate_reference_regeneration,
        "full_isolated_regeneration": full_isolated_regeneration,
        "auditor_recovery": auditor_repair,
    }
    # Model-call accounting belongs to the operation that actually invokes a
    # model.  Topology/reference regeneration may be deterministic when the
    # pattern compiler owns the graph, so the closure engine itself charges
    # only the constrained model patch.  All replacement tiers still consume
    # the shared regeneration budget here.
    operation_costs = {
        "constrained_llm": (1, 0),
        "topology_regeneration": (0, 1),
        "alternate_reference_regeneration": (0, 1),
        "full_isolated_regeneration": (0, 1),
        "auditor_recovery": (0, 0),
    }

    context.set_recovery_state(AUTOMATED_REPAIR_IN_PROGRESS)
    while True:
        # START: every new graph crosses the same normalization/default/validation
        # boundary before any decision is made about acceptance or escalation.
        # Replacement candidates cannot rewrite the locked DesignIntentRevision;
        # they are rebound before normalization and every validation pass.
        current = bind_locked_design_intent(current)
        if context.time_exhausted():
            context.stop_reason = "architecture_recovery_deadline_exhausted"
            context.set_recovery_state(AUTOMATED_REPAIR_EXHAUSTED)
            progress(
                f"Automatic architecture recovery reached its {int(context.max_seconds)}s time budget",
                status="warning",
            )
            history.append({
                "tier": "candidate_closure",
                "status": "time_budget_exhausted",
                "reason": context.stop_reason,
                "elapsed_seconds": round(context.elapsed_seconds(), 3),
                "remaining_seconds": round(context.remaining_seconds(), 3),
            })
            return deepcopy(context.best_candidate or current), deepcopy(context.best_issues or []), history, context

        if reuse_current_validation_once:
            reuse_current_validation_once = False
            current = deepcopy(current)
            current_issues = deepcopy(as_list((current.get("architecture") or {}).get("structural_blockers")))
            progress("Reusing authoritative validation for unchanged architecture", status="done")
        else:
            progress("Validating architecture" if first_iteration else "Re-checking", status="active")
            if first_iteration and initial_already_gated:
                current = deepcopy(current)
                current_issues = deepcopy(as_list(initial_issues))
                if initial_issues is None:
                    current_issues = deepcopy(as_list((current.get("architecture") or {}).get("structural_blockers")))
            else:
                current = normalize_architecture_response(deepcopy(current))
                current, current_issues = validate_and_gate_architecture(
                    current, messages, validation_cache=validation_cache
                )
        first_iteration = False

        remaining_det_budget = max(
            0,
            int(context.max_deterministic_iterations) - int(context.deterministic_iterations),
        )
        deterministic_history = []
        pre_deterministic_blockers = blocking_issues_from(current_issues)
        if remaining_det_budget > 0 and not skip_deterministic_once:
            if pre_deterministic_blockers:
                progress("Repairing deterministic topology", status="active")
            max_cycles = min(ARCHITECTURE_CLOSURE_MAX_CYCLES, remaining_det_budget)
            closure_kwargs = {
                "progress": progress,
                "max_cycles": max_cycles,
                "snapshot_callback": (
                    (lambda snapshot, snapshot_issues, stage: snapshot_callback(
                        snapshot, snapshot_issues, stage
                    ))
                    if callable(snapshot_callback)
                    else None
                ),
                "initial_issues": current_issues,
                "initial_already_gated": True,
                "validation_cache": validation_cache,
            }
            try:
                current, current_issues, deterministic_history = run_architecture_closure_cycles(
                    current, messages, **closure_kwargs
                )
            except TypeError as error:
                # Several focused tests/plugins monkeypatch the closure function
                # with the pre-cache signature. Fall back only for that exact
                # compatibility case; real TypeErrors still propagate.
                if "validation_cache" not in str(error):
                    raise
                closure_kwargs.pop("validation_cache", None)
                current, current_issues, deterministic_history = run_architecture_closure_cycles(
                    current, messages, **closure_kwargs
                )
            deterministic_cycles = sum(
                1 for item in deterministic_history
                if isinstance(item, dict) and int(item.get("cycle") or 0) > 0
            )
            if deterministic_cycles:
                context.consume_deterministic_iterations(deterministic_cycles)
            history.extend(deepcopy(deterministic_history))
        skip_deterministic_once = False

        blockers = blocking_issues_from(current_issues)
        graph_hash = _candidate_closure_graph_hash(current)
        root_signature = _structural_blocker_signature(blockers)
        loop_state = context.observe(
            tier=pending_tier or "deterministic_closure",
            graph_hash=graph_hash,
            root_signature=root_signature,
            blocker_count=len(blockers),
        )

        # A replacement is judged only after it has crossed START and deterministic
        # closure.  This is what makes full regeneration non-terminal.
        if pending_parent_result is not None:
            repair_mode = (
                TOPOLOGY_REPLACEMENT
                if pending_tier in {
                    "topology_regeneration",
                    "alternate_reference_regeneration",
                    "full_isolated_regeneration",
                    "auditor_recovery",
                }
                else LOCAL_PATCH
            )
            assessment = assess_repair_candidate(
                pending_parent_result,
                pending_parent_issues,
                current,
                current_issues,
                operation_count=max(1, len(blockers)),
                repair_mode=repair_mode,
            )
            accepted = bool(assessment.accepted)
            reason = assessment.reason
            if blockers and loop_state.get("same_root_signature_on_same_graph"):
                accepted = False
                reason = "same_root_signature_on_same_graph"
            elif blockers and loop_state.get("oscillation_a_b_a"):
                accepted = False
                reason = "candidate_oscillation_a_b_a"
            record = acceptance_record(assessment, attempt=len(history) + 1)
            record.update({
                "tier": pending_tier,
                "stage": pending_stage,
                "accepted": accepted,
                "reason": reason,
                "after_blockers": len(blockers),
                "graph_fingerprint": graph_hash,
                "canonical_root_causes": list(root_signature),
                "exact_graph_repeat": bool(loop_state.get("exact_graph_repeat")),
                "same_root_signature_on_same_graph": bool(loop_state.get("same_root_signature_on_same_graph")),
                "oscillation_a_b_a": bool(loop_state.get("oscillation_a_b_a")),
                "next_tier": (
                    "complete" if not blockers else next_repair_tier_after_rejection(
                        reason, current_tier=pending_tier,
                    )
                ),
            })
            history.append(record)
            if not accepted:
                # Keep the best visible candidate; only the recovery tier advances.
                current = deepcopy(context.best_candidate or pending_parent_result)
                current_issues = deepcopy(context.best_issues or pending_parent_issues or [])
                pending_parent_result = None
                pending_parent_issues = None
                pending_tier = ""
                pending_stage = "best_candidate_resume"
                progress(
                    "Replacement candidate made no measurable progress; escalating to the next automatic repair tier",
                    status="warning",
                )
                # The restored best candidate has already crossed authoritative
                # validation and deterministic closure. Re-running both here was
                # responsible for repeated 15-45 second no-op passes.
                reuse_current_validation_once = True
                skip_deterministic_once = True
                continue
            pending_parent_result = None
            pending_parent_issues = None
            pending_tier = ""

        improved_best = context.remember_best(current, current_issues)
        if callable(snapshot_callback) and (improved_best or not blockers):
            try:
                snapshot_callback(deepcopy(current), deepcopy(current_issues), pending_stage)
            except Exception as snapshot_error:
                print("CANDIDATE CLOSURE SNAPSHOT CALLBACK FAILED:", repr(snapshot_error))

        if not blockers:
            context.stop_reason = "zero_blockers"
            context.elapsed_recovery_tier = "complete"
            context.set_recovery_state(CANONICAL_READY)
            _stamp_recovery_state(current, CANONICAL_READY, in_progress=False)
            progress("0 design blockers — finalizing canonical release", status="active")
            history.append({
                "tier": "candidate_closure",
                "status": "complete",
                "reason": "zero_structural_blockers",
                "after_blockers": 0,
                "total_model_calls": context.total_model_calls,
                "regeneration_count": context.regeneration_count,
                "deterministic_iterations": context.deterministic_iterations,
            })
            return current, current_issues, history, context

        blockers = _promote_attempted_deterministic_survivors(current, blockers)
        terminal_reason = _candidate_closure_terminal_reason(blockers)
        if terminal_reason:
            context.stop_reason = terminal_reason
            if terminal_reason == "requires_user_decision":
                context.set_recovery_state(WAITING_FOR_USER_DECISION)
                progress("Waiting for a required user decision", status="warning")
            else:
                context.set_recovery_state(WAITING_FOR_EXTERNAL_EVIDENCE)
                progress("Waiting for required external evidence", status="warning")
            history.append({
                "tier": "candidate_closure",
                "status": "paused",
                "reason": terminal_reason,
                "after_blockers": len(blockers),
                "canonical_root_causes": list(root_signature),
            })
            return deepcopy(context.best_candidate or current), deepcopy(context.best_issues or current_issues), history, context

        issue_groups = classify_architecture_issues(blockers)
        constrained_issues = _dedupe_issue_values(
            issue_groups.get("constrained_llm") or issue_groups.get("repairable_by_llm") or []
        )
        direct_topology_issues = _dedupe_issue_values(
            issue_groups.get("topology_regeneration") or []
        )
        constrained_exhausted = bool(constrained_issues) and (
            context.tier_already_attempted("constrained_llm", graph_hash, root_signature)
            or operation_callbacks.get("constrained_llm") is None
        )
        topology_issues = _dedupe_issue_values(
            direct_topology_issues + (constrained_issues if constrained_exhausted else [])
        )
        topology_exhausted = bool(topology_issues) and (
            context.tier_already_attempted("topology_regeneration", graph_hash, root_signature)
            or operation_callbacks.get("topology_regeneration") is None
        )
        alternate_exhausted = topology_exhausted and (
            context.tier_already_attempted("alternate_reference_regeneration", graph_hash, root_signature)
            or operation_callbacks.get("alternate_reference_regeneration") is None
        )
        tier_inputs = {
            "constrained_llm": constrained_issues,
            # A constrained finding reaches topology only after its registered
            # local-patch tier is exhausted. Unknown/unregistered blockers are
            # fail-closed and never enter recovery via a generic fallback.
            "topology_regeneration": topology_issues,
            "alternate_reference_regeneration": deepcopy(blockers) if topology_exhausted else [],
            "full_isolated_regeneration": deepcopy(blockers) if alternate_exhausted else [],
        }

        selected_tier = ""
        selected_callback = None
        selected_issues = []
        for tier in (
            "constrained_llm",
            "topology_regeneration",
            "alternate_reference_regeneration",
            "full_isolated_regeneration",
        ):
            callback = operation_callbacks.get(tier)
            issues_for_tier = tier_inputs.get(tier) or []
            if callback is None or not issues_for_tier:
                continue
            if context.tier_already_attempted(tier, graph_hash, root_signature):
                continue
            model_cost, regeneration_cost = operation_costs[tier]
            if context.total_model_calls + model_cost > int(context.max_model_calls):
                continue
            if context.regeneration_count + regeneration_cost > int(context.max_regenerations):
                continue
            if not context.has_time_for(_architecture_recovery_min_seconds_for_tier(tier)):
                continue
            selected_tier = tier
            selected_callback = callback
            selected_issues = issues_for_tier
            break

        if not selected_callback and not context.has_time_for(ARCHITECTURE_RECOVERY_MIN_REMAINING_SECONDS):
            context.stop_reason = "architecture_recovery_deadline_exhausted"
            context.set_recovery_state(AUTOMATED_REPAIR_EXHAUSTED)
            progress(
                f"Automatic architecture recovery reached its {int(context.max_seconds)}s time budget",
                status="warning",
            )
            history.append({
                "tier": "candidate_closure",
                "status": "time_budget_exhausted",
                "reason": context.stop_reason,
                "after_blockers": len(blockers),
                "canonical_root_causes": list(root_signature),
                "elapsed_seconds": round(context.elapsed_seconds(), 3),
                "remaining_seconds": round(context.remaining_seconds(), 3),
            })
            return deepcopy(context.best_candidate or current), deepcopy(context.best_issues or current_issues), history, context

        if not selected_callback:
            # Final-mile fallback: after all registered deterministic/local/scoped
            # tiers have been consumed, the normal architecture auditor may make
            # one bounded attempt from the best working candidate. The auditor is
            # not a release authority; its graph returns to START and must pass
            # the same authoritative validator and zero-blocker gate.
            machine_repairable = _machine_repairable_architecture_blockers(blockers)
            auditor_callback = operation_callbacks.get("auditor_recovery")
            auditor_state_key_attempted = context.tier_already_attempted(
                "auditor_recovery", graph_hash, root_signature
            )
            if (
                auditor_callback is not None
                and machine_repairable
                and not auditor_state_key_attempted
                and context.auditor_invocations < int(context.max_auditor_invocations)
                and context.has_time_for(_architecture_recovery_min_seconds_for_tier("auditor_recovery"))
            ):
                selected_tier = "auditor_recovery"
                selected_callback = auditor_callback
                selected_issues = deepcopy(machine_repairable)
                context.consume_auditor_invocation(1)
            else:
                context.stop_reason = "global_repair_budget_exhausted"
                context.set_recovery_state(AUTOMATED_REPAIR_EXHAUSTED)
                progress("Automatic architecture repair did not converge", status="warning")
                history.append({
                    "tier": "candidate_closure",
                    "status": "budget_exhausted",
                    "reason": context.stop_reason,
                    "after_blockers": len(blockers),
                    "canonical_root_causes": list(root_signature),
                    "total_model_calls": context.total_model_calls,
                    "regeneration_count": context.regeneration_count,
                    "deterministic_iterations": context.deterministic_iterations,
                    "auditor_invocations": context.auditor_invocations,
                })
                return deepcopy(context.best_candidate or current), deepcopy(context.best_issues or current_issues), history, context

        if not context.has_time_for(_architecture_recovery_min_seconds_for_tier(selected_tier)):
            context.stop_reason = "architecture_recovery_deadline_insufficient_for_next_tier"
            context.set_recovery_state(AUTOMATED_REPAIR_EXHAUSTED)
            progress(
                "Automatic architecture recovery stopped before starting another expensive repair tier",
                status="warning",
            )
            history.append({
                "tier": "candidate_closure",
                "status": "time_budget_exhausted",
                "reason": context.stop_reason,
                "next_tier": selected_tier,
                "elapsed_seconds": round(context.elapsed_seconds(), 3),
                "remaining_seconds": round(context.remaining_seconds(), 3),
            })
            return deepcopy(context.best_candidate or current), deepcopy(context.best_issues or current_issues), history, context

        context.mark_tier_attempted(selected_tier, graph_hash, root_signature)
        model_cost, regeneration_cost = operation_costs[selected_tier]
        context.consume_model_calls(model_cost)
        context.consume_regenerations(regeneration_cost)
        context.set_recovery_state(AUTOMATED_REPAIR_IN_PROGRESS)
        progress(
            _candidate_recovery_progress_message(selected_tier, len(selected_issues)),
            status="active",
        )
        try:
            replacement = selected_callback(
                deepcopy(current),
                deepcopy(selected_issues),
                context,
            )
            if isinstance(replacement, tuple):
                replacement = replacement[0]
            if not isinstance(replacement, dict) or not isinstance(replacement.get("architecture"), dict):
                raise ValueError(f"{selected_tier} did not return an architecture candidate")
        except Exception as operation_error:
            history.append({
                "tier": selected_tier,
                "status": "failed",
                "accepted": False,
                "reason": "candidate_operation_failed",
                "error_type": type(operation_error).__name__,
                "before_blockers": len(blockers),
                "next_tier": next_repair_tier_after_rejection(
                    "repair_exception", current_tier=selected_tier,
                ),
            })
            print(f"ARCHITECTURE CANDIDATE CLOSURE {selected_tier.upper()} FAILED:", repr(operation_error))
            # Re-enter START with the best candidate. The attempted-state key
            # guarantees the failing tier is skipped and the next tier is tried.
            current = deepcopy(context.best_candidate or current)
            pending_stage = f"{selected_tier}_failed"
            continue

        replacement_hash = _candidate_closure_graph_hash(replacement)
        if replacement_hash and replacement_hash == graph_hash:
            history.append({
                "tier": selected_tier,
                "status": "semantic_no_op",
                "accepted": False,
                "reason": "same_root_signature_on_same_graph",
                "no_op_reason": "replacement_semantic_graph_unchanged",
                "before_blockers": len(blockers),
                "after_blockers": len(blockers),
                "graph_fingerprint": graph_hash,
                "canonical_root_causes": list(root_signature),
                "validation_skipped": True,
                "next_tier": next_repair_tier_after_rejection(
                    "same_root_signature_on_same_graph", current_tier=selected_tier,
                ),
            })
            progress(
                "Replacement did not change architecture topology; skipping duplicate validation",
                status="warning",
            )
            current = deepcopy(context.best_candidate or current)
            current_issues = deepcopy(context.best_issues or current_issues)
            reuse_current_validation_once = True
            skip_deterministic_once = True
            pending_stage = f"{selected_tier}_semantic_no_op"
            continue

        pending_parent_result = deepcopy(current)
        pending_parent_issues = deepcopy(current_issues)
        pending_tier = selected_tier
        pending_stage = selected_tier
        current = replacement
        # Do not validate here. Replacement candidates always return to START.


def _architecture_recovery_prompt_suffix(recovery_context):
    if not isinstance(recovery_context, dict):
        return ""
    current_architecture = recovery_context.get("current_architecture")
    deterministic_candidate = recovery_context.get("deterministic_recovery_candidate")
    blockers = recovery_context.get("blockers") or []
    deterministic_blockers = recovery_context.get("deterministic_recovery_blockers") or []
    locked_contract = recovery_context.get("planning_contract") or {}
    locked_requirements = recovery_context.get("requirements") or []
    failed_attempts = recovery_context.get("failed_attempts") or []
    deterministic_history = recovery_context.get("deterministic_closure_history") or []
    current_text = json.dumps(current_architecture or {}, ensure_ascii=False, default=str, separators=(",", ":"))
    deterministic_text = json.dumps(deterministic_candidate or {}, ensure_ascii=False, default=str, separators=(",", ":"))
    if MAX_RECOVERY_ARCHITECTURE_CHARS > 0:
        current_text = current_text[:MAX_RECOVERY_ARCHITECTURE_CHARS]
        deterministic_text = deterministic_text[:MAX_RECOVERY_ARCHITECTURE_CHARS]
    return f"""

FULL ARCHITECTURE RECOVERY MODE
This candidate is isolated from the active project. Re-synthesize the complete
architecture from the locked requirements below. Preserve unrelated valid
subsystems, evidence states, IDs where practical, and every explicit user
constraint. You may replace incompatible components, rails, buses, or subsystem
boundaries. Do not relax a requirement to make validation pass.

Locked planning contract:
{json.dumps(locked_contract, ensure_ascii=False, default=str)[:30000]}

Locked explicit requirements:
{json.dumps(locked_requirements, ensure_ascii=False, default=str)[:24000]}

Authoritative build-breaking blocker ledger:
{json.dumps(blockers, ensure_ascii=False, default=str)[:24000]}

Blockers remaining on the latest isolated deterministic candidate:
{json.dumps(deterministic_blockers, ensure_ascii=False, default=str)[:24000]}

Previous rejected repair attempts:
{json.dumps(failed_attempts, ensure_ascii=False, default=str)[:16000]}

Latest isolated deterministic closure history:
{json.dumps(deterministic_history, ensure_ascii=False, default=str)[:16000]}

Complete current candidate architecture (diagnostic source, not permission to
copy invalid topology):
{current_text}

Latest isolated deterministic-closure candidate (reuse valid improvements,
but do not treat it as the committed architecture):
{deterministic_text}

Return a complete replacement architecture. Every powered component must have a
compatible positive and return path; every protocol must be represented as its
complete conductor bundle; every required protection/passive must be connected
in the correct topology; every analog source must terminate at a compatible
analog input. Keep uncertain supplier facts unverified rather than fabricated.
"""


def _validated_design_intent_revision(candidate):
    revision = normalize_design_intent_revision(candidate)
    coverage = validate_design_intent_coverage(revision)
    if not coverage.get("valid"):
        raise DesignIntentError(
            "Design intent coverage gate failed before architecture compilation: "
            + " | ".join(coverage.get("errors") or ["unknown coverage error"])
        )
    return revision


def _authoritative_design_intent_messages(revision):
    """Replace free chat with one immutable, content-addressed generation source."""
    return [{
        "role": "user",
        "content": (
            "Generate the architecture for this exact committed DesignIntentRevision. "
            "Do not add, relax, reinterpret, or supersede its requirements, prohibitions, "
            "assumptions, decision slots, selected decisions, or verification obligations.\n\n"
            + json.dumps(revision, ensure_ascii=False, separators=(",", ":"))
        ),
    }]


def _stamp_design_intent_authority(result, revision):
    if not isinstance(result, dict) or not isinstance(revision, dict):
        return result
    reference = {
        "design_intent_revision_id": revision["revision_id"],
        "design_intent_content_hash": revision["content_hash"],
        "design_intent_schema_version": revision["schema_version"],
    }
    result.update(reference)
    result["design_intent_revision"] = deepcopy(revision)
    architecture = result.get("architecture")
    if isinstance(architecture, dict):
        architecture.update(reference)
        architecture["design_intent_revision"] = deepcopy(revision)
    return result


def recover_architecture_from_locked_contract(
    architecture,
    blockers,
    *,
    user_request="",
    progress=None,
    failed_attempts=None,
):
    """Close the current graph first; regenerate only as a true last resort.

    Recovery previously jumped directly to a complete model re-synthesis.  That
    could replace one deterministic blocker with two unrelated missing-passive
    blockers even though the original graph was otherwise valid.  The current
    typed graph is now passed through the latest closure compilers first.  A
    full LLM regeneration is attempted only when authoritative blockers remain.
    """
    if progress is None:
        progress = lambda stage, **_metadata: None
    current = deepcopy(dict(architecture or {}))
    # Preserve the exact locked graph as recovery authority.  Normalization and
    # deterministic closure run only on an isolated clone; their enriched
    # projection is useful evidence for fallback generation but must never
    # replace or rewrite the diagnostic input contract.
    locked_current = deepcopy(current)
    design_intent_revision = (
        deepcopy(current.get("design_intent_revision"))
        if isinstance(current.get("design_intent_revision"), dict)
        else None
    )
    planning_contract = current.get("planning_contract") if isinstance(current.get("planning_contract"), dict) else {}
    requirements = current.get("requirements") or current.get("canonical_requirements") or []
    original_request = str(
        user_request
        or planning_contract.get("user_prompt")
        or planning_contract.get("source_prompt")
        or current.get("original_user_request")
        or current.get("summary")
        or current.get("title")
        or "Recover the current hardware architecture from its locked requirements."
    ).strip()
    messages = [{"role": "user", "content": original_request}]

    progress("Re-running deterministic closure on the locked working graph", status="active")
    current_envelope = normalize_architecture_response({
        "mode": "architecture",
        "message": "Recovering the current architecture from locked requirements.",
        "questions": [],
        "architecture": current,
    })
    closed_result, _closed_issues, closure_history = run_architecture_closure_cycles(
        current_envelope,
        messages,
        progress=progress,
        max_cycles=max(ARCHITECTURE_CLOSURE_MAX_CYCLES, 3),
    )
    closed_result = apply_candidate_release_contract(
        closed_result,
        base_revision=int(current.get("architecture_revision") or 0),
        generation_attempts=closure_history,
    )
    if design_intent_revision is not None:
        design_intent_revision = _validated_design_intent_revision(design_intent_revision)
        closed_result = _stamp_design_intent_authority(closed_result, design_intent_revision)
    closed_architecture = closed_result.get("architecture") or {}
    remaining_blockers = as_list(closed_architecture.get("structural_blockers"))
    if not remaining_blockers and bool(closed_architecture.get("commit_allowed")):
        closed_result["message"] = (
            "Recovery completed without a replacement generation. The locked working graph "
            "now has zero structural blockers and is eligible to commit."
        )
        progress("Locked working graph recovered with zero structural blockers", status="done")
        return closed_result

    # Carry the improved deterministic result into the model fallback.  This
    # minimizes rewrite scope and prevents the model from reintroducing defects
    # that the closure compiler already removed.
    deterministic_candidate = deepcopy(closed_architecture or {})
    recovery_context = {
        "current_architecture": locked_current,
        "deterministic_recovery_candidate": deterministic_candidate,
        "blockers": deepcopy(as_list(blockers)),
        "deterministic_recovery_blockers": deepcopy(remaining_blockers),
        "planning_contract": deepcopy(planning_contract),
        "requirements": deepcopy(requirements),
        "failed_attempts": deepcopy(as_list(failed_attempts)),
        "deterministic_closure_history": deepcopy(closure_history),
    }
    if design_intent_revision is not None:
        recovery_context["design_intent_revision"] = deepcopy(design_intent_revision)
    progress(
        f"Deterministic recovery left {len(remaining_blockers)} structural blocker(s); regenerating only the unresolved contracts",
        status="warning",
    )
    generation_kwargs = {
        "progress": progress,
        "recovery_context": recovery_context,
    }
    # Keep legacy recovery adapters callable when the architecture predates
    # DesignIntentRevision. Canonical calls carry the revision explicitly.
    if design_intent_revision is not None:
        generation_kwargs["design_intent_revision"] = design_intent_revision
    return ask_llm_for_architecture(
        messages,
        {
            "nodes": deepcopy(as_list(locked_current.get("components"))),
            "edges": deepcopy(as_list(locked_current.get("connections"))),
        },
        **generation_kwargs,
    )


def mark_streaming_candidate_unreleased(snapshot):
    """Mark an inspectable stream snapshot as non-authoritative working state.

    Streaming snapshots intentionally precede the final canonical release
    handoff.  They may already have zero electronic blockers, but they must not
    claim commit or downstream-generation authority until the final packet is
    produced.
    """
    if not isinstance(snapshot, dict):
        return snapshot
    architecture = snapshot.get("architecture")
    if not isinstance(architecture, dict) or not architecture.get("components"):
        return snapshot

    architecture.update({
        "repair_in_progress": True,
        "commit_allowed": False,
        "downstream_generation_allowed": False,
        "active_revision_replacement_allowed": True,
        "buildable": False,
        "blocked": bool(as_list(architecture.get("structural_blockers"))),
        "lifecycle_state": "working_architecture",
        "candidate_state": "working_architecture",
        "design_status": "working_architecture",
        "recovery_state": AUTOMATED_REPAIR_IN_PROGRESS,
        "automatic_repair_in_progress": True,
    })
    for model_key in ("canonical_model", "system_model", "systemModel"):
        model = architecture.get(model_key)
        if not isinstance(model, dict):
            continue
        metadata = dict(model.get("projection_metadata") or {})
        metadata.update({
            "downstream_generation_allowed": False,
            "architecture_lifecycle_state": "working_architecture",
        })
        model["projection_metadata"] = metadata

    snapshot.update({
        "repair_in_progress": True,
        "commit_allowed": False,
        "downstream_generation_allowed": False,
        "draft_downstream_generation_allowed": True,
        "buildable": False,
        "lifecycle_state": "working_architecture",
        "candidate_state": "working_architecture",
        "design_status": "working_architecture",
        "recovery_state": AUTOMATED_REPAIR_IN_PROGRESS,
        "automatic_repair_in_progress": True,
    })
    return snapshot


def architecture_zero_blocker_failure_result(candidate, issues, *, generation_attempts=None, stop_reason="", base_revision=None):
    """Return the best blocker-bearing candidate as a visible working branch.

    The candidate is never committed and cannot feed *canonical* downstream
    artifacts. Users should not lose the system graph after bounded recovery
    is exhausted, and an explicit user-confirmed conversion may use it to
    generate noncanonical draft/preview artifacts while preserving the blocker
    ledger. It remains visible so repair can continue from something concrete.
    """
    candidate = deepcopy(candidate or {})
    candidate_architecture = candidate.get("architecture") or {}
    blockers = blocking_issues_from(issues) or as_list(candidate_architecture.get("structural_blockers"))
    summary = compact_candidate_summary(candidate)
    title = str(candidate_architecture.get("title") or "Architecture generation")
    base_revision = int(
        base_revision
        if base_revision is not None
        else (
            candidate_architecture.get("base_architecture_revision")
            or candidate_architecture.get("architecture_revision")
            or 0
        )
    )
    working = apply_candidate_release_contract(
        candidate,
        base_revision=base_revision,
        generation_attempts=generation_attempts,
    )
    architecture = working.get("architecture") or {}
    normalized_stop_reason = str(stop_reason or "global_repair_budget_exhausted").strip().lower()
    pause_requires_user = normalized_stop_reason == "requires_user_decision"
    pause_requires_evidence = normalized_stop_reason == "external_evidence_required"
    # A blocker-bearing result can only be a non-exhausted pause for the two
    # explicitly non-automatable conditions.  Any contradictory/unknown stop
    # marker fails closed as exhausted rather than masquerading as a user pause.
    recovery_exhausted = not (pause_requires_user or pause_requires_evidence)
    failure_type = "repair_exhausted" if recovery_exhausted else "repair_paused"
    if pause_requires_user:
        recovery_state = WAITING_FOR_USER_DECISION
        status_label = "Working architecture — waiting for user decision"
    elif pause_requires_evidence:
        recovery_state = WAITING_FOR_EXTERNAL_EVIDENCE
        status_label = "Working architecture — waiting for external evidence"
    else:
        recovery_state = AUTOMATED_REPAIR_EXHAUSTED
        status_label = "Working architecture — automatic recovery exhausted"
    machine_repairable_blockers = _machine_repairable_architecture_blockers(blockers)

    architecture.update({
        "lifecycle_state": "working_architecture",
        "candidate_state": "working_architecture",
        "design_status": "needs_structural_fix",
        "status_label": status_label,
        "readiness_level": "Working architecture — not buildable",
        "render_mode": "working",
        "blocked": True,
        "repair_in_progress": False,
        "recovery_exhausted": recovery_exhausted,
        "recovery_state": recovery_state,
        "automatic_repair_in_progress": False,
        "recovery_stop_reason": normalized_stop_reason,
        "build_breaking_issue_count": len(blockers),
        "canonical_revision_unchanged": True,
        "downstream_locked": True,
        "retryable": True,
        "commit_allowed": False,
        "downstream_generation_allowed": False,
        "draft_downstream_generation_allowed": True,
        "buildable": False,
        "workspace_display_allowed": True,
        "active_revision_replacement_allowed": False,
        "structural_blockers": deepcopy(blockers),
        "structural_blocker_count": len(blockers),
        "failed_blockers": deepcopy(blockers),
        "generation_failure_reason": "zero_blocker_contract_not_reached",
        "generation_attempts": deepcopy(as_list(generation_attempts)),
    })
    architecture.setdefault("candidate_preservation_policy", {}).update({
        "working_architecture_visible": True,
        "canonical_revision_not_replaced": True,
        "downstream_artifacts_unchanged": True,
        "commit_condition": "zero_structural_blockers",
        "repair_can_resume_from_candidate": True,
    })
    for model_key in ("canonical_model", "system_model", "systemModel"):
        model = architecture.get(model_key)
        if not isinstance(model, dict):
            continue
        metadata = dict(model.get("projection_metadata") or {})
        metadata.update({
            "downstream_generation_allowed": False,
            "architecture_lifecycle_state": "working_architecture",
            "validation_status": "repair_required",
        })
        model["projection_metadata"] = metadata

    if pause_requires_user:
        pause_message = (
            f"Maverick cannot release {title} because {len(blockers)} build-breaking "
            f"root cause{' requires' if len(blockers) == 1 else 's require'} an actual user decision. "
        )
    elif pause_requires_evidence:
        pause_message = (
            f"Maverick cannot release {title} because {len(blockers)} build-breaking "
            f"root cause{' requires' if len(blockers) == 1 else 's require'} external evidence that could not be obtained automatically. "
        )
    else:
        if machine_repairable_blockers:
            pause_message = (
                "Automatic architecture repair did not converge. "
                f"{len(blockers)} build-breaking issue{' remains' if len(blockers) == 1 else 's remain'} on the best working architecture. "
            )
        else:
            pause_message = (
                f"Maverick could not release {title} because {len(blockers)} build-breaking "
                f"root cause{' remains' if len(blockers) == 1 else 's remain'} after the explicit global repair budget was exhausted. "
            )

    working.update({
        "mode": "architecture",
        "message": (
            pause_message
            + "The best working architecture remains visible and editable. Canonical downstream release stays locked, but the user may explicitly continue with noncanonical draft Schematic, Firmware, or Physical Design artifacts after confirming the risk."
        ),
        "questions": [
            str(issue.get("message") or issue.get("description") or issue)
            for issue in blockers
            if isinstance(issue, dict) and route_repair_strategy(issue) == "requires_user_decision"
        ],
        "failure_type": failure_type,
        "generation_failure_reason": "zero_blocker_contract_not_reached",
        "recovery_stop_reason": normalized_stop_reason,
        "design_status": "working_architecture",
        "candidate_state": "working_architecture",
        "lifecycle_state": "working_architecture",
        "retryable": True,
        "repair_in_progress": False,
        "recovery_exhausted": recovery_exhausted,
        "recovery_state": recovery_state,
        "automatic_repair_in_progress": False,
        "build_breaking_issue_count": len(blockers),
        "canonical_revision_unchanged": True,
        "downstream_locked": True,
        "requires_external_evidence": pause_requires_evidence,
        "requires_user_clarification": pause_requires_user or any(
            isinstance(issue, dict) and route_repair_strategy(issue) == "requires_user_decision"
            for issue in blockers
        ),
        "commit_allowed": False,
        "downstream_generation_allowed": False,
        "buildable": False,
        "workspace_display_allowed": True,
        "unresolved_blockers": deepcopy(blockers),
        "working_candidate_summary": summary,
        "generation_attempts": deepcopy(as_list(generation_attempts)),
        "architecture": architecture,
    })
    return working


def architecture_reference_grounding_failure_result(reference_bundle=None):
    """Fail safely when a common system has no approved topology reference."""
    bundle = reference_bundle if isinstance(reference_bundle, dict) else {}
    return {
        "mode": "architecture",
        "message": (
            "Maverick could not find an approved reference architecture that covers this "
            "common system class. It did not invent an ungrounded topology. Add or refresh "
            "a manufacturer, standards, or maintained open-hardware reference and regenerate."
        ),
        "questions": [],
        "failure_type": "generation_failed",
        "generation_failure_reason": "approved_reference_grounding_required",
        "design_status": "generation_failed",
        "retryable": True,
        "commit_allowed": False,
        "downstream_generation_allowed": False,
        "buildable": False,
        "reference_retrieval": deepcopy(bundle),
        "architecture": {
            "title": "Approved reference architecture required",
            "summary": "No architecture was released because the request requires grounded topology evidence.",
            "difficulty": "N/A",
            "estimated_build_time": "N/A",
            "assumptions": [],
            "materials": [],
            "components": [],
            "connections": [],
            "workflow_steps": [],
            "safety_notes": ["Ungrounded topology creation was intentionally blocked."],
            "next_steps": ["Add or refresh an approved reference in architecture/reference_sources.json."],
            "validation_requirements": [],
            "design_status": "generation_failed",
            "lifecycle_state": "generation_failed",
            "candidate_state": "generation_failed",
            "status_label": "Generation failed — approved reference required",
            "readiness_level": "Generation failed",
            "render_mode": "blocked",
            "blocked": True,
            "commit_allowed": False,
            "downstream_generation_allowed": False,
            "buildable": False,
            "workspace_display_allowed": False,
            "structural_blockers": [],
            "failure_type": "generation_failed",
            "generation_failure_reason": "approved_reference_grounding_required",
            "retryable": True,
            "reference_retrieval": deepcopy(bundle),
        },
    }


def ask_llm_for_architecture(
    messages,
    canvas,
    progress=None,
    recovery_context=None,
    current_architecture=None,
    candidate_callback=None,
    design_intent_revision=None,
    evidence_context=None,
    architecture_operation=None,
):
    if progress is None:
        progress = lambda stage, **_metadata: None
    source_messages = deepcopy(as_list(messages))
    synthesis_mode = architecture_synthesis_mode()
    # Production uses a reference-constrained revision flow: committed design
    # intent defines scope, approved reference architectures constrain subsystem
    # selection, deterministic patterns compile known topology, the generation
    # model performs bounded adaptation, and validators own release readiness.
    progress("Starting architecture generation")
    recovery_context = recovery_context if isinstance(recovery_context, dict) else None
    planning_context = None
    progress("Planning functional requirements")
    if design_intent_revision is None and recovery_context and isinstance(recovery_context.get("design_intent_revision"), dict):
        design_intent_revision = recovery_context.get("design_intent_revision")
    if design_intent_revision is not None:
        design_intent_revision = _validated_design_intent_revision(design_intent_revision)
        planning_context = design_intent_to_model_contract(design_intent_revision)
        # Preserve canonical decision and trace records alongside the legacy
        # contract projection so compilers never have to reconstruct them from
        # prose or collapse prohibitions into generic constraints.
        planning_context.update({
            "explicit_requirements": deepcopy(design_intent_revision["explicit_requirements"]),
            "derived_obligations": deepcopy(design_intent_revision["derived_obligations"]),
            "prohibitions": deepcopy(design_intent_revision["prohibitions"]),
            "preferences": deepcopy(design_intent_revision["preferences"]),
            "architecture_decision_slots": deepcopy(design_intent_revision["architecture_decision_slots"]),
            "selected_decisions": deepcopy(design_intent_revision["selected_decisions"]),
            "verification_obligations": deepcopy(design_intent_revision["verification_obligations"]),
            "required_domain_roles": deepcopy(design_intent_revision["required_domain_roles"]),
            "source_traceability": deepcopy(design_intent_revision["source_traceability"]),
        })
        locked_contract = recovery_context.get("planning_contract") if recovery_context else None
        locked_revision_id = (
            locked_contract.get("design_intent_revision_id")
            if isinstance(locked_contract, dict)
            else None
        )
        if locked_revision_id and locked_revision_id != design_intent_revision["revision_id"]:
            raise DesignIntentError(
                "Recovery planning contract references a different DesignIntentRevision."
            )
        messages = _authoritative_design_intent_messages(design_intent_revision)
        progress(
            "Locked DesignIntentRevision "
            f"{design_intent_revision['revision_id']} "
            f"(schema {design_intent_revision['schema_version']}, "
            f"hash {design_intent_revision['content_hash']})"
        )
    elif recovery_context and isinstance(recovery_context.get("planning_contract"), dict) and recovery_context.get("planning_contract"):
        planning_context = deepcopy(recovery_context.get("planning_contract"))
        progress("Locked planning contract loaded for recovery")
    elif USE_PLANNING_PASS or synthesis_mode in {"model_authored", "reference_constrained"}:
        try:
            progress("Creating a model-authored functional contract", status="active")
            planning_context = plan_architecture_requirements(
                prompt_latest_user_message(messages),
                request_context={
                    "current_canvas": safe_canvas_for_generation(messages, canvas),
                    "recent_conversation": [
                        {
                            "role": str(message.get("role") or "user"),
                            "content": str(message.get("content") or ""),
                        }
                        for message in as_list(messages)[-8:]
                        if isinstance(message, dict)
                    ],
                },
            )
        except Exception as planning_error:
            print("ARCHITECTURE PLANNING PASS FAILED:", repr(planning_error))

    operation = normalize_architecture_operation(
        architecture_operation,
        current_architecture=current_architecture,
        recovery=bool(recovery_context),
    )
    existing_context = None
    if recovery_context and isinstance(recovery_context.get("current_architecture"), dict):
        existing_context = recovery_context.get("current_architecture")
    elif should_reuse_existing_architecture(operation, current_architecture):
        # Revision continuity is explicit request metadata, not a fragile
        # keyword check on the latest message.  Ordinary edits such as
        # "change the battery" must preserve unaffected architecture IDs and
        # evidence even when the user does not say "canvas".
        existing_context = current_architecture

    reference_bundle = {
        "index_version": "reference_architecture_index_v1",
        "reference_count": 0,
        "high_authority_count": 0,
        "topology_reference_count": 0,
        "grounded": False,
        "references": [],
        "policy": {"curated_manifest_only": True},
    }
    if ENABLE_REFERENCE_ARCHITECTURE_RETRIEVAL:
        try:
            progress("Retrieving approved reference architectures", status="active")
            reference_query = _planning_authority_summary(
                planning_context,
                prompt_latest_user_message(source_messages or messages),
            )
            reference_bundle = retrieve_reference_architectures(
                reference_query,
                planning_context,
                limit=ARCHITECTURE_REFERENCE_RESULT_LIMIT,
            )
            count = int(reference_bundle.get("reference_count") or 0)
            authority = int(reference_bundle.get("high_authority_count") or 0)
            progress(
                f"Retrieved {count} approved reference architecture{'s' if count != 1 else ''} ({authority} high-authority)"
            )
        except Exception as reference_error:
            print("ARCHITECTURE REFERENCE RETRIEVAL FAILED:", repr(reference_error))
            progress("Reference retrieval failed; continuing with deterministic validation", status="warning")
            reference_bundle["retrieval_error"] = type(reference_error).__name__

    reference_request_text = _planning_authority_summary(
        planning_context,
        prompt_latest_user_message(source_messages or messages),
    )
    if (
        synthesis_mode == "reference_constrained"
        and REQUIRE_REFERENCE_GROUNDING_FOR_COMMON_SYSTEMS
        and architecture_request_is_common_reference_domain(reference_request_text, planning_context)
        and not bool(reference_bundle.get("grounded"))
        and not ALLOW_UNGROUNDED_TOPOLOGY_CREATION
    ):
        progress(
            "No approved topology reference covers this common system; ungrounded generation is blocked",
            status="warning",
        )
        return _stamp_design_intent_authority(
            architecture_reference_grounding_failure_result(reference_bundle),
            design_intent_revision,
        )

    compiled_candidate = None
    pattern_selection = None
    if pattern_compiler_is_explicitly_enabled():
        progress("Selecting reference-backed deterministic architecture patterns", status="active")
        try:
            compiled_candidate, pattern_selection = compile_architecture_candidate_from_patterns(
                reference_request_text,
                planning_context=planning_context,
                recovery_context=recovery_context,
                reference_bundle=reference_bundle,
            )
        except Exception as compiler_error:
            print(
                "REFERENCE PATTERN COMPILER FAILED; "
                "FALLING BACK TO REFERENCE-CONSTRAINED MODEL GENERATION:",
                repr(compiler_error),
            )
            compiled_candidate = None

    if compiled_candidate is not None:
        progress("Deterministically synthesizing complete typed graph", status="active")
        parsed = compiled_candidate
        response_text = ""
        progress(
            f"Pattern compiler produced {len(as_list((parsed.get('architecture') or {}).get('components')))} components and {len(as_list((parsed.get('architecture') or {}).get('connections')))} connections"
        )
    else:
        progress("Building reference-constrained architecture prompt")
        prompt = build_architecture_prompt(
            messages,
            canvas,
            planning_context=planning_context,
            advisory_messages=source_messages,
            existing_architecture=existing_context,
            evidence_context=evidence_context,
            reference_bundle=reference_bundle,
            architecture_operation=operation,
        )
        if recovery_context:
            prompt += _architecture_recovery_prompt_suffix(recovery_context)

        progress("Calling Maverick to adapt the complete typed architecture from approved references", status="active")
        response_text = generate_architecture_candidate_text(
            prompt,
            purpose="architecture_recovery" if recovery_context else "generation",
            temperature=0.0,
            max_tokens=max(ARCHITECTURE_GENERATION_MAX_TOKENS, ARCHITECTURE_REPAIR_MAX_TOKENS) if recovery_context else ARCHITECTURE_GENERATION_MAX_TOKENS,
        )

        progress("Model response received")
        progress("Parsing architecture JSON", status="active")

        try:
            parsed = parse_architecture_json_or_retry(
                response_text,
                messages,
                canvas,
                planning_context,
                retry_base_prompt=prompt,
            )
        except Exception as first_error:
            print("FIRST JSON PARSE FAILED:", first_error)
            print("RAW LLM OUTPUT:")
            print(response_text)
            if looks_like_truncated_json(response_text):
                return _stamp_design_intent_authority(
                    architecture_incomplete_result(str(first_error), response_text),
                    design_intent_revision,
                )
            parsed = repair_architecture_json(response_text, str(first_error))
        progress("JSON parsed; salvaging schema")
        parsed = salvage_architecture_schema(parsed)
        schema_issues = validate_raw_architecture_schema(parsed)
        if schema_issues:
            log_architecture_block_state(True, None, response_text, "schema_invalid")
            print("ARCHITECTURE SCHEMA INVALID:")
            for issue in schema_issues:
                print("-", issue)

            if not ENABLE_SCHEMA_RETRY:
                return _stamp_design_intent_authority(
                    architecture_schema_invalid_result(schema_issues, "", response_text),
                    design_intent_revision,
                )

            print("RETRYING WITH SCHEMA-FIX PROMPT:")
            try:
                parsed, schema_retry_text = retry_architecture_schema_once(parsed, messages, canvas, schema_issues)
                parsed = salvage_architecture_schema(parsed)
                progress("Validating raw architecture schema")
                schema_issues = validate_raw_architecture_schema(parsed)
            except Exception as schema_retry_error:
                print("SCHEMA REPAIR RETRY FAILED:", repr(schema_retry_error))
                return _stamp_design_intent_authority(
                    architecture_schema_invalid_result(schema_issues, str(schema_retry_error), response_text),
                    design_intent_revision,
                )

            if schema_issues:
                print("FINAL ARCHITECTURE STILL NEEDS REVIEW:")
                for issue in schema_issues:
                    print("-", issue)
                return _stamp_design_intent_authority(
                    architecture_schema_invalid_result(schema_issues, "", schema_retry_text),
                    design_intent_revision,
                )

    progress("Normalizing architecture response")
    if isinstance(parsed.get("architecture"), dict):
        parsed_architecture = parsed["architecture"]
        if isinstance(planning_context, dict):
            parsed_architecture["planning_contract"] = deepcopy(planning_context)
        if not parsed_architecture.get("compiler_owned_topology"):
            parsed_architecture["compiler_owned_topology"] = False
            parsed_architecture["synthesis_mode"] = synthesis_mode
            parsed_architecture["topology_author"] = (
                "reference_constrained_generation_model"
                if synthesis_mode == "reference_constrained"
                else "maverick_generation_model"
            )
            parsed_architecture["architecture_authority_contract"] = (
                "Approved references constrain topology; the generation model performs bounded adaptation and deterministic code owns release validation."
                if synthesis_mode == "reference_constrained"
                else "The generation model owns topology; deterministic code validates representation and safety."
            )
        parsed_architecture.update(stamp_reference_provenance({}, reference_bundle))
    result = normalize_architecture_response(parsed)
    result = _stamp_design_intent_authority(result, design_intent_revision)
    if isinstance(result.get("architecture"), dict):
        result["architecture"]["architecture_operation"] = operation
        result["architecture"]["existing_infrastructure_reused"] = bool(existing_context)
        result["architecture"]["evidence_context_supplied"] = bool(compact_evidence_context(evidence_context))

    progress("Checking graph structure and validation rules", status="active")
    validation_started = time.monotonic()
    result, issues = validate_and_gate_architecture(result, messages)
    validation_elapsed = time.monotonic() - validation_started
    progress(f"Graph validation complete in {validation_elapsed:.1f}s")

    quality_report = evaluate_quality_with_final_gate_preview(
        result, issues, messages, model_contract=planning_context, gated_preview=result,
    ) if ENABLE_ARCHITECTURE_QUALITY_GATE else {
        "complete": True,
        "retry_recommended": False,
        "generation_retry_recommended": False,
        "release_allowed": True,
        "disposition": "accept",
        "score": 100,
        "failures": [],
        "warnings": [],
        "metrics": {},
    }
    (result.get("architecture") or {}).setdefault("candidate_quality", quality_report)

    def emit_working_snapshot(snapshot_result, snapshot_issues, stage, *, already_gated=False):
        if not callable(candidate_callback):
            return
        try:
            snapshot_architecture = (snapshot_result or {}).get("architecture") or {}
            reuse_gated = already_gated or bool(snapshot_architecture.get("electronic_gate_applied"))
            snapshot = deepcopy(snapshot_result) if reuse_gated else apply_design_gate(
                deepcopy(snapshot_result),
                deepcopy(as_list(snapshot_issues)),
                messages=messages,
            )
            snapshot_base_revision = None
            if recovery_context and isinstance(recovery_context.get("current_architecture"), dict):
                snapshot_base_revision = int(recovery_context["current_architecture"].get("architecture_revision") or 0)
            elif isinstance(current_architecture, dict):
                snapshot_base_revision = int(current_architecture.get("architecture_revision") or 0)
            snapshot = apply_candidate_release_contract(
                snapshot,
                base_revision=snapshot_base_revision,
                generation_attempts=[{"tier": "generation", "status": "active", "reason": stage}],
            )
            snapshot = _stamp_design_intent_authority(snapshot, design_intent_revision)
            snapshot = mark_streaming_candidate_unreleased(snapshot)
            snapshot_architecture = snapshot.get("architecture") or {}
            if snapshot_architecture.get("components"):
                candidate_callback(snapshot, stage=stage)
        except Exception as snapshot_error:
            print("WORKING ARCHITECTURE SNAPSHOT EMIT FAILED:", repr(snapshot_error))

    emit_working_snapshot(result, issues, "initial_candidate")

    quality_retry_attempts = (
        ARCHITECTURE_QUALITY_RETRY_MAX_ATTEMPTS
        if ENABLE_ARCHITECTURE_QUALITY_GATE and ENABLE_ARCHITECTURE_QUALITY_RETRY
        else 0
    )
    generation_retry_recommended = quality_report.get(
        "generation_retry_recommended",
        quality_report.get("retry_recommended"),
    )
    has_working_graph = architecture_result_has_substantial_graph(result)

    # The quality gate may request a bounded replacement even when a substantial
    # graph exists. That graph remains visible only as a streaming candidate;
    # it does not suppress regeneration or gain final release authority.
    should_run_quality_retry = should_run_quality_generation_retry(
        result,
        recommended=generation_retry_recommended,
        attempts=quality_retry_attempts,
        synthesis_mode=(result.get("architecture") or {}).get("synthesis_mode") or synthesis_mode,
    )
    if (
        generation_retry_recommended
        and quality_retry_attempts
        and has_working_graph
        and not should_run_quality_retry
    ):
        print(
            "ARCHITECTURE FULL GENERATION RETRY DEFERRED:",
            "substantial working graph retained for closure",
            f"score={quality_report.get('score')}",
            f"disposition={quality_report.get('disposition')}",
        )
        progress(
            "Working architecture retained; full regeneration deferred to explicit recovery",
            status="warning",
        )
        architecture = result.get("architecture") or {}
        architecture.setdefault("generation_repair_history", []).append({
            "tier": "quality_retry",
            "status": "deferred",
            "reason": "A substantial working graph exists; continue deterministic closure before any full regeneration.",
        })

    if should_run_quality_retry:
        # A full quality-regeneration used to create and pre-validate a second
        # graph outside the repair state machine.  That made replacement
        # candidates bypass the same deterministic closure applied to the
        # initial graph.  Defer this request to the canonical closure engine:
        # smaller repair tiers run first, and its full-isolated tier will
        # generate a replacement only if structural blockers still require it.
        architecture = result.get("architecture") or {}
        architecture.setdefault("generation_repair_history", []).append({
            "tier": "quality_retry",
            "status": "deferred_to_candidate_closure",
            "reason": (
                "All replacement candidates must enter the shared candidate-closure engine; "
                "full regeneration is available there after deterministic, constrained, and scoped repair tiers."
            ),
        })
        progress(
            "Quality regeneration deferred to canonical candidate closure",
            status="warning",
        )

    release_allowed = quality_report.get(
        "release_allowed",
        quality_report.get("complete"),
    )
    if ENABLE_ARCHITECTURE_QUALITY_GATE and not release_allowed:
        print(
            "ARCHITECTURE QUALITY GATE HELD CANDIDATE FOR CLOSURE:",
            f"score={quality_report.get('score')}",
            f"disposition={quality_report.get('disposition')}",
        )
        for failure in quality_report.get("failures") or []:
            print("-", failure.get("code"), failure.get("message"))
        # A substantial graph continues into deterministic closure and bounded
        # repair on an isolated candidate branch. Only absent/unusable output
        # becomes a generation failure shell.
        if not architecture_result_has_substantial_graph(result):
            return _stamp_design_intent_authority(
                architecture_quality_incomplete_result(quality_report, selected_result=result),
                design_intent_revision,
            )

    if ENABLE_ARCHITECTURE_QUALITY_GATE and not quality_report.get("complete"):
        print(
            "ARCHITECTURE QUALITY GATE CONTINUING ISOLATED CANDIDATE REPAIR:",
            f"score={quality_report.get('score')}",
            f"disposition={quality_report.get('disposition')}",
        )
        for failure in quality_report.get("failures") or []:
            print("-", failure.get("code"), failure.get("message"))

    # One canonical candidate-closure engine owns every automatic recovery tier.
    # Replacement-producing operations return a raw candidate to this loop; none
    # of them is allowed to validate once and terminate independently.
    alternate_reference_exclusions = set()

    def _closure_constrained_patch(current_candidate, blocker_subset, _context):
        return repair_architecture_with_patch(
            result=deepcopy(current_candidate),
            issues=blocker_subset,
            messages=messages,
            canvas=canvas,
        )

    def _closure_subsystem_regeneration(current_candidate, blocker_subset, _context):
        current_architecture_candidate = (current_candidate.get("architecture") or {})
        compiler_owned = bool(current_architecture_candidate.get("compiler_owned_topology"))
        if compiler_owned:
            compiler = _pattern_compiler_api()
            selection = compiler.deterministic_pattern_selection(
                _planning_authority_summary(
                    planning_context,
                    prompt_latest_user_message(source_messages or messages),
                ),
                planning_context,
            )
            regenerated = compiler.compile_pattern_architecture(
                _planning_authority_summary(
                    planning_context,
                    prompt_latest_user_message(source_messages or messages),
                ),
                selection,
                planning_contract=planning_context,
            )
            architecture = regenerated.get("architecture") or {}
            architecture["compiler_owned_topology"] = True
            architecture["synthesis_mode"] = synthesis_mode
            architecture["topology_author"] = "deterministic_reference_pattern_compiler"
            architecture.update(stamp_reference_provenance({}, reference_bundle))
            return regenerated
        if not _context.consume_model_calls(1):
            raise RuntimeError("global model-call recovery budget exhausted before subsystem regeneration")
        return regenerate_model_authored_topology(
            messages=messages,
            canvas=canvas,
            planning_context=planning_context,
            current_result=current_candidate,
            topology_issues=blocker_subset,
            advisory_messages=source_messages,
            existing_architecture=existing_context,
            evidence_context=evidence_context,
            reference_bundle=reference_bundle,
            architecture_operation=operation,
        )

    def _closure_alternate_reference_regeneration(current_candidate, blocker_subset, _context):
        nonlocal reference_bundle
        if synthesis_mode != "reference_constrained" or ARCHITECTURE_REFERENCE_RETRY_MAX_ATTEMPTS <= 0:
            raise ValueError("alternate reference regeneration is unavailable")
        current_reference_ids = [
            str(item.get("reference_id") or "")
            for item in as_list(reference_bundle.get("references"))
            if isinstance(item, dict) and item.get("reference_id")
        ]
        for reference_id in current_reference_ids:
            alternate_reference_exclusions.add(reference_id)
        alternate_bundle = retrieve_reference_architectures(
            _planning_authority_summary(
                planning_context,
                prompt_latest_user_message(source_messages or messages),
            ),
            planning_context,
            limit=ARCHITECTURE_REFERENCE_RESULT_LIMIT,
            exclude_reference_ids=alternate_reference_exclusions,
        )
        if not as_list(alternate_bundle.get("references")):
            raise ValueError("no alternate approved reference architecture remains")
        if bool((current_candidate.get("architecture") or {}).get("compiler_owned_topology")):
            regenerated, selection = compile_architecture_candidate_from_patterns(
                _planning_authority_summary(
                    planning_context,
                    prompt_latest_user_message(source_messages or messages),
                ),
                planning_context=planning_context,
                recovery_context=recovery_context,
                reference_bundle=alternate_bundle,
            )
            if regenerated is None:
                raise ValueError("alternate approved references did not map to a supported pattern")
            (regenerated.get("architecture") or {})["alternate_reference_selection"] = deepcopy(selection)
        else:
            if not _context.consume_model_calls(1):
                raise RuntimeError("global model-call recovery budget exhausted before alternate-reference regeneration")
            regenerated = regenerate_model_authored_topology(
                messages=messages,
                canvas=canvas,
                planning_context=planning_context,
                current_result=current_candidate,
                topology_issues=blocker_subset,
                advisory_messages=source_messages,
                existing_architecture=existing_context,
                evidence_context=evidence_context,
                reference_bundle=alternate_bundle,
                architecture_operation=operation,
            )
        (regenerated.get("architecture") or {}).update(stamp_reference_provenance({}, alternate_bundle))
        reference_bundle = alternate_bundle
        return regenerated

    def _closure_full_isolated_regeneration(current_candidate, blocker_subset, _context):
        isolated_quality = deepcopy(
            (current_candidate.get("architecture") or {}).get("candidate_quality")
            or quality_report
            or {}
        )
        isolated_quality["release_allowed"] = False
        isolated_quality["complete"] = False
        isolated_quality["authoritative_structural_issues"] = deepcopy(blocker_subset)
        isolated_quality["post_gate_structural_blockers"] = deepcopy(blocker_subset)
        isolated_prompt = build_quality_retry_prompt(
            messages,
            canvas,
            planning_context,
            current_candidate,
            isolated_quality,
            advisory_messages=source_messages,
            existing_architecture=None,
            evidence_context=evidence_context,
            reference_bundle=reference_bundle,
            architecture_operation="new",
        )
        if not _context.consume_model_calls(1):
            raise RuntimeError("global model-call recovery budget exhausted before full isolated regeneration")
        isolated_text = generate_architecture_candidate_text(
            isolated_prompt,
            purpose="architecture_full_isolated_regeneration",
            temperature=0.0,
            max_tokens=ARCHITECTURE_QUALITY_RETRY_MAX_TOKENS,
        )
        isolated_candidate = parse_quality_retry_candidate(
            isolated_text,
            messages,
            canvas,
            planning_context,
            retry_base_prompt=isolated_prompt,
        )
        if isolated_candidate is None:
            raise ValueError("Full isolated regeneration did not return a valid architecture.")
        architecture = isolated_candidate.get("architecture") or {}
        architecture["compiler_owned_topology"] = False
        architecture["synthesis_mode"] = synthesis_mode
        architecture["topology_author"] = (
            "reference_constrained_generation_model"
            if synthesis_mode == "reference_constrained"
            else "maverick_generation_model"
        )
        architecture.update(stamp_reference_provenance({}, reference_bundle))
        return isolated_candidate

    def _closure_auditor_repair(current_candidate, blocker_subset, _context):
        if not ENABLE_ARCHITECTURE_FINAL_AUDITOR_RECOVERY:
            raise ValueError("automatic final auditor recovery is disabled")
        # Imported lazily so the architecture core remains usable in pure
        # validation/test environments that do not load Flask. The auditor is
        # only a candidate producer here; close_architecture_candidate always
        # re-normalizes and authoritatively revalidates its output.
        from auditor import resolve_safe_issues

        # RecoveryContext is the authority for the best working candidate. A
        # later regeneration may be valid but score worse than an earlier graph;
        # final-mile auditor recovery must start from the best retained graph, not
        # merely whichever candidate happened to be evaluated last.
        auditor_source = deepcopy(_context.best_candidate or current_candidate)
        auditor_blockers = deepcopy(_context.best_issues or blocker_subset)
        current_architecture_candidate = deepcopy(auditor_source.get("architecture") or {})
        base_revision = int(
            current_architecture_candidate.get("base_architecture_revision")
            or current_architecture_candidate.get("architecture_revision")
            or 1
        )
        audit_result = resolve_safe_issues(
            current_architecture_candidate,
            design_revision=max(1, base_revision),
            open_issues=auditor_blockers,
            existing_evidence=as_list(current_architecture_candidate.get("evidence_records")),
            allow_model_assist=True,
        )
        audited_architecture = deepcopy(audit_result.get("architecture") or {})
        if not audited_architecture.get("components"):
            raise ValueError("architecture auditor did not return a usable candidate")
        # Auditor-internal revision increments are transaction-local. This graph
        # is still only a working candidate until the outer zero-blocker release
        # contract commits exactly once.
        audited_architecture["base_architecture_revision"] = base_revision
        audited_architecture["architecture_revision"] = int(
            current_architecture_candidate.get("architecture_revision") or base_revision
        )
        audited_architecture["automatic_auditor_recovery"] = {
            "invoked": True,
            "initial_blocker_count": int(audit_result.get("initial_blocker_count") or len(auditor_blockers)),
            "reported_final_blocker_count": int(
                audit_result.get("final_blocker_count")
                if audit_result.get("final_blocker_count") is not None
                else len(as_list(audit_result.get("remaining_issues")))
            ),
            "validator_authoritative": True,
        }
        audited = deepcopy(auditor_source)
        audited["architecture"] = audited_architecture
        return audited

    shared_recovery_context = RecoveryContext(
        max_model_calls=ARCHITECTURE_RECOVERY_MAX_MODEL_CALLS,
        max_regenerations=ARCHITECTURE_RECOVERY_MAX_REGENERATIONS,
        max_deterministic_iterations=ARCHITECTURE_RECOVERY_MAX_DETERMINISTIC_ITERATIONS,
        max_seconds=ARCHITECTURE_RECOVERY_MAX_SECONDS,
    )
    final_result, final_issues, unified_recovery_history, shared_recovery_context = close_architecture_candidate(
        result,
        messages,
        recovery_context=shared_recovery_context,
        progress=progress,
        snapshot_callback=lambda snapshot, snapshot_issues, stage: emit_working_snapshot(
            snapshot, snapshot_issues, stage, already_gated=True,
        ),
        constrained_patch=_closure_constrained_patch if ENABLE_VALIDATION_REPAIR else None,
        subsystem_regeneration=_closure_subsystem_regeneration,
        alternate_reference_regeneration=(
            _closure_alternate_reference_regeneration
            if synthesis_mode == "reference_constrained" and ARCHITECTURE_REFERENCE_RETRY_MAX_ATTEMPTS > 0
            else None
        ),
        full_isolated_regeneration=_closure_full_isolated_regeneration,
        auditor_repair=_closure_auditor_repair if ENABLE_ARCHITECTURE_FINAL_AUDITOR_RECOVERY else None,
        initial_issues=issues,
        initial_already_gated=True,
    )
    repair_guard_history = [
        deepcopy(item) for item in unified_recovery_history
        if isinstance(item, dict) and item.get("tier") not in {"deterministic_closure", "candidate_closure"}
    ]
    closure_history = [
        deepcopy(item) for item in unified_recovery_history
        if isinstance(item, dict) and item.get("tier") in {"deterministic_closure", "candidate_closure"}
    ]
    final_architecture_for_history = final_result.get("architecture") or {}
    if repair_guard_history:
        final_architecture_for_history.setdefault("repair_guard_history", []).extend(deepcopy(repair_guard_history))
    final_architecture_for_history["recovery_context"] = {
        "total_model_calls": shared_recovery_context.total_model_calls,
        "regeneration_count": shared_recovery_context.regeneration_count,
        "deterministic_iterations": shared_recovery_context.deterministic_iterations,
        "auditor_invocations": shared_recovery_context.auditor_invocations,
        "recovery_state": shared_recovery_context.recovery_state,
        "blocker_history": deepcopy(shared_recovery_context.blocker_history),
        "graph_hashes": deepcopy(shared_recovery_context.graph_hashes),
        "repeated_root_signatures": deepcopy(shared_recovery_context.repeated_root_signatures),
        "elapsed_recovery_tier": shared_recovery_context.elapsed_recovery_tier,
        "stop_reason": shared_recovery_context.stop_reason,
        "best_candidate_score": (
            shared_recovery_context.best_score.as_dict()
            if shared_recovery_context.best_score is not None
            else {}
        ),
    }
    # Reconcile the exact final graph one last time before deciding release.
    # RecoveryContext intentionally tracks best candidates and historical issue
    # sets independently; a later deterministic mutation can therefore leave
    # ``final_issues`` describing an older graph.  Never manufacture a working
    # failure from historical findings when the graph now validates clear.
    # The authoritative validator result for this exact graph replaces, rather
    # than merges with, the historical closure issue list.
    final_result, final_issues = reconcile_final_release_authority(
        final_result,
        historical_issues=final_issues,
        messages=messages,
    )
    final_architecture = final_result.get("architecture") or {}
    final_blockers = as_list(final_architecture.get("structural_blockers"))
    final_quality = final_architecture.get("candidate_quality") or quality_report
    final_components = as_list(final_architecture.get("components"))
    final_connections = as_list(final_architecture.get("connections"))
    # A useful candidate may be streamed while Maverick repairs it, but it is
    # never released as the completed architecture unless structural blockers
    # reach zero. An empty/disconnected candidate is a distinct generation
    # failure and is handled first so diagnostics remain precise.
    fundamentally_incomplete = architecture_result_is_fundamentally_incomplete(final_result)
    if fundamentally_incomplete:
        failure_report = deepcopy(final_quality or {})
        failure_report["release_allowed"] = False
        failure_report["disposition"] = "generation_failed"
        failure_report.setdefault("metrics", {})["structural_blocker_count"] = len(final_blockers)
        failure_report["authoritative_structural_issues"] = final_blockers
        failed = architecture_quality_incomplete_result(failure_report)
        failed["failure_type"] = "generation_failed"
        failed["generation_failure_reason"] = "fundamentally_incomplete_candidate"
        failed["design_status"] = "generation_failed"
        failed["retryable"] = False
        failed["commit_allowed"] = False
        failed["message"] = "Maverick could not produce a usable architecture after bounded validation and repair. The active project remains unchanged."
        failed_architecture = failed.get("architecture") or {}
        failed_architecture["failure_type"] = "generation_failed"
        failed_architecture["generation_failure_reason"] = "fundamentally_incomplete_candidate"
        failed_architecture["design_status"] = "generation_failed"
        failed_architecture["retryable"] = False
        failed_architecture["commit_allowed"] = False
        return _stamp_design_intent_authority(failed, design_intent_revision)

    # final_issues and structural_blockers now come from the same authoritative
    # pass.  Use the graph-stamped ledger as the release authority; historical
    # issue arrays are diagnostics only.
    remaining_release_blockers = as_list(final_architecture.get("structural_blockers"))
    if remaining_release_blockers:
        generation_attempts = [
            *deepcopy(repair_guard_history),
            *deepcopy(closure_history),
        ]
        progress(
            "Zero-blocker release contract not reached; preserving the best working candidate on the canvas while the canonical revision and downstream artifacts remain unchanged",
            status="warning",
        )
        failure_base_revision = None
        if recovery_context and isinstance(recovery_context.get("current_architecture"), dict):
            failure_base_revision = int(recovery_context["current_architecture"].get("architecture_revision") or 0)
        elif isinstance(current_architecture, dict):
            failure_base_revision = int(current_architecture.get("architecture_revision") or 0)
        failed = architecture_zero_blocker_failure_result(
            final_result,
            remaining_release_blockers,
            generation_attempts=generation_attempts,
            stop_reason=shared_recovery_context.stop_reason,
            base_revision=failure_base_revision,
        )
        return _stamp_design_intent_authority(failed, design_intent_revision)

    # Downstream artifacts consume the canonical architecture schema, not only
    # the legacy electrical/display projection. Finalize that authority exactly
    # once after all graph mutation and validation have reached their fixed
    # point, then let the shared release contract decide buildability from the
    # merged legacy + canonical blocker ledger.
    final_result = finalize_generated_architecture_canonical_authority(
        final_result,
        messages,
    )

    base_revision = None
    if recovery_context and isinstance(recovery_context.get("current_architecture"), dict):
        base_revision = int(recovery_context["current_architecture"].get("architecture_revision") or 0)
    elif isinstance(current_architecture, dict):
        base_revision = int(current_architecture.get("architecture_revision") or 0)
    generation_attempts = [
        *deepcopy(repair_guard_history),
        *deepcopy(closure_history),
    ]
    final_result = apply_candidate_release_contract(
        final_result,
        base_revision=base_revision,
        generation_attempts=generation_attempts,
    )
    final_architecture = final_result.get("architecture") or {}
    if not final_architecture.get("commit_allowed"):
        # Defensive fail-closed guard. The zero-blocker check above should make
        # this unreachable, but no downstream artifact should receive a graph
        # rejected by the canonical release contract.
        failed = architecture_zero_blocker_failure_result(
            final_result,
            as_list(final_architecture.get("structural_blockers")),
            generation_attempts=generation_attempts,
            stop_reason="global_repair_budget_exhausted",
            base_revision=base_revision,
        )
        return _stamp_design_intent_authority(failed, design_intent_revision)
    _stamp_recovery_state(final_result, CANONICAL_READY, in_progress=False)
    # Canonical promotion is atomic: stale blocker/recovery state from an
    # earlier working candidate must not survive in a released response.
    final_architecture = final_result.setdefault("architecture", {})
    final_architecture["structural_blockers"] = []
    final_architecture["structural_blocker_count"] = 0
    final_architecture["blocked"] = False
    final_architecture["recovery_exhausted"] = False
    final_architecture["automatic_repair_in_progress"] = False
    final_architecture["repair_in_progress"] = False
    final_architecture["recovery_state"] = CANONICAL_READY
    final_architecture["design_status"] = "buildable_unverified"
    final_architecture["candidate_state"] = "buildable_unverified"
    final_architecture["lifecycle_state"] = "buildable_unverified"
    final_architecture.pop("failed_blockers", None)
    final_architecture.pop("generation_failure_reason", None)
    final_architecture.pop("working_candidate_summary", None)
    final_result["structural_blockers"] = []
    final_result["build_breaking_issue_count"] = 0
    final_result["recovery_exhausted"] = False
    final_result["automatic_repair_in_progress"] = False
    final_result["repair_in_progress"] = False
    final_result["recovery_state"] = CANONICAL_READY
    final_result["design_status"] = "buildable_unverified"
    final_result["candidate_state"] = "buildable_unverified"
    final_result["lifecycle_state"] = "buildable_unverified"
    final_result.pop("unresolved_blockers", None)
    final_result.pop("generation_failure_reason", None)
    final_result.pop("working_candidate_summary", None)
    progress("0 blockers — committing", status="done")
    return _stamp_design_intent_authority(final_result, design_intent_revision)
