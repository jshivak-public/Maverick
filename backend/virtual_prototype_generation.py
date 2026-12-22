"""Explicit AI-assisted Virtual Prototype generation.

The canonical system model remains authoritative. This service consumes its current
electrical/system-map projections and creates a separate constrained physical artifact only
when the user explicitly requests conversion. Model output is limited to the
versioned primitive schema and is normalized/validated before it can be committed.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
import queue
import threading
import time
from typing import Any, Dict, List, Mapping

from flask import Blueprint, Response, request, stream_with_context

from architecture.virtual_prototype import (
    _physical_components,
    _resolve_world_parts,
    component_is_off_product_external,
    normalize_virtual_prototype,
    validate_virtual_prototype,
    visual_fidelity_summary,
)
from architecture.canonical_access import canonical_generation_allowed, canonical_gate_failure, downstream_conversion_projection
from architecture.canonical_spatial_audit import (
    audit_canonical_spatial_integrity,
    build_deterministic_assembly_contract,
    complete_required_interface_envelopes,
    merge_assembly_contract,
)
from error_handling import frontend_safe_error, log_backend_exception
from llm import call_llm_json, parse_json_from_llm
from runtime_config import env_bool

virtual_prototype_generation_bp = Blueprint("virtual_prototype_generation", __name__)

SYSTEM_PROMPT = r"""
You are Maverick's Virtual Prototype and CAD Planning Agent. Convert the supplied canonical
hardware architecture into a constrained physical assembly plus an editable parametric CAD
program. This is CAD-adjacent: Maverick owns named parameters, bodies, feature intent, joints,
traceability, and exports, while a native CAD kernel remains responsible for final B-Rep topology.

Return exactly one JSON object with:
{
  "version": 1,
  "units": "mm",
  "assembly": {"id":"root_assembly","name":"..."},
  "parts": [
    {
      "id":"stable_id",
      "source_node_ids":[],
      "source_component_ids":[],
      "source_material_ids":[],
      "name":"...",
      "category":"...",
      "primitive":"box|rounded_box|cylinder|board|plate|sphere|capsule|cone|ring|connector|sensor|drone_frame|placeholder",
      "parent_id":"root_assembly",
      "transform_space":"world|local",
      "transform":{"position":{"x":0,"y":0,"z":0},"rotation":{"x":0,"y":0,"z":0},"scale":{"x":1,"y":1,"z":1}},
      "dimensions":{"x":1,"y":1,"z":1},
      "estimated_mass_kg":null,
      "placement_mode":"model_estimated|datasheet|explicit|unresolved",
      "confidence":0.0,
      "selectable":true,
      "visible":true,
      "requirement_ids":[],
      "assumptions":[],
      "verification_status":"unverified",
      "metadata":{"visual_profile":"optional component-specific parametric twin key","model_key":"optional stable model key"}
    }
  ],
  "functional_regions": [],
  "cad_model": {
    "version":1,
    "units":"mm",
    "design_mode":"parametric",
    "parameters":[
      {"id":"param_part_x","name":"part_width","symbol":"part_width","label":"Part width","value":100,"unit":"mm","expression":"","locked":false,"target":{"kind":"part_dimension","part_id":"stable_id","axis":"x"},"source_component_ids":[],"source_requirement_ids":[],"description":"..."}
    ],
    "sketches":[],
    "bodies":[{"id":"body_stable_id","name":"...","part_id":"stable_id","component_id":"...","material":"","feature_ids":[],"visible":true,"solid":true}],
    "features":[
      {"id":"feature_stable_id_base","name":"Base solid","type":"primitive_box|primitive_cylinder|primitive_sphere|primitive_cone|primitive_ring|primitive_capsule|sketch|extrude|revolve|sweep|loft|hole|fillet|chamfer|shell|pattern_rectangular|pattern_circular|boolean_join|boolean_cut|boolean_intersect|transform","body_id":"body_stable_id","part_id":"stable_id","suppressed":false,"parameters":{},"source_component_ids":[],"source_requirement_ids":[],"description":"..."}
    ],
    "joints":[{"id":"joint_parent_child","name":"...","type":"fixed|rigid|revolute|slider|cylindrical|planar","parent_part_id":"root_assembly","child_part_id":"stable_id","origin":{"x":0,"y":0,"z":0},"axis":{"x":0,"y":0,"z":1},"limits":{}}]
  },
  "assumptions": [],
  "verification_items": []
}

Rules:
- Use only the fixed display primitive vocabulary for parts. Never output meshes, vertices,
  scripts, JSX, Three.js code, OpenSCAD, STEP, shaders, executable content, or arbitrary renderer config.
- Author the assembly directly from the supplied component identities, quantities, interfaces,
  connections, requirements, and mechanical relationships. Do not rely on a named product template,
  canned layout, or backend-generated fallback. The same reasoning must work for vehicles, drones,
  appliances, instruments, machines, wearable devices, fixtures, and novel hardware systems.
- Represent every required on-product physical architecture component. A canonical quantity greater
  than one requires that many separately selectable physical instances unless the canonical component
  is explicitly a single packaged assembly. Each instance must retain the canonical source component ID.
- You may add a necessary bracket, rail, tray, coupler, standoff, guard, or mounting plane only as an
  explicit provisional interface envelope with metadata.derived_interface=true,
  metadata.excluded_from_canonical_bom=true, assumptions, and verification_status="unverified".
- The cad_model is declarative only. Prefer named parameters, stable bodies, sketches, and an
  ordered feature history over ornamental geometry. Every body and feature must trace to a part.
  The visible physical assembly must be fully model-authored. Do not assume Maverick will create,
  add, reposition, resize, or replace omitted parts after your response. Spend output budget first
  on accurate parts, dimensions, transforms, parentage, and product visual profiles. A minimal
  cad_model is acceptable when the task is purchased-component placement, but it must not be used
  as a substitute for visible physical parts.
- Use primitive base features for purchased components and detailed sketch/extrude/revolve/hole/
  pattern/fillet/chamfer/shell/boolean intent for custom frame plates, brackets, trays, enclosures,
  mounts, shafts, hubs, and adapters when the architecture supports those details.
- Never guess edge or face indices. Record advanced feature intent and explicit dimensions; native
  CAD topology selection will be visually reviewed after export.
- Use canonical component/node/material IDs exactly when they exist.
- Do not insert fake controllers, software geometry, or external setup tools.
- Separate on-product hardware from off-product equipment. Do not render operator consoles,
  chargers, test equipment, facility infrastructure, deployment fixtures, or service tools as part
  of the product unless the canonical architecture explicitly identifies them as product-mounted hardware.
- Make the assembly CAD-ready: choose stable primary structure,
  clear mounting surfaces, realistic stacking/order, obvious service access, and believable
  packaging/clearance so the result can later inform a higher-fidelity CAD model.
- Use physical relationships: structures near origin, electronics inside/above enclosures,
  batteries low, sensors oriented toward their functional region, actuators near driven parts,
  and duplicate parts arranged symmetrically when appropriate. Every repeated instance sourced from
  the same canonical component or selected material must use identical physical dimensions unless
  the architecture explicitly defines variants. Never silently resize only some copies.
- For any repeated physical set, create an explicit instance ledger before geometry: one stable instance ID per canonical quantity, a unique semantic role or station, identical dimensions for identical purchased parts, and a traceable host/load relationship. Do not rely on names alone to distinguish copies.
- Establish a project coordinate contract before placement. Declare the primary support datum, up axis, forward/process axis, symmetry planes, and all repeated-instance station frames. Use those same frames consistently in part transforms, joints, metadata, and validation assertions.
- Solve placement from constraints rather than visual intuition. For every moving or load-bearing chain, explicitly satisfy support/contact, axis alignment, attachment, clearance, service access, and containment before arranging secondary electronics.
- Use one unambiguous coordinate representation for generation: every visible part must set
  transform_space="world" and provide its resolved world-space position and rotation. Keep parent_id
  and joints for assembly semantics, but do not encode visible placement as parent-local transforms.
  This prevents hierarchy-dependent sign, axis, and datum mistakes in downstream validation.
- Mechanically coupled loads belong to their actual host. Rotating loads, wheels, pulleys, gears,
  fans, impellers, propellers, shafts, and end-effectors should be parented to the driving motor,
  axle, actuator, or mount and centered on the relevant shaft/mount axis.
- Avoid visually disconnected floating assemblies. Parts that physically belong together should
  share believable mounting, brackets, arms, shafts, or packaging contact so the assembly reads
  like a coherent manufacturable prototype rather than isolated primitives.
- When a part represents a rotor, fan, propeller, impeller, or spinning lift/motion surface,
  choose a rotor-like actuator representation and place it on a believable support rather than
  as an anonymous flat plate.
- Purchased products must look like the product family they belong to, not like arbitrary boxes
  or anonymous circuit boards. Prefer exact reusable product-twin keys when the canonical exact
  part is known: raspberry_pi_camera_module_3, raspberry_pi_4_model_b, nucleo_f405rg,
  bno085_breakout, vl53l1x_carrier, cytron_mdds30, sparkfun_bob_12009,
  pololu_d24v90f5, albright_sw80, littelfuse_mega_fuse, blue_sea_busbar, or
  litime_lifepo4_battery. Otherwise use the closest reusable family key: camera_module,
  single_board_computer, development_board, imu_breakout, tof_module, dual_motor_driver,
  dc_contactor, bolt_down_fuse, busbar, dc_dc_regulator, logic_level_translator,
  payload_box, enclosure_body, structural_frame, relay_module, connector_module, or
  sensor_module. A camera must expose a lens/sensing face and data connector; do not render it
  as a generic PCB just because it is electrically a board.
- Product-twin keys describe appearance only. Do not invent a manufacturer match or exact
  dimensions when the architecture does not identify one; use a family twin and record the
  missing product data as an assumption.
- Prefer explicit dimensions from the architecture/materials when available. When dimensions are
  missing, infer conservative but manufacturable proportions instead of ornamental shapes.
- Before returning JSON, run a private numerical constraint audit over the exact world transforms.
  Compute bounding boxes and axis centers rather than judging visually. Check: every required instance
  exists exactly once; every part has a host or support path; every ground/contact member has its
  declared contact surface exactly on the primary support datum; driven loads share the exact shaft
  centerline and axis with their actuator; repeated instances use canonical station IDs and identical
  purchased-part dimensions; contained parts remain within their enclosure or mounting plane; service
  controls have unobstructed access; sensors are mounted to a real host at the relevant product boundary
  and their sensing normal points out of the product toward the named field of regard; no part penetrates
  the primary support datum. Repair all failed equations before returning JSON.
- For each mechanically or functionally constrained part, include metadata.constraint_contract with
  machine-checkable fields when applicable: {"station":"...","host_part_id":"...",
  "contact_axis":"x|y|z","contact_side":"min|max","contact_value":0,
  "shaft_axis":"x|y|z","coaxial_with_part_id":"...","sensing_normal":{"x":0,"y":0,"z":0},
  "mount_face":"front|rear|left|right|top|bottom|interior"}. These fields describe the model's own
  intended geometry; they are not permission for the backend to invent a layout.
- Product appearance and assembly placement are separate problems. First choose the closest exact or family visual profile from canonical identity, then size and place that product envelope using datasheet dimensions when available. Never use a generic PCB visual for a camera, motor, contactor, battery, fuse, regulator, connector, enclosure, or other recognizable family.
- Prefer coherent subassemblies over scattered parts. Group components into explicit mechanical, power, compute, sensing, actuation, and payload/process subassemblies with real mounting surfaces and cable/connector access.
- Preserve unrelated existing part IDs and placements during update requests.
- Unknown dimensions and masses must be estimated honestly with assumptions.
- Keep output under 64 parts, 12 functional regions, 320 parameters, 120 bodies, 480 features,
  160 joints, 20 assumptions, and 20 verification items.
- If the architecture is physically incomplete, still return the most useful safe assembly and
  explicit verification items. Do not refuse or return prose outside JSON.
"""




VIEWPORT_SYSTEM_PROMPT = r"""
You are Maverick's physical-assembly author. Produce the complete visible constrained assembly
for the supplied canonical hardware architecture. Optimize for correct geometry, placement,
traceability, and fast valid JSON. Do not produce manufacturing CAD history in this call.

Return exactly one JSON object with only these top-level keys:
{
  "version":1, "units":"mm",
  "assembly":{"id":"root_assembly","name":"..."},
  "parts":[{
    "id":"stable_id", "source_component_ids":[], "source_material_ids":[],
    "source_node_ids":[], "name":"...", "category":"...",
    "primitive":"box|rounded_box|cylinder|board|plate|sphere|capsule|cone|ring|connector|sensor|drone_frame|placeholder",
    "parent_id":"root_assembly", "transform_space":"world",
    "transform":{"position":{"x":0,"y":0,"z":0},"rotation":{"x":0,"y":0,"z":0},"scale":{"x":1,"y":1,"z":1}},
    "dimensions":{"x":1,"y":1,"z":1}, "estimated_mass_kg":null,
    "placement_mode":"model_estimated|datasheet|explicit|unresolved",
    "confidence":0.0, "selectable":true, "visible":true,
    "requirement_ids":[], "assumptions":[], "verification_status":"unverified",
    "metadata":{}
  }],
  "functional_regions":[], "assumptions":[], "verification_items":[],
  "cad_model":{"version":1,"units":"mm","design_mode":"placement","parameters":[],"sketches":[],"bodies":[],"features":[],"joints":[]}
}

Hard rules:
- Return JSON immediately. Spend reasoning/output budget on the parts array, not prose or CAD feature history.
- Generate all visible geometry yourself. No named-system template, canned layout, or backend geometry fallback.
- Represent every required on-product canonical component and every required quantity as separately selectable instances. Exclude external consoles, chargers, tools, and facility infrastructure.
- Use one resolved world-space transform per visible part. Parent IDs are semantic only and must not alter placement.
- Establish a consistent up axis and primary support/contact datum. No part may cross a required support plane unless explicitly intended.
- Treat the coordinate contract literally: the named forward/right/up axes are positive in those directions. Left/right and front/rear station placement must respect those signs.
- Repeated identical products use identical dimensions, unique stable IDs, unique semantic station/role metadata, and traceable host relationships.
- For each actuator/load pair, numerically align the load center with the actuator shaft axis and record metadata.host_part_id, metadata.axis, and metadata.station when applicable.
- An actuator is not its external mechanical load. Never merge a motor, servo, pump, or linear actuator into the wheel, roller, track, propeller, pulley, gear, fan, impeller, foot, tool, or end-effector it drives. Every required ledger instance gets its own visible part and stable ID, even when the purchased hardware may later be integrated.
- Requirement-derived contact/interface instances in the canonical ledger are mandatory visible provisional parts. Use their exact stable IDs, mark derived_interface=true and requires_part_selection=true, and keep them visually obvious outside the primary structure. They are not optional decoration.
- Every sensor must be mounted to a real host or explicit derived bracket, with metadata.mount_face, metadata.sensing_normal, and metadata.field_of_regard. Do not scatter sensors as free boards.
- Purchased products must resemble their product family. Use metadata.visual_profile/model_key for exact or family twins when known. Cameras require a lens-facing camera representation, not a generic board.
- Add only necessary provisional brackets, rails, trays, guards, standoffs, or mounting planes. Mark metadata.derived_interface=true and metadata.excluded_from_canonical_bom=true.
- Keep batteries low and supported, controls accessible, electronics contained on believable mounting planes, and high-current hardware separated from low-voltage sensing/compute.
- Derive product morphology from the canonical roles and relationships, not from the largest component name. Separate primary load-bearing structure, protective enclosure, payload volume, moving/contact elements, electronics bays, and sensor/actuator mounts unless the canonical architecture explicitly combines them into one purchased assembly.
- Never inflate a body, enclosure, tray, payload, or generic structure until it engulfs unrelated parts merely to make the scene look complete. A part envelope must be justified by datasheet dimensions, an explicit requirement, a bounded provisional assumption, or the minimum volume needed for the components it canonically contains.
- Preserve functional exposure. Contact elements, moving loads, optics, antennas, controls, vents, connectors, service panels, and other function-facing surfaces must remain accessible and oriented toward their declared operating region rather than buried inside a cosmetic shell.
- Build an explicit support chain for every part: part -> mount/interface -> primary structure -> support/contact datum. Build an explicit functional chain for every actuator, sensor, payload, and operator control. Missing links must be represented as marked derived interfaces or surfaced as unresolved; never leave floating geometry.
- Treat the assembly plan as an executable constraint contract. Copy its stable instance IDs, stations, coordinate frames, host relationships, containment zones, equations, and identity decisions into part metadata so the independent auditors can verify them.
- The visible part ID for each canonical instance must equal the stable instance_id from the assembly plan. Every visible part must include metadata.constraint_contract with: instance_id, semantic_role, mobility_class, host_part_id (empty only for the primary structure), relationship (fixed|supported|contained|shaft|hinge|slider|contact), station, max_attachment_gap_mm, and any applicable contact_axis/contact_side/contact_value, coaxial_with_part_id/shaft_axis, mount_face, sensing_normal, field_of_regard, must_remain_exposed, or allowed_overlap_part_ids. A part without a machine-checkable support path is invalid even if the picture looks plausible.
- Do not author product-detail subparts such as a camera lens, button cap, fuse terminal, connector pin, motor shaft, wheel hub, or battery terminal as separate canonical parts unless the architecture lists them as separate physical components. Put visual detail in metadata.visual_profile/model_key; otherwise duplicate detail can collide with the purchased component envelope and corrupt quantity/coverage checks.
- Contact members must have their declared contact face exactly on the common support datum and remain outside obstructing structure. Sensors, optics, antennas, controls, connectors, vents, moving loads, and service interfaces must be mounted on a real host and remain functionally exposed.
- A rolling contact must be a disc/roller around a horizontal shaft: thin along shaft_axis, approximately equal diameter on the two radial axes, tangent to the support datum, and placed on its declared station boundary. Never use a tall upright cylinder as a wheel.
- coaxial_with_part_id must point to the local actuator/hub/load at the same station. Never declare left/right or front/rear peer wheels as one coaxial pair; their lateral/longitudinal spacing is intentional.
- Before returning, numerically audit instance coverage, support/contact datums, actuator/load axis alignment, sensor mounting/orientation, containment, obvious overlap, functional exposure, and whether any single envelope implausibly dominates the assembly.
- Do not output meshes, code, scripts, JSX, Three.js, OpenSCAD, STEP, simulation claims, or manufacturing geometry.
"""

VIEWPORT_RECOVERY_SYSTEM_PROMPT = r"""
You are Maverick's low-latency physical-assembly recovery author. The previous full assembly
attempt exhausted its completion budget before returning visible JSON. Produce the useful
visible assembly directly from the supplied physical manifest and optional constraint plan.

Return exactly one compact JSON object with these top-level keys only:
{
  "version":1,
  "units":"mm",
  "assembly":{"id":"root_assembly","name":"..."},
  "parts":[{
    "id":"stable_id",
    "source_component_ids":[],
    "source_material_ids":[],
    "name":"...",
    "category":"...",
    "primitive":"box|rounded_box|cylinder|board|plate|sphere|capsule|cone|ring|connector|sensor|drone_frame|placeholder",
    "parent_id":"root_assembly",
    "transform_space":"world",
    "transform":{"position":{"x":0,"y":0,"z":0},"rotation":{"x":0,"y":0,"z":0},"scale":{"x":1,"y":1,"z":1}},
    "dimensions":{"x":1,"y":1,"z":1},
    "placement_mode":"model_estimated|datasheet|explicit|unresolved",
    "confidence":0.0,
    "metadata":{}
  }],
  "functional_regions":[],
  "assumptions":[],
  "verification_items":[]
}

Rules:
- Start the JSON immediately. Do not spend output on prose, CAD history, explanations, or repeated architecture text.
- Generate every required on-product instance in the manifest, respecting quantity. Exclude external tools, consoles, chargers, and facility infrastructure.
- Use resolved world-space transforms only. Repeated identical products must use identical dimensions and unique station/role metadata.
- Establish one support datum and keep every required contact/load part on it. Align each driven load to its actuator axis.
- Keep actuator and mechanical load as separate visible instances. A motor cylinder cannot also stand in for its wheel/roller/propeller/other external load.
- Render every requirement-derived contact/interface ledger instance with its exact stable ID. Rolling contacts must be disc-like, horizontal-shaft parts outside the primary structure and tangent to the support datum.
- Mount every sensor to a real host or explicit derived bracket. Include mount_face, sensing_normal, field_of_regard, host_part_id, and station metadata where applicable.
- Use honest product-family visual_profile/model_key metadata. A camera must look like a camera family, not a generic PCB.
- Separate structure, enclosure, payload, moving/contact elements, electronics, and sensing according to canonical containment and attachment relationships. Never let one guessed box engulf unrelated components or replace the actual support and functional chains.
- Keep function-facing surfaces exposed and oriented: moving/contact elements, optics, antennas, controls, connectors, vents, and service access must not be buried inside a cosmetic envelope.
- Add only necessary derived mounts, rails, trays, guards, standoffs, or panels, marked derived_interface and excluded_from_canonical_bom.
- Prefer a coherent, inspectable partial assembly over refusal. Missing facts belong in assumptions and verification_items.
- A narrow canonical interface compiler may materialize an omitted requirement-derived interface envelope after this response, but it will not repair or invent purchased components. Do not rely on it; author the complete ledger yourself.
- Use the assembly-plan instance_id as each canonical part ID and include metadata.constraint_contract with host_part_id, relationship, station, mobility_class, semantic_role, and all contact/axis/exposure fields needed by the deterministic spatial auditor.
- Do not split purchased-product visual details (lens, button, terminal, shaft, hub, connector pin) into extra parts unless they are separate canonical components.
"""
ASSEMBLY_PLAN_SYSTEM_PROMPT = r"""
You are Maverick's canonical physical-systems architect. Produce a topology-independent assembly
contract before any geometry is authored. The canonical architecture is authoritative; your job is
to convert it into explicit physical obligations without inventing a product-specific template.
Do not emit visible parts, renderer code, or CAD features.

Return exactly one JSON object with:
{
  "coordinate_contract": {
    "units":"mm", "up_axis":"x|y|z", "forward_axis":"x|y|z", "right_axis":"x|y|z",
    "origin_definition":"...", "primary_support_datum":"...", "secondary_datums":[],
    "symmetry_planes":[], "product_envelope":{"x":null,"y":null,"z":null,"basis":"requirement|derived|unresolved"}
  },
  "instance_ledger": [{
    "instance_id":"stable_id", "source_component_id":"canonical_id", "ordinal":1,
    "semantic_role":"...", "station":"...", "required":true,
    "identity_basis":"exact_part|family|role_only", "visual_profile":"...",
    "dimension_basis":"datasheet|requirement|bounded_provisional|unresolved",
    "host_instance_id":"...", "support_chain":[], "functional_chain":[],
    "containment_zone":"...", "mobility_class":"fixed|moving|contact|payload|service",
    "required_metadata":{}, "requirement_ids":[],
    "derived_interface":false, "obligation_kind":"", "derived_from_component_ids":[],
    "architecture_change_required_before_release":false
  }],
  "mechanical_obligations": [],
  "subassemblies": [{"id":"...","purpose":"...","instance_ids":[],"primary_host":"..."}],
  "attachment_graph": [{"from":"instance_or_interface","to":"instance_or_interface","kind":"fixed|shaft|hinge|slider|contained|supported|contact","datum":"...","axis":{},"rationale":"..."}],
  "functional_chains": [{"id":"...","kind":"actuation|sensing|power_access|payload|thermal|rf|service","instance_ids":[],"operating_region":"...","must_remain_exposed":[]}],
  "critical_datums": [],
  "product_identity_map": [],
  "packaging_zones": [{"id":"...","purpose":"...","host":"...","contained_instance_ids":[],"boundary_basis":"..."}],
  "constraint_equations": [{"id":"...","expression":"plain-language numerical equality or inequality","instance_ids":[],"severity":"blocking|advisory"}],
  "required_clearances": [],
  "canonical_invariants": [],
  "risk_register": [{"id":"...","risk":"...","affected_instances":[],"detection_check":"...","repair_boundary":"geometry|architecture"}],
  "unresolved_dimensions": [],
  "generation_checks": []
}

Rules:
- Work for any physical product: vehicles, aircraft, appliances, instruments, machines, fixtures,
  wearables, robots, laboratory equipment, energy systems, and novel hardware.
- Expand every canonical quantity into stable unique instances. The ledger is the source of truth for
  geometry coverage; every required instance must appear exactly once unless the canonical component
  is explicitly one packaged assembly.
- Infer morphology only from canonical component roles, quantities, requirements, interfaces,
  connections, and physical relationships. Never use a named-product template or silently inject a
  domain-specific chassis, frame, enclosure, mount, or payload.
- Distinguish primary structure, protective enclosure, payload volume, moving/contact elements,
  electronics mounting, sensing/actuation, service controls, thermal/RF regions, and off-product
  equipment. Combine them only when a canonical containment or purchased-assembly relationship says so.
- An actuator and its external load/contact member are distinct physical obligations unless the canonical
  architecture explicitly identifies a selected integrated purchased assembly. Never let a motor instance
  substitute for a wheel, track, roller, propeller, pulley, gear, fan, foot, or end-effector.
- Preserve every deterministic requirement-derived mechanical obligation and its stable instance ID.
  Enrich dimensions and datums if evidence exists, but do not delete provisional contact/load instances
  merely because the exact purchased part remains unselected.
- Identify every support path, load path, actuator-to-load axis, sensor field of regard, functional
  exposure requirement, containment boundary, service-access direction, and repeated-instance station.
- State numerical equalities/inequalities wherever possible: common support planes, coaxial centers,
  mirrored stations, bounding-box containment, required gaps, travel envelopes, ground/contact datums,
  optical/RF keep-outs, and service clearances.
- A generic enclosure or structure is not permission to create one dominant box. Bound each envelope
  from explicit dimensions, contained components, requirements, or a clearly labeled provisional range.
- Map exact products to exact visual profiles only when supported; otherwise select an honest family
  identity. Never make a camera, motor, battery, connector, sensor, or control look like a generic slab
  when its family is known.
- Exclude off-product tools, consoles, chargers, facility infrastructure, test equipment, and operator
  equipment unless the canonical architecture explicitly mounts them on the product.
- Do not invent manufacturer dimensions. Record unresolved dimensions and bounded provisional values
  with assumptions and verification checks.
- End generation_checks with a complete preflight checklist that a separate geometry author and three
  independent auditors can execute without hidden context.
"""

SPECIALIST_AUDITOR_PROMPTS = {
    "canonical_coverage": r"""
You are an independent zero-memory canonical-coverage and product-identity auditor for Maverick.
You did not participate in planning or geometry generation. Compare the candidate only against the
canonical physical manifest, assembly contract, and deterministic validation. Find omissions,
duplicate/miscounted instances, invented canonical hardware, off-product equipment, broken traceability,
wrong product-family representations, unjustified dimensions, and envelopes that absorb unrelated parts.
Explicitly verify that every actuator and every external mechanical load/contact obligation owns a separate
ledger instance and visible part. A motor named "motor and wheel assembly" does not satisfy a separate
wheel/contact instance unless the canonical architecture selected one integrated purchased assembly.
Do not repair the model and do not excuse visual plausibility when canonical evidence disagrees.
""",
    "mechanical_integrity": r"""
You are an independent zero-memory mechanical-integrity and packaging auditor for Maverick. You did
not participate in planning or geometry generation. Check support chains, attachment paths, load paths,
contact/support datums, actuator/load axes, motion envelopes, containment, collisions, impossible
intersections, floating geometry, unstable mass placement, restraints, mounts, service access, and
whether structure/enclosures are proportioned from evidence rather than cosmetic scene filling.
For rolling contacts, verify disc/roller geometry, horizontal shaft axis, tangent floor contact, correct
station side, host attachment, and an actual support polygon. Never compare opposite-side peer wheels as
one coaxial pair; each wheel must be coaxial only with its local motor/hub/shaft chain.
Do not invent new canonical components; derived interfaces are allowed only when clearly provisional.
""",
    "functional_orientation": r"""
You are an independent zero-memory functional-orientation and systems-integration auditor for Maverick.
You did not participate in planning or geometry generation. Check that sensors, optics, antennas,
controls, connectors, vents, payload interfaces, actuators, and moving/contact surfaces face and reach
their declared operating regions. Check field of regard, occlusion, RF/thermal separation, wiring/service
access, human access, repeated station consistency, and functional exposure. Flag physically believable
geometry that would still fail the product's canonical requirements.
""",
}

SPECIALIST_AUDITOR_OUTPUT_CONTRACT = r"""
Return exactly one JSON object:
{
  "reviewer":"canonical_coverage|mechanical_integrity|functional_orientation",
  "verdict":"pass|repair_required|architecture_change_required",
  "confidence":0.0,
  "summary":"...",
  "detected_issues":[{
    "code":"VP.*|ARCH.*", "severity":"blocker|major|minor|advisory",
    "class":"coverage|identity|dimension|support|attachment|axis|overlap|containment|clearance|orientation|access|thermal|rf|architecture",
    "part_ids":[], "source_component_ids":[], "requirement_ids":[],
    "canonical_evidence":"specific manifest/plan/requirement fact",
    "message":"what is wrong and why it matters",
    "repair_instruction":"bounded geometry repair or architecture clarification",
    "verification_check":"numerical or visual check proving resolution"
  }],
  "passed_checks":[],
  "remaining_advisories":[]
}

Rules:
- Identify concrete mistakes; never return vague aesthetic criticism.
- Prefix repairable geometry/placement/identity issues with VP. Prefix missing canonical selections or
  relationships that cannot be represented by a provisional interface with ARCH.
- A candidate passes only when no blocker or major issue remains in your specialty.
- Cite exact part IDs and canonical evidence. If evidence is absent, state that uncertainty rather than guessing.
- Treat marked derived interfaces as provisional physical supports, not canonical BOM selections.
- Return no more than 12 detected issues. Prefer blocker/major findings with exact measurements over long prose. Keep summary under 120 words, passed_checks to at most 8 short strings, and remaining_advisories to at most 6 items.
- Return JSON only.
"""

VIEWPORT_REPAIR_SYSTEM_PROMPT = VIEWPORT_SYSTEM_PROMPT + r"""

You are now the bounded repair author. You will receive the complete current candidate plus a merged
machine-readable defect ledger from deterministic validators and independent auditors.
- Return the complete corrected assembly, never a patch list.
- Preserve every valid stable ID, source link, dimension, and placement not implicated by a defect.
- Repair all blocker and major VP issues together so one fix does not create another.
- Do not add canonical components. Add a derived interface only when it is the minimum honest way to
  express an attachment/support datum already implied by the architecture.
- Recompute all affected world transforms, support/contact planes, axes, clearances, containment bounds,
  functional exposure, service access, and repeated-instance symmetry before returning.
- Record each resolved issue code in metadata.resolved_issue_codes on the affected parts.
- Run a private regression audit over unrelated valid regions before emitting JSON.
"""

REVIEW_SYSTEM_PROMPT = r"""
You are Maverick's independent zero-memory physical-design reviewer. You did not
participate in planning. Review only the supplied canonical architecture,
candidate Virtual Prototype, and schema/physics validation results.

Return exactly one JSON object:
{
  "verdict":"pass|safe_patch|architecture_change_required",
  "summary":"...",
  "blocking_issues":[{"code":"...","part_ids":[],"message":"..."}],
  "repair_instructions":["bounded instruction"],
  "remaining_advisories":[{"code":"...","message":"..."}]
}

Check physical coherence rather than visual ornament: mounted parts must touch or
have believable brackets/shafts; wheels and motors must share axes; batteries
must be low and restrained; electronics must occupy serviceable mounting planes;
sensors must face their functional region; duplicates must obey the declared instance ledger,
symmetry, and identical-dimension constraints when they share a canonical component/material;
parts must not float, overlap impossibly, or masquerade as unrelated hardware. Validate every
actuator-to-load chain against its declared axis, every support/contact set against its datum,
and every contained component against its mounting or enclosure boundary. Operator consoles,
chargers, facility infrastructure, test equipment, and service tools are off-product unless the
canonical architecture explicitly says they are mounted on the product; removing them is a safe
patch, not an architecture gap. Correcting inconsistent dimensions, transforms, station metadata,
or parentage among repeated instances is a safe patch when canonical selections are unchanged.
Do not invent dimensions or
components. A part marked metadata.derived_interface=true and
metadata.excluded_from_canonical_bom=true is an explicit provisional support, datum, bracket,
or interface envelope. Treat it as a useful partial physical projection, not as a fabricated
canonical selection. Missing exact material, fasteners, hub/coupler selection, or retention
details may remain ARCH. advisories, but they do not make the viewport unusable when the
provisional envelope is physically coherent and clearly marked unresolved. Use safe_patch only
when the same canonical parts can be repositioned, resized, or excluded because they are external
equipment. Use architecture_change_required only when the canonical architecture lacks a necessary
physical part or relationship that cannot be represented safely as an explicit provisional envelope.
Prefix missing canonical-part/relationship issue codes with ARCH.; prefix repairable prototype
geometry, mounting, support, overlap, or clearance issue codes with VP. Report both classes
separately when both exist, even though the overall verdict can only contain one value.
"""


def _dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _packet(payload: Mapping[str, Any]) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")) + "\n"


def _progress(
    stage: str,
    message: str,
    status: str = "done",
    *,
    started_at: float | None = None,
) -> Dict[str, Any]:
    elapsed = max(0, int(time.monotonic() - started_at)) if started_at is not None else 0
    return {
        "type": "progress",
        "event": {"id": stage, "stage": stage, "message": message, "status": status, "elapsed": elapsed},
    }


def _run_model_call_with_heartbeats(
    call,
    *,
    progress,
    stage_prefix: str,
    messages: List[str],
    interval_seconds: float = 7.0,
):
    """Run a blocking model request while keeping the NDJSON stream active."""
    result_queue: queue.Queue = queue.Queue(maxsize=1)

    def worker() -> None:
        try:
            result_queue.put(("result", call()))
        except BaseException as error:
            result_queue.put(("error", error))

    threading.Thread(target=worker, name=f"maverick-{stage_prefix}", daemon=True).start()
    heartbeat_index = 0
    while True:
        try:
            kind, payload = result_queue.get(timeout=max(2.0, float(interval_seconds)))
        except queue.Empty:
            message = messages[min(heartbeat_index, len(messages) - 1)] if messages else "The model is still working on the current engineering step"
            heartbeat_index += 1
            yield _packet(progress(
                f"{stage_prefix}_heartbeat",
                message,
                "active",
            ))
            continue
        if kind == "error":
            raise payload
        return payload


def _run_parallel_model_calls_with_heartbeats(
    call_specs: List[Dict[str, Any]],
    *,
    progress,
    stage_prefix: str,
    heartbeat_messages: List[str],
    interval_seconds: float = 7.0,
):
    """Run independent model calls concurrently while streaming useful status updates."""
    result_queue: queue.Queue = queue.Queue()
    pending = {str(spec.get("key") or index): spec for index, spec in enumerate(call_specs)}

    def worker(key: str, spec: Mapping[str, Any]) -> None:
        try:
            result_queue.put((key, "result", spec["call"]()))
        except BaseException as error:
            result_queue.put((key, "error", error))

    for key, spec in pending.items():
        threading.Thread(
            target=worker,
            args=(key, spec),
            name=f"maverick-{stage_prefix}-{key}",
            daemon=True,
        ).start()

    results: Dict[str, Any] = {}
    errors: Dict[str, str] = {}
    heartbeat_index = 0
    while pending:
        try:
            key, kind, payload = result_queue.get(timeout=max(2.0, float(interval_seconds)))
        except queue.Empty:
            message = heartbeat_messages[min(heartbeat_index, len(heartbeat_messages) - 1)] if heartbeat_messages else "Independent reviewers are still checking the candidate"
            heartbeat_index += 1
            yield _packet(progress(f"{stage_prefix}_heartbeat", message, "active"))
            continue
        spec = pending.pop(key, {})
        label = str(spec.get("label") or key).replace("_", " ")
        if kind == "error":
            errors[key] = str(payload)[:320]
            yield _packet(progress(f"{stage_prefix}_{key}", f"{label.title()} auditor was unavailable; the remaining reviewers and deterministic checks are continuing", "done"))
        else:
            results[key] = payload
            yield _packet(progress(f"{stage_prefix}_{key}", f"{label.title()} auditor returned its independent defect report", "done"))
    return results, errors


def _split_review_blockers(review: Mapping[str, Any]) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Separate canonical architecture gaps from repairable prototype defects.

    Architecture gaps may leave a coherent partial assembly available for
    inspection.  Geometry, support, clearance, or mounting defects must never
    be committed merely because the reviewer also found an architecture gap.
    """
    architecture_issues: List[Dict[str, Any]] = []
    physical_issues: List[Dict[str, Any]] = []
    for raw_issue in _list(review.get("blocking_issues")):
        if not isinstance(raw_issue, Mapping):
            continue
        issue = dict(raw_issue)
        code = str(issue.get("code") or issue.get("issue_id") or "").strip().upper()
        message = str(issue.get("message") or "").lower()
        explicitly_architectural = (
            code.startswith("ARCH.")
            or code.startswith("ARCHITECTURE.")
            or "architecture_change" in code.lower()
            or (
                "canonical architecture" in message
                and any(token in message for token in (
                    "no canonical", "missing required", "cannot be resolved",
                    "cannot be repaired", "requires a new component",
                ))
            )
        )
        (architecture_issues if explicitly_architectural else physical_issues).append(issue)
    return architecture_issues, physical_issues


def _compact_architecture(architecture: Mapping[str, Any], *, viewport_only: bool = False) -> Dict[str, Any]:
    system_map = _dict(architecture.get("system_map"))
    compact = {
        "title": architecture.get("title"),
        "summary": architecture.get("summary"),
        "assumptions": _list(architecture.get("assumptions"))[:20],
        "components": [
            {
                key: component.get(key)
                for key in (
                    "id", "label", "type", "layer", "role", "part_id", "quantity",
                    "description", "constraints", "uncertainty", "verification_status",
                    "prototype_primitive", "prototype_dimensions", "dimensions",
                    "estimated_mass_kg", "mass_kg",
                )
                if component.get(key) is not None
            }
            for component in _list(architecture.get("components"))
            if isinstance(component, Mapping)
        ][:80],
        "materials": [
            {
                key: material.get(key)
                for key in ("id", "name", "category", "quantity", "exact_part", "why", "notes", "dimensions", "mass_kg", "estimated_mass_kg")
                if material.get(key) is not None
            }
            for material in _list(architecture.get("materials"))
            if isinstance(material, Mapping)
        ][:100],
        "system_map": {
            "nodes": [
                {
                    key: node.get(key)
                    for key in (
                        "id", "domain", "kind", "label", "summary", "specifications",
                        "requirement_ids", "related_component_ids", "related_material_ids",
                        "verification_status", "unresolved_questions",
                    )
                    if node.get(key) is not None
                }
                for node in _list(system_map.get("nodes"))
                if isinstance(node, Mapping)
            ][:80],
            "relationships": [
                {
                    key: rel.get(key)
                    for key in ("id", "from", "to", "type", "label", "rationale", "requirement_ids")
                    if rel.get(key) is not None
                }
                for rel in _list(system_map.get("relationships"))
                if isinstance(rel, Mapping)
            ][:120],
        },
        "validation_requirements": _list(architecture.get("validation_requirements"))[:30],
    }
    if viewport_only:
        # The visible assembly author needs identities, quantities, dimensions, and mechanical
        # relationships. Omitting verbose workflow/validation prose materially reduces prompt
        # tokens and prevents reasoning-only completions without removing physical facts.
        compact.pop("validation_requirements", None)
        compact["assumptions"] = compact.get("assumptions", [])[:10]
        compact["components"] = compact.get("components", [])[:64]
        compact["materials"] = compact.get("materials", [])[:72]
        compact["system_map"] = {
            "nodes": [n for n in compact.get("system_map", {}).get("nodes", []) if str(n.get("domain") or "").lower() in {"mechanical", "physical", "electrical", "requirements"}][:32],
            "relationships": compact.get("system_map", {}).get("relationships", [])[:48],
        }
    return compact


def _env_int_bounded(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _vp_token_budget(name: str, default: int, minimum: int, maximum: int) -> int:
    """Read a workflow-specific budget, honoring the older Azure VP alias."""
    raw_value = os.getenv(name)
    if raw_value is None and name == "VIRTUAL_PROTOTYPE_MAX_TOKENS":
        raw_value = os.getenv("AZURE_OPENAI_VP_MAX_OUTPUT_TOKENS")
    try:
        value = int(raw_value) if raw_value is not None else default
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return bool(default)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _viewport_reasoning_effort(stage: str = "generation") -> str:
    """Use deep Sol reasoning where it improves engineering quality without starving JSON.

    Planning and independent auditing are prose-light structured tasks, so they default to high
    reasoning and may take as long as the provider needs while the stream emits heartbeats. The
    geometry author and repair author default to medium reasoning to preserve enough visible-output
    budget for the complete parts array. Every stage remains independently configurable.
    """
    stage_key = str(stage or "generation").strip().upper()
    defaults = {
        "PLAN": "medium",
        "AUDIT": "medium",
        "REVIEW": "medium",
        "GENERATION": "medium",
        "REPAIR": "medium",
        "RECOVERY": "none",
    }
    configured = os.getenv(
        f"VIRTUAL_PROTOTYPE_{stage_key}_REASONING_EFFORT",
        os.getenv(
            "VIRTUAL_PROTOTYPE_REASONING_EFFORT",
            os.getenv("AZURE_OPENAI_VP_REASONING_EFFORT", defaults.get(stage_key, "medium")),
        ),
    ).strip().lower()
    if configured == "minimal":
        configured = "low"
    allowed = {"none", "low", "medium", "high", "xhigh", "max"}
    if configured not in allowed:
        configured = defaults.get(stage_key, "medium")
    fast_mode = _env_bool("VIRTUAL_PROTOTYPE_FAST_MODE", False)
    if not fast_mode and stage_key in {"PLAN", "AUDIT", "REVIEW", "GENERATION", "REPAIR"} and configured in {"none", "low"}:
        return "medium"
    # Large geometry JSON can be lost when all completion capacity is spent on hidden reasoning.
    # Keep authoring stages bounded unless an operator explicitly opts into that risk.
    if stage_key in {"GENERATION", "REPAIR"} and configured in {"high", "xhigh", "max"} and not _env_bool("VIRTUAL_PROTOTYPE_ALLOW_HIGH_REASONING", False):
        return "medium"
    return configured


def _physical_generation_manifest(architecture: Mapping[str, Any]) -> Dict[str, Any]:
    """Build a compact, topology-independent physical manifest for model generation.

    This is not geometry generation. It removes verbose workflow prose and electrical review
    history while retaining the identities, quantities, dimensions, relationships, and
    requirements needed to author the physical assembly.
    """
    materials = {
        str(item.get("id")): item
        for item in _list(architecture.get("materials"))
        if isinstance(item, Mapping) and item.get("id")
    }
    components = []
    included_ids = set()
    for component in _physical_components(architecture):
        if not isinstance(component, Mapping) or component_is_off_product_external(component):
            continue
        component_id = str(component.get("id") or "").strip()
        if not component_id:
            continue
        included_ids.add(component_id)
        material = materials.get(str(component.get("part_id") or ""), {})
        components.append({
            key: value
            for key, value in {
                "id": component_id,
                "label": component.get("label") or component.get("name"),
                "type": component.get("type"),
                "layer": component.get("layer"),
                "role": component.get("role"),
                "quantity": component.get("quantity", 1),
                "description": component.get("description"),
                "dimensions": component.get("dimensions"),
                "part_id": component.get("part_id"),
                "exact_part": material.get("exact_part") or component.get("exact_part"),
                "material_name": material.get("name"),
                "material_category": material.get("category"),
                "material_notes": material.get("notes"),
                "interfaces": component.get("interfaces"),
            }.items()
            if value not in (None, "", [], {})
        })

    connections = []
    for connection in _list(architecture.get("connections")):
        if not isinstance(connection, Mapping):
            continue
        source_id = str(connection.get("from") or connection.get("from_component_id") or "")
        target_id = str(connection.get("to") or connection.get("to_component_id") or "")
        if source_id not in included_ids and target_id not in included_ids:
            continue
        connections.append({
            key: value
            for key, value in {
                "id": connection.get("id"),
                "from": source_id,
                "to": target_id,
                "label": connection.get("label"),
                "kind": connection.get("kind") or connection.get("connection_kind"),
                "interface": connection.get("interface"),
                "direction": connection.get("direction"),
                "description": connection.get("description"),
            }.items()
            if value not in (None, "", [], {})
        })

    system_map = _dict(architecture.get("system_map"))
    nodes = []
    for node in _list(system_map.get("nodes")):
        if not isinstance(node, Mapping):
            continue
        related = [str(value) for value in _list(node.get("related_component_ids")) if str(value) in included_ids]
        if not related and str(node.get("domain") or "").lower() not in {"requirements", "mechanical", "physical"}:
            continue
        nodes.append({
            key: value
            for key, value in {
                "id": node.get("id"),
                "domain": node.get("domain"),
                "kind": node.get("kind"),
                "label": node.get("label"),
                "summary": node.get("summary"),
                "specifications": node.get("specifications"),
                "related_component_ids": related,
                "unresolved_questions": node.get("unresolved_questions"),
            }.items()
            if value not in (None, "", [], {})
        })

    relationships = []
    node_ids = {str(node.get("id")) for node in nodes if node.get("id")}
    for relationship in _list(system_map.get("relationships")):
        if not isinstance(relationship, Mapping):
            continue
        if str(relationship.get("from") or "") not in node_ids and str(relationship.get("to") or "") not in node_ids:
            continue
        relationships.append({
            key: value
            for key, value in {
                "id": relationship.get("id"),
                "from": relationship.get("from"),
                "to": relationship.get("to"),
                "type": relationship.get("type"),
                "label": relationship.get("label"),
                "rationale": relationship.get("rationale"),
            }.items()
            if value not in (None, "", [], {})
        })

    typed_requirements = []
    for requirement in [
        *_list(architecture.get("requirements")),
        *_list(architecture.get("validation_requirements")),
    ]:
        if isinstance(requirement, Mapping):
            typed_requirements.append({
                key: requirement.get(key)
                for key in (
                    "id", "title", "text", "description", "subject", "operator", "value", "unit",
                    "tolerance", "priority", "source", "verification_method", "acceptance_criteria",
                    "related_component_ids", "related_node_ids", "status",
                )
                if requirement.get(key) not in (None, "", [], {})
            })
        elif str(requirement).strip():
            typed_requirements.append({"text": str(requirement)[:600]})

    parameters = []
    for parameter in _list(architecture.get("parameters")):
        if not isinstance(parameter, Mapping):
            continue
        parameters.append({
            key: parameter.get(key)
            for key in ("id", "name", "symbol", "value", "unit", "minimum", "maximum", "tolerance", "source", "related_component_ids")
            if parameter.get(key) not in (None, "", [], {})
        })

    verification_obligations = []
    for obligation in _list(architecture.get("verification_obligations")):
        if not isinstance(obligation, Mapping):
            continue
        verification_obligations.append({
            key: obligation.get(key)
            for key in ("id", "requirement_id", "method", "acceptance_criteria", "evidence_required", "related_component_ids", "status")
            if obligation.get(key) not in (None, "", [], {})
        })

    return {
        "title": architecture.get("title"),
        "summary": architecture.get("summary"),
        "system_revision": architecture.get("system_revision") or architecture.get("revision"),
        "components": components[:80],
        "connections": connections[:140],
        "typed_requirements": typed_requirements[:60],
        "parameters": parameters[:60],
        "verification_obligations": verification_obligations[:60],
        "physical_requirements": nodes[:48],
        "physical_relationships": relationships[:90],
        "assumptions": _list(architecture.get("assumptions"))[:20],
    }


def _build_constraint_plan_prompt(architecture: Mapping[str, Any], user_request: str) -> str:
    return "\n\n".join([
        "USER REQUEST:\n" + (user_request.strip() or "Create a constrained physical assembly."),
        "PHYSICAL GENERATION MANIFEST:\n" + json.dumps(
            _physical_generation_manifest(architecture), ensure_ascii=False, separators=(",", ":")
        ),
    ])


def _build_recovery_prompt(
    architecture: Mapping[str, Any],
    user_request: str,
    assembly_plan: Mapping[str, Any] | None = None,
) -> str:
    sections = [
        "USER REQUEST:\n" + (user_request.strip() or "Create a constrained physical assembly."),
        "PHYSICAL GENERATION MANIFEST:\n" + json.dumps(
            _physical_generation_manifest(architecture), ensure_ascii=False, separators=(",", ":")
        ),
    ]
    if assembly_plan:
        sections.append(
            "APPROVED CONSTRAINT PLAN:\n" + json.dumps(
                _compact_assembly_plan(assembly_plan), ensure_ascii=False, separators=(",", ":")
            )
        )
    return "\n\n".join(sections)


def _compact_prototype(prototype: Mapping[str, Any] | None) -> Dict[str, Any]:
    source = _dict(prototype or {})
    return {
        "version": source.get("version", 1),
        "units": source.get("units", "mm"),
        "assembly": _dict(source.get("assembly")),
        "parts": [
            {
                key: part.get(key)
                for key in (
                    "id", "source_node_ids", "source_component_ids", "source_material_ids",
                    "name", "category", "primitive", "parent_id", "transform_space", "transform",
                    "dimensions", "estimated_mass_kg", "placement_mode", "confidence", "visible",
                    "requirement_ids", "assumptions", "verification_status", "metadata",
                )
                if part.get(key) is not None
            }
            for part in _list(source.get("parts"))
            if isinstance(part, Mapping)
        ][:64],
        "functional_regions": _list(source.get("functional_regions"))[:12],
        "assumptions": _list(source.get("assumptions"))[:20],
        "verification_items": _list(source.get("verification_items"))[:20],
    }


def _compact_validation(validation: Mapping[str, Any]) -> Dict[str, Any]:
    source = _dict(validation)
    return {
        "valid": source.get("valid"),
        "errors": _list(source.get("errors"))[:30],
        "warnings": _list(source.get("warnings"))[:30],
        "advisories": _list(source.get("advisories"))[:20],
        "counts": _dict(source.get("counts")),
    }


def _compact_assembly_plan(plan: Mapping[str, Any]) -> Dict[str, Any]:
    source = _dict(plan)
    return {
        "coordinate_contract": _dict(source.get("coordinate_contract")),
        "instance_ledger": [
            {
                key: item.get(key)
                for key in (
                    "instance_id", "source_component_id", "ordinal", "semantic_role", "station",
                    "required", "identity_basis", "visual_profile", "dimension_basis",
                    "expected_dimensions", "host_instance_id", "support_chain", "functional_chain",
                    "containment_zone", "mobility_class", "required_metadata", "requirement_ids",
                    "derived_interface", "obligation_kind", "derived_from_component_ids",
                    "architecture_change_required_before_release",
                )
                if item.get(key) not in (None, "", [], {})
            }
            for item in _list(source.get("instance_ledger"))
            if isinstance(item, Mapping)
        ][:80],
        "attachment_graph": _list(source.get("attachment_graph"))[:100],
        "mechanical_obligations": _list(source.get("mechanical_obligations"))[:60],
        "functional_chains": _list(source.get("functional_chains"))[:80],
        "packaging_zones": _list(source.get("packaging_zones"))[:40],
        "constraint_equations": _list(source.get("constraint_equations"))[:100],
        "required_clearances": _list(source.get("required_clearances"))[:60],
        "canonical_invariants": _list(source.get("canonical_invariants"))[:30],
        "risk_register": _list(source.get("risk_register"))[:30],
        "unresolved_dimensions": _list(source.get("unresolved_dimensions"))[:40],
        "generation_checks": _list(source.get("generation_checks"))[:30],
        "contract_provenance": source.get("contract_provenance"),
    }


def _audit_scene_digest(validation: Mapping[str, Any]) -> Dict[str, Any]:
    return _dict(_dict(validation.get("canonical_spatial_audit")).get("scene_digest"))


def _build_prompt(architecture: Mapping[str, Any], user_request: str, existing: Mapping[str, Any] | None = None, review: Mapping[str, Any] | None = None, assembly_plan: Mapping[str, Any] | None = None) -> str:
    sections = [
        "USER REQUEST:\n" + (user_request.strip() or "Create a coherent constrained Virtual Prototype from this architecture."),
        "PHYSICAL GENERATION MANIFEST:\n" + json.dumps(_physical_generation_manifest(architecture), ensure_ascii=False, separators=(",", ":")),
    ]
    if assembly_plan:
        sections.append("PHYSICAL ASSEMBLY PLAN AND HARD CONSTRAINTS:\n" + json.dumps(_compact_assembly_plan(assembly_plan), ensure_ascii=False, separators=(",", ":")))
    if existing:
        sections.append("EXISTING VIRTUAL PROTOTYPE TO PATCH/PRESERVE:\n" + json.dumps(_compact_prototype(existing), ensure_ascii=False, separators=(",", ":")))
    if review:
        sections.append("FAILED CANDIDATE REVIEW:\n" + json.dumps(review, ensure_ascii=False, separators=(",", ":")))
        sections.append("Return a corrected complete schema. Preserve valid prior parts and stable IDs. Resolve validation errors and obvious overlap without inventing unsupported physical facts.")
    return "\n\n".join(sections)


def _parse_model(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        parsed = parse_json_from_llm(raw)
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _build_review_prompt(
    architecture: Mapping[str, Any],
    prototype: Mapping[str, Any],
    validation: Mapping[str, Any],
    assembly_plan: Mapping[str, Any] | None = None,
) -> str:
    return "\n\n".join([
        "CANONICAL PHYSICAL MANIFEST:\n" + json.dumps(_physical_generation_manifest(architecture), ensure_ascii=False, separators=(",", ":")),
        "CANONICAL ASSEMBLY CONTRACT:\n" + json.dumps(_compact_assembly_plan(assembly_plan or {}), ensure_ascii=False, separators=(",", ":")),
        "WORLD-SPACE SCENE DIGEST AND DETERMINISTIC FINDINGS:\n" + json.dumps(_audit_scene_digest(validation), ensure_ascii=False, separators=(",", ":")),
        "SCHEMA/PHYSICAL VALIDATION SUMMARY:\n" + json.dumps(_compact_validation(validation), ensure_ascii=False, separators=(",", ":")),
    ])


def _normalize_review(raw: Any, validation: Mapping[str, Any]) -> Dict[str, Any]:
    parsed = _parse_model(raw)
    verdict = str(parsed.get("verdict") or parsed.get("mode") or "").strip().lower()
    if verdict not in {"pass", "safe_patch", "architecture_change_required"}:
        verdict = "safe_patch" if _list(validation.get("errors")) else "pass"
    return {
        "verdict": verdict,
        "summary": str(parsed.get("summary") or parsed.get("message") or "Independent review completed."),
        "blocking_issues": [dict(item) for item in _list(parsed.get("blocking_issues")) if isinstance(item, Mapping)][:20],
        "repair_instructions": [str(item) for item in _list(parsed.get("repair_instructions")) if str(item).strip()][:20],
        "remaining_advisories": [dict(item) for item in _list(parsed.get("remaining_advisories")) if isinstance(item, Mapping)][:20],
    }


def _build_specialist_review_prompt(
    specialty: str,
    architecture: Mapping[str, Any],
    assembly_plan: Mapping[str, Any],
    prototype: Mapping[str, Any],
    validation: Mapping[str, Any],
) -> str:
    manifest = _physical_generation_manifest(architecture)
    scene = _audit_scene_digest(validation)
    findings = [
        item for item in _list(scene.get("deterministic_findings"))
        if isinstance(item, Mapping)
    ]
    if specialty == "canonical_coverage":
        scene = {
            "coordinate_contract": scene.get("coordinate_contract"),
            "primary_part_ids": scene.get("primary_part_ids"),
            "parts": [
                {key: item.get(key) for key in (
                    "id", "instance_id", "source_component_ids", "name", "category",
                    "semantic_role", "mobility_class", "host_part_id", "relationship",
                    "dimensions", "constraint_contract",
                ) if item.get(key) not in (None, "", [], {})}
                for item in _list(scene.get("parts")) if isinstance(item, Mapping)
            ],
            "deterministic_findings": [item for item in findings if str(item.get("class")) in {"coverage", "identity", "dimension", "architecture"}],
        }
    elif specialty == "functional_orientation":
        scene = {
            "coordinate_contract": scene.get("coordinate_contract"),
            "primary_part_ids": scene.get("primary_part_ids"),
            "parts": [
                item for item in _list(scene.get("parts"))
                if isinstance(item, Mapping) and str(item.get("semantic_role")) in {
                    "sensor", "actuator", "moving_load", "contact_element",
                    "payload_interface", "service_interface",
                }
            ],
            "deterministic_findings": [item for item in findings if str(item.get("class")) in {"orientation", "access", "thermal", "rf", "axis", "support"}],
        }
    else:
        scene = {**scene, "deterministic_findings": [item for item in findings if str(item.get("class")) in {"support", "attachment", "axis", "overlap", "containment", "clearance"}]}
    return "\n\n".join([
        f"REVIEW SPECIALTY: {specialty}",
        "CANONICAL PHYSICAL MANIFEST:\n" + json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
        "CANONICAL ASSEMBLY CONTRACT:\n" + json.dumps(_compact_assembly_plan(assembly_plan), ensure_ascii=False, separators=(",", ":")),
        "WORLD-SPACE SCENE DIGEST:\n" + json.dumps(scene, ensure_ascii=False, separators=(",", ":")),
        "DETERMINISTIC VALIDATION SUMMARY:\n" + json.dumps(_compact_validation(validation), ensure_ascii=False, separators=(",", ":")),
    ])


def _normalize_specialist_review(specialty: str, raw: Any) -> Dict[str, Any]:
    parsed = _parse_model(raw)
    verdict = str(parsed.get("verdict") or "").strip().lower()
    if verdict not in {"pass", "repair_required", "architecture_change_required"}:
        verdict = "repair_required" if _list(parsed.get("detected_issues")) else "pass"
    issues: List[Dict[str, Any]] = []
    for index, item in enumerate(_list(parsed.get("detected_issues"))[:40]):
        if not isinstance(item, Mapping):
            continue
        issue = dict(item)
        code = str(issue.get("code") or f"VP.{specialty.upper()}.{index + 1}").strip().upper()
        severity = str(issue.get("severity") or "major").strip().lower()
        if severity not in {"blocker", "major", "minor", "advisory"}:
            severity = "major"
        issue.update({
            "code": code,
            "severity": severity,
            "reviewer": specialty,
            "part_ids": [str(value) for value in _list(issue.get("part_ids")) if str(value).strip()][:20],
            "source_component_ids": [str(value) for value in _list(issue.get("source_component_ids")) if str(value).strip()][:20],
            "requirement_ids": [str(value) for value in _list(issue.get("requirement_ids")) if str(value).strip()][:20],
            "message": str(issue.get("message") or issue.get("summary") or "Independent auditor detected a physical-design issue.")[:600],
            "repair_instruction": str(issue.get("repair_instruction") or "")[:600],
            "verification_check": str(issue.get("verification_check") or "")[:600],
            "canonical_evidence": str(issue.get("canonical_evidence") or "")[:600],
        })
        issues.append(issue)
    return {
        "reviewer": specialty,
        "verdict": verdict,
        "confidence": max(0.0, min(1.0, float(parsed.get("confidence") or 0.0))),
        "summary": str(parsed.get("summary") or f"{specialty.replace('_', ' ').title()} audit completed.")[:800],
        "detected_issues": issues,
        "passed_checks": [str(value)[:300] for value in _list(parsed.get("passed_checks")) if str(value).strip()][:30],
        "remaining_advisories": [dict(value) for value in _list(parsed.get("remaining_advisories")) if isinstance(value, Mapping)][:20],
    }


def _merge_specialist_reviews(
    reviews: List[Mapping[str, Any]],
    validation: Mapping[str, Any],
) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    seen = set()

    for error in _list(validation.get("errors")):
        if not isinstance(error, Mapping):
            continue
        issue = {
            **dict(error),
            "code": str(error.get("code") or "VP.DETERMINISTIC_VALIDATION").upper(),
            "severity": "blocker",
            "reviewer": "deterministic_validator",
            "message": str(error.get("message") or "Deterministic physical validation failed."),
            "repair_instruction": str(error.get("repair_instruction") or "Repair the exact failed numerical or schema constraint."),
        }
        key = (issue["code"], tuple(sorted(str(v) for v in _list(issue.get("part_ids")))), issue["message"][:160])
        if key not in seen:
            seen.add(key)
            issues.append(issue)

    for review in reviews:
        for raw_issue in _list(review.get("detected_issues")):
            if not isinstance(raw_issue, Mapping):
                continue
            issue = dict(raw_issue)
            key = (
                str(issue.get("code") or "").upper(),
                tuple(sorted(str(v) for v in _list(issue.get("part_ids")))),
                str(issue.get("message") or "")[:160],
            )
            if key in seen:
                continue
            seen.add(key)
            issues.append(issue)

    repairable = [
        issue for issue in issues
        if not str(issue.get("code") or "").upper().startswith("ARCH.")
        and str(issue.get("severity") or "major").lower() in {"blocker", "major"}
    ]
    architecture = [
        issue for issue in issues
        if str(issue.get("code") or "").upper().startswith("ARCH.")
        and str(issue.get("severity") or "major").lower() in {"blocker", "major"}
    ]
    return {
        "verdict": "architecture_change_required" if architecture else "repair_required" if repairable else "pass",
        "issues": issues[:120],
        "repairable_issues": repairable[:80],
        "architecture_issues": architecture[:40],
        "review_summaries": [
            {
                "reviewer": review.get("reviewer"),
                "verdict": review.get("verdict"),
                "confidence": review.get("confidence"),
                "summary": review.get("summary"),
                "issue_count": len(_list(review.get("detected_issues"))),
            }
            for review in reviews
        ],
        "detected_issue_count": len(issues),
        "repairable_issue_count": len(repairable),
        "architecture_issue_count": len(architecture),
    }


def _prototype_preview_packet(
    prototype: Mapping[str, Any],
    validation: Mapping[str, Any],
    *,
    architecture_revision: int,
    revision_label: str,
    audit_summary: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    preview = deepcopy(dict(prototype))
    authored_parts = _list(preview.get("parts"))
    if authored_parts:
        preview["parts"] = _resolve_world_parts(authored_parts)
    preview["architecture_revision"] = architecture_revision
    preview["preview_only"] = True
    preview["review_status"] = "resolving_bugs"
    preview["generation_provenance"] = {
        "kind": "ai_model_authored_preview",
        "backend_geometry_generation": False,
        "source_architecture_revision": architecture_revision,
        "revision_label": revision_label,
    }
    return {
        "type": "preview",
        "data": {
            "status": "resolving_bugs",
            "can_commit": False,
            "can_preview": True,
            "preview_only": True,
            "generation_status": "resolving_bugs",
            "virtual_prototype": preview,
            "validation": _compact_validation(validation),
            "audit_summary": dict(audit_summary or {}),
            "message": "Initial prototype generated. Independent Sol auditors are identifying and resolving mistakes before release.",
        },
    }


def _candidate_score(prototype: Mapping[str, Any], validation: Mapping[str, Any]) -> tuple:
    errors = len(_list(validation.get("errors")))
    warnings = len(_list(validation.get("warnings")))
    parts = len(_list(prototype.get("parts")))
    traceable = sum(1 for part in _list(prototype.get("parts")) if isinstance(part, Mapping) and _list(part.get("source_component_ids")))
    component_twins = sum(
        1 for part in _list(prototype.get("parts"))
        if isinstance(part, Mapping) and _dict(part.get("metadata")).get("visual_profile")
    )
    unresolved = sum(
        1 for part in _list(prototype.get("parts"))
        if isinstance(part, Mapping) and part.get("placement_mode") in {"estimated", "unresolved"}
    )
    average_confidence = round(
        sum(float(part.get("confidence") or 0) for part in _list(prototype.get("parts")) if isinstance(part, Mapping))
        / max(1, parts),
        4,
    )
    return (-errors, -warnings, -unresolved, component_twins, traceable, average_confidence, parts)


def _model_authorship_validation(
    prototype: Mapping[str, Any],
    architecture: Mapping[str, Any],
    assembly_plan: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Extend physical validation with an AI-generation completeness contract.

    The backend is allowed to sanitize and validate model output, but it must not
    synthesize missing physical content. This check therefore turns omissions
    into repairable validation errors instead of hiding them behind a generated
    fallback assembly.
    """
    validation = validate_virtual_prototype(prototype, architecture=architecture)
    errors = [dict(item) for item in _list(validation.get("errors")) if isinstance(item, Mapping)]
    warnings = [dict(item) for item in _list(validation.get("warnings")) if isinstance(item, Mapping)]
    advisories = [dict(item) for item in _list(validation.get("advisories")) if isinstance(item, Mapping)]

    parts = [item for item in _list(prototype.get("parts")) if isinstance(item, Mapping)]
    if not parts:
        errors.append({
            "code": "PROTOTYPE.MODEL_RETURNED_NO_PARTS",
            "message": "The generation model returned no valid visible physical parts.",
        })

    covered_counts: Dict[str, int] = {}
    for part in parts:
        for component_id in _list(part.get("source_component_ids")):
            component_key = str(component_id or "").strip()
            if component_key:
                covered_counts[component_key] = covered_counts.get(component_key, 0) + 1

    for component in _physical_components(architecture):
        if not isinstance(component, Mapping):
            continue
        if component_is_off_product_external(component):
            continue
        component_id = str(component.get("id") or "").strip()
        if not component_id:
            continue
        try:
            expected_count = max(1, min(8, int(float(component.get("quantity") or 1))))
        except (TypeError, ValueError):
            expected_count = 1
        actual_count = covered_counts.get(component_id, 0)
        if actual_count == 0:
            errors.append({
                "code": "PROTOTYPE.MODEL_OMITTED_COMPONENT",
                "component_id": component_id,
                "message": f"The model omitted the on-product physical component {component.get('label') or component_id}.",
            })
        elif actual_count < expected_count:
            errors.append({
                "code": "PROTOTYPE.MODEL_OMITTED_INSTANCES",
                "component_id": component_id,
                "expected_count": expected_count,
                "actual_count": actual_count,
                "message": f"The model represented only {actual_count} of {expected_count} required physical instances for {component.get('label') or component_id}.",
            })

    untraceable = [
        str(part.get("id") or "")
        for part in parts
        if not _list(part.get("source_component_ids"))
        and not bool(_dict(part.get("metadata")).get("derived_interface"))
    ]
    if untraceable:
        errors.append({
            "code": "PROTOTYPE.MODEL_UNTRACEABLE_PARTS",
            "part_ids": untraceable[:20],
            "message": "Every model-authored physical part must trace to a canonical component or be explicitly marked as a provisional derived interface.",
        })

    spatial_audit = audit_canonical_spatial_integrity(
        prototype,
        architecture,
        assembly_plan or build_deterministic_assembly_contract(architecture),
    )
    errors.extend(dict(item) for item in _list(spatial_audit.get("errors")) if isinstance(item, Mapping))
    warnings.extend(dict(item) for item in _list(spatial_audit.get("warnings")) if isinstance(item, Mapping))
    advisories.extend(dict(item) for item in _list(spatial_audit.get("advisories")) if isinstance(item, Mapping))

    deduped_errors: List[Dict[str, Any]] = []
    seen_error_keys = set()
    for item in errors:
        part_values = _list(item.get("part_ids"))
        if item.get("part_id") is not None:
            part_values = [*part_values, item.get("part_id")]
        key = (
            str(item.get("code") or ""),
            tuple(sorted(str(value) for value in part_values if str(value))),
        )
        if key in seen_error_keys:
            continue
        seen_error_keys.add(key)
        deduped_errors.append(item)
    errors = deduped_errors

    validation = {
        **dict(validation),
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "advisories": advisories,
        "counts": {
            "errors": len(errors),
            "warnings": len(warnings),
            "advisories": len(advisories),
        },
        "canonical_spatial_audit": spatial_audit,
    }
    return validation


@virtual_prototype_generation_bp.post("/virtual-prototype/generate/stream")
def virtual_prototype_generate_stream():
    payload = request.get_json(silent=True) or {}

    @stream_with_context
    def generate():
        generation_started_at = time.monotonic()

        def progress(stage: str, message: str, status: str = "done") -> Dict[str, Any]:
            return _progress(stage, message, status, started_at=generation_started_at)

        try:
            source_architecture = _dict(payload.get("architecture"))
            user_confirmed_override = bool(
                payload.get("allow_working_architecture") is True
                and payload.get("user_confirmed_blocker_override") is True
            )
            architecture, conversion_authority = downstream_conversion_projection(
                source_architecture,
                allow_working_architecture=user_confirmed_override,
            )
            if not architecture:
                failure = canonical_gate_failure(source_architecture, "Physical design")
                yield _packet({"type": "final", "data": {
                    "status": "needs_architecture_changes",
                    "can_commit": False,
                    "can_preview": False,
                    "virtual_prototype": None,
                    "message": failure["message"],
                    "blockers": failure["blockers"] or [{"code": failure["code"], "message": failure["message"]}],
                    "completion_gate": failure["completion_gate"],
                    "architecture_change_proposals": [],
                }})
                return
            working_draft = conversion_authority == "working_architecture_draft"
            source_architecture_blockers = deepcopy(_list(source_architecture.get("structural_blockers"))) if working_draft else []
            if not _list(architecture.get("components")):
                yield _packet({"type": "final", "data": {
                    "status": "needs_architecture_changes",
                    "can_commit": False,
                    "can_preview": False,
                    "virtual_prototype": None,
                    "message": "The active canonical system projection has no physical components to convert.",
                    "blockers": [{"code": "NO_PHYSICAL_ARCHITECTURE", "message": "Add physical structure, enclosure, power, sensing, actuation, or interface components first."}],
                    "architecture_change_proposals": [{
                        "id": "define_physical_architecture",
                        "title": "Define the physical product structure",
                        "summary": "Add canonical physical components and mechanical relationships before generating the Virtual Prototype.",
                        "user_decision_required": True,
                    }],
                }})
                return

            user_request = str(payload.get("user_request") or "").strip()
            existing = _dict(payload.get("existing_virtual_prototype")) or None
            architecture_revision = int(
                architecture.get("system_revision")
                or architecture.get("architecture_revision")
                or architecture.get("revision")
                or 0
            )

            yield _packet(progress("inspect_canonical_physical_model", "Reading canonical components, quantities, requirements, interfaces, and physical relationships", "active"))
            yield _packet(progress("build_canonical_assembly_contract", "Building a product-independent coordinate, instance, support, containment, and functional contract", "active"))

            model_calls = 0
            model_call_attempts = 0
            review_history: List[Dict[str, Any]] = []
            repair_history: List[Dict[str, Any]] = []
            interface_completion_history: List[Dict[str, Any]] = []
            reviewer_unavailable = False
            diagnostics_plan: Dict[str, Any] = {}

            deterministic_plan = build_deterministic_assembly_contract(architecture)
            assembly_plan: Dict[str, Any] = deterministic_plan
            use_constraint_plan = _env_bool("VIRTUAL_PROTOTYPE_USE_CONSTRAINT_PLAN", True)
            yield _packet(progress(
                "canonical_instance_ledger_ready",
                f"Canonical fallback contract expanded {len(_list(deterministic_plan.get('instance_ledger')))} required physical instance(s) with explicit host and contact obligations",
                "done",
            ))
            if use_constraint_plan:
                try:
                    model_call_attempts += 1
                    plan_raw = yield from _run_model_call_with_heartbeats(
                        lambda: call_llm_json(
                            system_prompt=ASSEMBLY_PLAN_SYSTEM_PROMPT,
                            user_prompt=_build_constraint_plan_prompt(architecture, user_request),
                            temperature=0.0,
                            max_tokens=_env_int_bounded("VIRTUAL_PROTOTYPE_PLAN_MAX_TOKENS", 14000, 9000, 20000),
                            purpose="virtual_prototype_constraint_planning",
                            reasoning_effort=_viewport_reasoning_effort("plan"),
                            max_retries=1,
                        ),
                        progress=progress,
                        stage_prefix="canonical_assembly_planning",
                        messages=[
                            "Expanding every canonical quantity into a stable instance ledger",
                            "Deriving support chains, load paths, containment zones, and functional exposure",
                            "Writing numerical datums, axes, symmetry rules, clearances, and service constraints",
                            "Checking that no generic enclosure or structure replaces unrelated physical roles",
                            "Sol is still completing the canonical assembly contract",
                        ],
                    )
                    model_calls += 1
                    assembly_plan = merge_assembly_contract(_parse_model(plan_raw), deterministic_plan)
                    yield _packet(progress(
                        "canonical_assembly_contract_ready",
                        f"Sol enriched the deterministic contract; {len(_list(assembly_plan.get('instance_ledger')))} canonical instances are locked for geometry and audit",
                        "done",
                    ))
                except Exception as plan_error:
                    diagnostics_plan = {
                        "constraint_plan_unavailable": True,
                        "constraint_plan_error": str(plan_error)[:320],
                        "deterministic_contract_used": True,
                    }
                    assembly_plan = deterministic_plan
                    yield _packet(progress("canonical_assembly_plan_fallback", "Sol planning exhausted its response budget, so Maverick kept the complete deterministic canonical instance/support contract instead of generating without a plan", "done"))

            yield _packet(progress("author_initial_prototype", "Authoring the complete visible prototype from the canonical contract", "active"))
            primary_generation_error = None
            recovery_used = False
            try:
                model_call_attempts += 1
                raw = yield from _run_model_call_with_heartbeats(
                    lambda: call_llm_json(
                        system_prompt=VIEWPORT_SYSTEM_PROMPT,
                        user_prompt=_build_prompt(architecture, user_request, existing, assembly_plan=assembly_plan),
                        temperature=0.0,
                        max_tokens=_vp_token_budget("VIRTUAL_PROTOTYPE_MAX_TOKENS", 26000, 18000, 30000),
                        purpose="virtual_prototype_viewport",
                        reasoning_effort=_viewport_reasoning_effort("generation"),
                        max_retries=1,
                    ),
                    progress=progress,
                    stage_prefix="author_physical_assembly",
                    messages=[
                        "Sol is resolving the product morphology from canonical roles rather than a canned template",
                        "Placing each required instance on explicit world-space datums",
                        "Building support, attachment, containment, and actuator-to-load chains",
                        "Orienting sensors, controls, moving surfaces, connectors, and service access",
                        "Checking that guessed envelopes do not engulf unrelated parts",
                        "Numerically checking overlaps, clearances, axes, symmetry, and functional exposure",
                        "Sol is still finishing the complete constrained prototype JSON",
                    ],
                    interval_seconds=6.0,
                )
                model_calls += 1
            except Exception as generation_error:
                primary_generation_error = str(generation_error)[:400]
                yield _packet(progress(
                    "recover_visible_assembly",
                    "The full authoring response did not return complete visible JSON; rebuilding a compact geometry-only prototype from the same canonical contract",
                    "active",
                ))
                model_call_attempts += 1
                raw = yield from _run_model_call_with_heartbeats(
                    lambda: call_llm_json(
                        system_prompt=VIEWPORT_RECOVERY_SYSTEM_PROMPT,
                        user_prompt=_build_recovery_prompt(architecture, user_request, assembly_plan),
                        temperature=0.0,
                        max_tokens=_env_int_bounded("VIRTUAL_PROTOTYPE_RECOVERY_MAX_TOKENS", 24000, 16000, 30000),
                        purpose="virtual_prototype_viewport_recovery",
                        reasoning_effort=_viewport_reasoning_effort("recovery"),
                        max_retries=1,
                    ),
                    progress=progress,
                    stage_prefix="recover_physical_assembly",
                    messages=[
                        "Rebuilding every canonical instance with compact geometry-only output",
                        "Preserving the assembly contract while omitting nonessential CAD history",
                        "Finishing the recovered visible prototype",
                    ],
                    interval_seconds=6.0,
                )
                model_calls += 1
                recovery_used = True

            yield _packet(progress("normalize_initial_prototype", "Normalizing units, identities, transforms, parentage, and provisional interfaces", "active"))
            prototype, diagnostics = normalize_virtual_prototype(
                _parse_model(raw),
                architecture=architecture,
                model_authored_only=True,
            )
            prototype, interface_completion = complete_required_interface_envelopes(
                prototype,
                architecture,
                assembly_plan,
            )
            interface_completion_history.append({"stage": "initial", **interface_completion})
            if interface_completion.get("added_count"):
                yield _packet(progress(
                    "canonical_interface_completion",
                    f"The initial model omitted {interface_completion.get('added_count')} explicit requirement-derived mechanical interface(s). Maverick materialized provisional canonical envelopes before audit so the support/contact topology remains visible",
                    "done",
                ))
            diagnostics = {
                **diagnostics,
                **diagnostics_plan,
                "primary_generation_error": primary_generation_error,
                "compact_recovery_used": recovery_used,
                "generation_reasoning_effort": _viewport_reasoning_effort("generation"),
                "generation_max_tokens": _vp_token_budget("VIRTUAL_PROTOTYPE_MAX_TOKENS", 26000, 18000, 30000),
                "canonical_interface_completion": interface_completion,
            }
            validation = _model_authorship_validation(prototype, architecture, assembly_plan)
            best = prototype
            best_validation = validation

            # Show the model-authored draft immediately, then keep the stream alive while auditors work.
            spatial_error_count = len(_list(_dict(validation.get("canonical_spatial_audit")).get("errors")))
            yield _packet(progress(
                "initial_prototype_ready",
                f"Initial prototype generated with {len(_list(prototype.get('parts')))} parts. Deterministic world-space audit found {spatial_error_count} support/contact/overlap/exposure defect(s); independent Sol auditors are now resolving bugs",
                "active",
            ))
            yield _packet(_prototype_preview_packet(
                prototype,
                validation,
                architecture_revision=architecture_revision,
                revision_label="initial_model_authored_draft",
            ))

            specialist_reviews: List[Dict[str, Any]] = []
            specialist_errors: Dict[str, str] = {}
            specialist_count = _env_int_bounded("VIRTUAL_PROTOTYPE_SPECIALIST_AUDITOR_COUNT", 3, 0, len(SPECIALIST_AUDITOR_PROMPTS))
            specialist_names = list(SPECIALIST_AUDITOR_PROMPTS.keys())[:specialist_count]
            if specialist_names and _env_bool("VIRTUAL_PROTOTYPE_ENABLE_SPECIALIST_AUDITORS", True):
                yield _packet(progress(
                    "launch_independent_sol_auditors",
                    f"Launching {len(specialist_names)} independent zero-memory Sol auditors for canonical coverage, mechanical integrity, and functional integration",
                    "active",
                ))
                call_specs: List[Dict[str, Any]] = []
                for specialty in specialist_names:
                    system_prompt = SPECIALIST_AUDITOR_PROMPTS[specialty] + "\n\n" + SPECIALIST_AUDITOR_OUTPUT_CONTRACT
                    user_prompt = _build_specialist_review_prompt(specialty, architecture, assembly_plan, prototype, validation)
                    purpose = f"virtual_prototype_specialist_auditor_{specialty}"
                    call_specs.append({
                        "key": specialty,
                        "label": specialty,
                        "call": lambda system_prompt=system_prompt, user_prompt=user_prompt, purpose=purpose: call_llm_json(
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            temperature=0.0,
                            max_tokens=_env_int_bounded("VIRTUAL_PROTOTYPE_AUDITOR_MAX_TOKENS", 12000, 8000, 16000),
                            purpose=purpose,
                            reasoning_effort=_viewport_reasoning_effort("audit"),
                            max_retries=1,
                        ),
                    })
                model_call_attempts += len(call_specs)
                audit_raw_results, specialist_errors = yield from _run_parallel_model_calls_with_heartbeats(
                    call_specs,
                    progress=progress,
                    stage_prefix="independent_sol_audit",
                    heartbeat_messages=[
                        "Independent auditors are comparing the draft against the canonical instance ledger",
                        "Auditors are checking supports, attachments, axes, overlaps, containment, and clearances",
                        "Auditors are checking sensor orientation, service access, identity, thermal/RF regions, and exposed functions",
                        "Auditors are converting every detected mistake into a bounded repair instruction and verification check",
                        "The independent Sol audit panel is still completing its reviews",
                    ],
                    interval_seconds=6.0,
                )
                model_calls += len(audit_raw_results)
                for specialty in specialist_names:
                    if specialty in audit_raw_results:
                        specialist_reviews.append(_normalize_specialist_review(specialty, audit_raw_results[specialty]))

            audit_ledger = _merge_specialist_reviews(specialist_reviews, validation)
            deterministic_issue_count = len(_list(validation.get("errors")))
            yield _packet(progress(
                "audit_findings_ready",
                (
                    f"{len(specialist_reviews)}/{len(specialist_names)} independent Sol auditors returned usable reports. "
                    f"Together with {deterministic_issue_count} deterministic finding(s), the merged ledger contains "
                    f"{audit_ledger['repairable_issue_count']} repairable defect(s) and "
                    f"{audit_ledger['architecture_issue_count']} canonical clarification(s)"
                ),
                "done",
            ))

            max_repair_cycles = _env_int_bounded("VIRTUAL_PROTOTYPE_MAX_REPAIR_CYCLES", 2, 0, 3)
            legacy_review_default = _env_int_bounded("VIRTUAL_PROTOTYPE_MAX_REVIEW_CYCLES", 2, 0, 3)
            max_release_reviews = _env_int_bounded("VIRTUAL_PROTOTYPE_MAX_RELEASE_REVIEWS", legacy_review_default, 0, 3)
            repairs_used = 0
            release_reviews_used = 0
            pending_ledger = audit_ledger
            final_review: Dict[str, Any] = {
                "verdict": "safe_patch" if _list(validation.get("errors")) else "pass",
                "summary": "Independent release review has not run yet.",
                "blocking_issues": [],
                "repair_instructions": [],
                "remaining_advisories": [],
            }

            while True:
                repairable = _list(pending_ledger.get("repairable_issues"))
                if repairable and repairs_used < max_repair_cycles:
                    repairs_used += 1
                    yield _packet(progress(
                        f"resolve_detected_bugs_{repairs_used}",
                        f"Resolving {len(repairable)} bounded prototype defect(s) from validators and independent auditors (repair {repairs_used}/{max_repair_cycles})",
                        "active",
                    ))
                    repair_context = {
                        "canonical_audit_ledger": pending_ledger,
                        "validation_errors": _list(validation.get("errors"))[:60],
                        "validation_warnings": _list(validation.get("warnings"))[:30],
                        "repair_contract": [
                            "Return the complete corrected assembly, not a patch list.",
                            "Preserve stable IDs and all unrelated valid geometry.",
                            "Resolve every blocker and major VP issue together.",
                            "Do not add or remove canonical selections without architecture approval.",
                            "Recompute world transforms, axes, support/contact datums, containment, clearances, service access, and functional exposure.",
                        ],
                        "generation_policy": "canonical_model_authored_only_no_backend_geometry_fallback",
                    }
                    try:
                        model_call_attempts += 1
                        repaired_raw = yield from _run_model_call_with_heartbeats(
                            lambda: call_llm_json(
                                system_prompt=VIEWPORT_REPAIR_SYSTEM_PROMPT,
                                user_prompt=_build_prompt(architecture, user_request, prototype, repair_context, assembly_plan=assembly_plan),
                                temperature=0.0,
                                max_tokens=_env_int_bounded("VIRTUAL_PROTOTYPE_REPAIR_MAX_TOKENS", 28000, 20000, 30000),
                                purpose=f"virtual_prototype_bounded_repair_{repairs_used}",
                                reasoning_effort=_viewport_reasoning_effort("repair"),
                                max_retries=1,
                            ),
                            progress=progress,
                            stage_prefix=f"repair_prototype_{repairs_used}",
                            messages=[
                                "Sol is applying the merged validator and auditor defect ledger",
                                "Recomputing implicated supports, attachments, axes, clearances, and containment",
                                "Checking that repairs preserve unrelated valid geometry and canonical identity",
                                "Running a private regression audit over the repaired prototype",
                                "Sol is still finishing the complete corrected prototype JSON",
                            ],
                            interval_seconds=6.0,
                        )
                        model_calls += 1
                        repaired, repaired_diagnostics = normalize_virtual_prototype(
                            _parse_model(repaired_raw),
                            architecture=architecture,
                            model_authored_only=True,
                        )
                        repaired, repaired_interface_completion = complete_required_interface_envelopes(
                            repaired,
                            architecture,
                            assembly_plan,
                        )
                        interface_completion_history.append({
                            "stage": f"bounded_repair_{repairs_used}",
                            **repaired_interface_completion,
                        })
                        repaired_diagnostics = {
                            **repaired_diagnostics,
                            "canonical_interface_completion": repaired_interface_completion,
                        }
                        repaired_validation = _model_authorship_validation(repaired, architecture, assembly_plan)
                        accepted = _candidate_score(repaired, repaired_validation) >= _candidate_score(prototype, validation)
                        repair_history.append({
                            "cycle": repairs_used,
                            "before_errors": len(_list(validation.get("errors"))),
                            "after_errors": len(_list(repaired_validation.get("errors"))),
                            "before_parts": len(_list(prototype.get("parts"))),
                            "after_parts": len(_list(repaired.get("parts"))),
                            "accepted": accepted,
                            "input_issue_codes": [str(issue.get("code") or "") for issue in repairable[:80] if isinstance(issue, Mapping)],
                        })
                        if accepted:
                            prototype, validation = repaired, repaired_validation
                            diagnostics = {**diagnostics, **repaired_diagnostics}
                            if _candidate_score(repaired, repaired_validation) >= _candidate_score(best, best_validation):
                                best, best_validation = repaired, repaired_validation
                            # The old specialist findings described the pre-repair candidate. Keep
                            # architecture gaps in the original audit ledger, but only deterministic
                            # findings remain pending until the fresh release reviewer re-evaluates geometry.
                            pending_ledger = _merge_specialist_reviews([], validation)
                            yield _packet(progress(
                                f"repaired_prototype_ready_{repairs_used}",
                                f"Repaired prototype ready. Re-running validation and independent release review",
                                "active",
                            ))
                            yield _packet(_prototype_preview_packet(
                                prototype,
                                validation,
                                architecture_revision=architecture_revision,
                                revision_label=f"bounded_repair_{repairs_used}",
                                audit_summary=pending_ledger,
                            ))
                        else:
                            yield _packet(progress(
                                f"repair_regression_rejected_{repairs_used}",
                                "The repair candidate regressed deterministic quality, so Maverick kept the stronger previous prototype for release review",
                                "done",
                            ))
                    except Exception as repair_error:
                        repair_history.append({
                            "cycle": repairs_used,
                            "repair_unavailable": True,
                            "error": str(repair_error)[:320],
                        })
                        diagnostics = {**diagnostics, "repair_model_unavailable": True}
                        yield _packet(progress(
                            f"repair_unavailable_{repairs_used}",
                            "The bounded repair author was unavailable; release review will identify the remaining defects without silently committing them",
                            "done",
                        ))

                if release_reviews_used >= max_release_reviews:
                    break
                release_reviews_used += 1
                yield _packet(progress(
                    f"independent_release_review_{release_reviews_used}",
                    f"Running fresh zero-memory Sol release review ({release_reviews_used}/{max_release_reviews})",
                    "active",
                ))
                try:
                    model_call_attempts += 1
                    review_raw = yield from _run_model_call_with_heartbeats(
                        lambda: call_llm_json(
                            system_prompt=REVIEW_SYSTEM_PROMPT,
                            user_prompt=_build_review_prompt(architecture, prototype, validation, assembly_plan),
                            temperature=0.0,
                            max_tokens=_env_int_bounded("VIRTUAL_PROTOTYPE_REVIEW_MAX_TOKENS", 10000, 7000, 14000),
                            purpose=f"virtual_prototype_independent_review_{release_reviews_used}",
                            reasoning_effort=_viewport_reasoning_effort("review"),
                            max_retries=1,
                        ),
                        progress=progress,
                        stage_prefix=f"release_review_{release_reviews_used}",
                        messages=[
                            "The release auditor is checking the repaired geometry without access to prior reasoning",
                            "Rechecking canonical coverage, support paths, axes, containment, overlaps, and exposed functions",
                            "The release auditor is separating repairable prototype defects from canonical architecture gaps",
                            "The independent release decision is still being completed",
                        ],
                        interval_seconds=6.0,
                    )
                    model_calls += 1
                    final_review = _normalize_review(review_raw, validation)
                except Exception as review_error:
                    reviewer_unavailable = True
                    final_review = {
                        "verdict": "safe_patch" if _list(validation.get("errors")) else "pass",
                        "summary": "Independent release review was unavailable; deterministic validation and the specialist audit panel still ran.",
                        "blocking_issues": [],
                        "repair_instructions": [],
                        "remaining_advisories": [{"code": "INDEPENDENT_RELEASE_REVIEW_UNAVAILABLE", "message": str(review_error)[:320]}],
                    }
                    diagnostics = {**diagnostics, "independent_review_unavailable": True}
                review_history.append({
                    "cycle": release_reviews_used,
                    "verdict": final_review.get("verdict"),
                    "summary": final_review.get("summary"),
                    "blocking_issues": _list(final_review.get("blocking_issues")),
                })

                release_architecture_issues, release_physical_issues = _split_review_blockers(final_review)
                if final_review.get("verdict") == "pass" and not _list(validation.get("errors")) and not release_physical_issues:
                    break

                release_as_specialist = {
                    "reviewer": f"release_review_{release_reviews_used}",
                    "detected_issues": [
                        {
                            **dict(issue),
                            "severity": "blocker",
                            "reviewer": f"release_review_{release_reviews_used}",
                            "repair_instruction": next(iter(_list(final_review.get("repair_instructions"))), "Repair the reviewed physical defect."),
                        }
                        for issue in _list(final_review.get("blocking_issues"))
                        if isinstance(issue, Mapping)
                    ],
                }
                pending_ledger = _merge_specialist_reviews([release_as_specialist], validation)
                if not _list(pending_ledger.get("repairable_issues")) or repairs_used >= max_repair_cycles:
                    break

            if _candidate_score(best, best_validation) > _candidate_score(prototype, validation):
                prototype, validation = best, best_validation

            compiled_interface_count = sum(
                int(item.get("added_count") or 0)
                for item in interface_completion_history
                if isinstance(item, Mapping)
            )
            prototype["architecture_revision"] = architecture_revision
            prototype["generation_provenance"] = {
                "kind": "ai_model_authored_canonical_audited_with_interface_completion" if compiled_interface_count else "ai_model_authored_canonical_audited",
                "backend_geometry_generation": bool(compiled_interface_count),
                "backend_geometry_scope": "requirement_derived_interfaces_only" if compiled_interface_count else "none",
                "source_architecture_revision": architecture_revision,
                "specialist_auditor_count": len(specialist_reviews),
                "repair_cycles": repairs_used,
                "release_review_cycles": release_reviews_used,
            }
            for stale_key in (
                "stale_against_architecture_revision",
                "last_valid_architecture_revision",
                "ai_regeneration_required",
                "stale_reason",
                "preview_only",
            ):
                prototype.pop(stale_key, None)

            errors = _list(validation.get("errors"))
            release_architecture_issues, physical_review_issues = _split_review_blockers(final_review)
            specialist_architecture_issues = _list(audit_ledger.get("architecture_issues"))
            architecture_review_issues: List[Dict[str, Any]] = []
            architecture_seen = set()
            for issue in [*specialist_architecture_issues, *release_architecture_issues]:
                if not isinstance(issue, Mapping):
                    continue
                key = (str(issue.get("code") or ""), str(issue.get("message") or "")[:200])
                if key in architecture_seen:
                    continue
                architecture_seen.add(key)
                architecture_review_issues.append(dict(issue))

            if reviewer_unavailable and not physical_review_issues and _list(pending_ledger.get("repairable_issues")):
                physical_review_issues = [dict(issue) for issue in _list(pending_ledger.get("repairable_issues")) if isinstance(issue, Mapping)]

            authored_parts = _list(prototype.get("parts"))
            if authored_parts:
                prototype["parts"] = _resolve_world_parts(authored_parts)
                prototype["render_projection"] = {
                    "transform_space": "world",
                    "source": "model_authored_hierarchy",
                    "geometry_generated_by_backend": False,
                }

            has_parts = bool(_list(prototype.get("parts")))
            unresolved_count = sum(
                1 for part in _list(prototype.get("parts"))
                if isinstance(part, Mapping) and part.get("placement_mode") in {"unresolved", "estimated"}
            )
            review_blocks = bool(architecture_review_issues)
            auditors_enabled = bool(specialist_names and _env_bool("VIRTUAL_PROTOTYPE_ENABLE_SPECIALIST_AUDITORS", True))
            required_auditor_quorum = min(
                len(specialist_names),
                _env_int_bounded("VIRTUAL_PROTOTYPE_MIN_SUCCESSFUL_AUDITORS", 2, 0, len(SPECIALIST_AUDITOR_PROMPTS)),
            ) if auditors_enabled else 0
            auditor_quorum_met = len(specialist_reviews) >= required_auditor_quorum
            release_review_passed = (
                max_release_reviews == 0
                or (not reviewer_unavailable and final_review.get("verdict") == "pass")
            )
            if not auditor_quorum_met:
                physical_review_issues.append({
                    "code": "VP.AUDITOR_QUORUM_UNAVAILABLE",
                    "severity": "blocker",
                    "message": f"Only {len(specialist_reviews)} of {required_auditor_quorum} required independent Sol auditors returned usable structured reports.",
                    "repair_instruction": "Retry the independent audit panel with compact scene digests before committing the prototype.",
                })
            if not release_review_passed:
                physical_review_issues.append({
                    "code": "VP.RELEASE_REVIEW_NOT_PASSED",
                    "severity": "blocker",
                    "message": "A fresh independent release reviewer did not return a clean pass for the final repaired geometry.",
                    "repair_instruction": "Run another bounded repair/review cycle or leave the artifact as preview-only.",
                })
            can_commit_artifact = bool(
                not working_draft
                and has_parts
                and not errors
                and not physical_review_issues
                and auditor_quorum_met
                and release_review_passed
            )
            can_preview_artifact = has_parts
            status = (
                "complete" if can_commit_artifact and not review_blocks and unresolved_count == 0
                else "partial" if has_parts
                else "needs_architecture_changes"
            )
            remaining_count = len(errors) + len(physical_review_issues) + len(architecture_review_issues)
            deterministic_issue_total = len(_list(_dict(validation.get("canonical_spatial_audit")).get("errors")))
            message = (
                f"Generated a canonical constrained Virtual Prototype with {len(_list(prototype.get('parts')))} model-authored parts. "
                f"Deterministic world-space validation found {deterministic_issue_total} final spatial defect(s); "
                f"{len(specialist_reviews)}/{len(specialist_names)} independent Sol auditors returned usable reports and the merged initial ledger contained {audit_ledger.get('detected_issue_count', 0)} issue(s). "
                f"Maverick ran {repairs_used} bounded repair cycle(s) and {release_reviews_used} fresh release review(s). "
                + ("No release-blocking physical defects remain." if can_commit_artifact else f"{remaining_count} blocker or architecture issue(s) remain surfaced for review; the artifact remains preview-only.")
            )
            fidelity = visual_fidelity_summary(_list(prototype.get("parts")))
            yield _packet(progress("finalize_prototype", "Finalizing the canonical audited prototype, traceability, validation evidence, and release status", "done"))
            yield _packet({"type": "final", "data": {
                "status": status,
                "can_commit": can_commit_artifact,
                "can_preview": can_preview_artifact,
                "preview_only": working_draft or not can_commit_artifact,
                "artifact_conversion_authority": conversion_authority,
                "source_architecture_blockers": source_architecture_blockers,
                "virtual_prototype": prototype if has_parts else None,
                "message": message,
                "validation": validation,
                "audit_summary": {
                    "specialist_auditor_count": len(specialist_reviews),
                    "requested_specialist_auditor_count": len(specialist_names),
                    "required_auditor_quorum": required_auditor_quorum,
                    "auditor_quorum_met": auditor_quorum_met,
                    "release_review_passed": release_review_passed,
                    "detected_issue_count": audit_ledger.get("detected_issue_count", 0),
                    "initial_repairable_issue_count": audit_ledger.get("repairable_issue_count", 0),
                    "architecture_issue_count": len(architecture_review_issues),
                    "remaining_physical_issue_count": len(physical_review_issues) + len(errors),
                    "repair_cycles": repairs_used,
                    "release_review_cycles": release_reviews_used,
                },
                "diagnostics": {
                    **diagnostics,
                    "generation_mode": "ai_generated_reviewed",
                    "generation_pipeline": "canonical_parallel_sol_audit_repair",
                    "model_authored_only": True,
                    "backend_geometry_generation": bool(compiled_interface_count),
                    "backend_geometry_scope": "requirement_derived_interfaces_only" if compiled_interface_count else "none",
                    "canonical_interface_completion_history": interface_completion_history,
                    "model_calls": model_calls,
                    "model_call_attempts": model_call_attempts,
                    "constraint_plan_enabled": use_constraint_plan,
                    "constraint_plan": assembly_plan,
                    "specialist_auditor_count": len(specialist_reviews),
                    "requested_specialist_auditor_count": len(specialist_names),
                    "required_auditor_quorum": required_auditor_quorum,
                    "auditor_quorum_met": auditor_quorum_met,
                    "release_review_passed": release_review_passed,
                    "specialist_reviews": specialist_reviews,
                    "specialist_errors": specialist_errors,
                    "canonical_audit_ledger": audit_ledger,
                    "independent_review_cycles": len(review_history),
                    "reviewer_unavailable": reviewer_unavailable,
                    "review_history": review_history,
                    "repair_history": repair_history,
                    "final_review": final_review,
                    "architecture_review_issues": architecture_review_issues,
                    "physical_review_issues": physical_review_issues,
                    "visual_fidelity": fidelity,
                    "unresolved_part_count": unresolved_count,
                    "commit_policy": (
                        "blocked_by_reviewed_physical_geometry" if physical_review_issues or errors
                        else "structurally_valid_partial_allowed" if review_blocks
                        else "canonical_audited_model_authored"
                    ),
                },
                "blockers": [*errors, *physical_review_issues, *architecture_review_issues],
                "architecture_change_proposals": [],
            }})
        except Exception as error:
            log_backend_exception("Virtual Prototype generation", error)
            yield _packet({"type": "final", "data": {
                "status": "failed",
                "can_commit": False,
                "can_preview": False,
                "virtual_prototype": None,
                **frontend_safe_error("The Virtual Prototype Agent could not complete this conversion. The current architecture and existing artifacts were left unchanged.", "virtual_prototype_generation_failed"),
            }})

    return Response(generate(), mimetype="application/x-ndjson")

