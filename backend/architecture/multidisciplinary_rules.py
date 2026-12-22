"""Deterministic multidisciplinary architecture validation.

These rules operate on the canonical system-model extensions rather than on
product names.  They complement the electronic graph validator by checking
compute partitioning, software deployment, FPGA/HDL responsibilities, domains,
control loops, networks, mechanics, safety, redundancy, data flow, and
cross-domain traceability.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

try:
    from domain._utils import as_dict, as_list, clean_id, text, unique_strings
    from domain.architecture_extensions import EXTENSION_COLLECTIONS
except ImportError:  # pragma: no cover - package import path
    from ..domain._utils import as_dict, as_list, clean_id, text, unique_strings
    from ..domain.architecture_extensions import EXTENSION_COLLECTIONS

SEVERITY_ORDER = {
    "blocker": 0,
    "critical": 1,
    "major": 2,
    "minor": 3,
    "informational": 4,
}

CATEGORY_BY_PREFIX = {
    "REQ": "requirements_interpretation",
    "SYSTEM": "system_completeness",
    "ELECTRICAL": "electrical_correctness",
    "MECHANICAL": "mechanical_completeness",
    "SOFTWARE": "software_firmware_correctness",
    "FPGA": "software_firmware_correctness",
    "INTERFACE": "interface_correctness",
    "NETWORK": "interface_correctness",
    "POWER": "power_integrity",
    "ISOLATION": "power_integrity",
    "SAFETY": "safety_fault_handling",
    "TRACE": "requirement_traceability",
    "CROSS": "cross_domain_consistency",
    "MANUFACTURING": "manufacturability",
    "CLARITY": "clarity_usability",
    "CONTROL": "system_completeness",
    "REDUNDANCY": "safety_fault_handling",
    "REALTIME": "software_firmware_correctness",
    "THERMAL": "mechanical_completeness",
}


def _token(value: Any) -> str:
    return str(value or "").strip()


def _record_text(item: Mapping[str, Any], *keys: str) -> str:
    return " ".join(_token(item.get(key)).lower() for key in keys if item.get(key) not in (None, ""))


def _issue(
    code: str,
    severity: str,
    subsystem: str,
    subject_id: Any,
    failure_type: str,
    description: str,
    *,
    evidence: Any = None,
    expected_behavior: str = "",
    recommended_correction: str = "",
    deterministic: bool = True,
    architecture_id: str = "",
    system_category: str = "",
    complexity_level: int | None = None,
    component_or_interface: str = "",
) -> dict[str, Any]:
    prefix = code.split(".", 1)[0]
    severity = severity if severity in SEVERITY_ORDER else "major"
    return {
        "id": clean_id(f"{code}_{subject_id}", code.lower().replace(".", "_")),
        "architecture_id": architecture_id,
        "system_category": system_category,
        "complexity_level": complexity_level,
        "severity": severity,
        "affected_subsystem": subsystem,
        "affected_component_or_interface": component_or_interface or _token(subject_id),
        "failure_type": failure_type,
        "code": code,
        "description": description,
        "evidence": evidence if evidence is not None else {},
        "expected_behavior": expected_behavior,
        "recommended_correction": recommended_correction,
        "deterministic": bool(deterministic),
        "model_generated": not bool(deterministic),
        "blocking": severity in {"blocker", "critical"},
        "score_category": CATEGORY_BY_PREFIX.get(prefix, "cross_domain_consistency"),
    }


def _model_from(value: Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(value.get("system_model"), Mapping):
        return value["system_model"]
    if isinstance(value.get("architecture"), Mapping):
        architecture = value["architecture"]
        if isinstance(architecture.get("system_model"), Mapping):
            return architecture["system_model"]
        return architecture
    return value


def _all_entity_ids(model: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    for collection in (
        "requirements", "functions", "subsystems", "components", "software_elements", "interfaces",
        *EXTENSION_COLLECTIONS,
    ):
        for item in as_list(model.get(collection)):
            if isinstance(item, Mapping) and _token(item.get("id")):
                ids.add(_token(item.get("id")))
    return ids


def _component_ids(model: Mapping[str, Any]) -> set[str]:
    return {
        _token(item.get("id"))
        for item in as_list(model.get("components"))
        if isinstance(item, Mapping) and _token(item.get("id"))
    }


def _interface_ids(model: Mapping[str, Any]) -> set[str]:
    return {
        _token(item.get("id"))
        for item in as_list(model.get("interfaces"))
        if isinstance(item, Mapping) and _token(item.get("id"))
    }


def _component_map(model: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        _token(item.get("id")): item
        for item in as_list(model.get("components"))
        if isinstance(item, Mapping) and _token(item.get("id"))
    }


def _extension_records(model: Mapping[str, Any], name: str) -> list[Mapping[str, Any]]:
    return [item for item in as_list(model.get(name)) if isinstance(item, Mapping)]


def _is_fpga_component(component: Mapping[str, Any]) -> bool:
    return bool(re.search(r"\b(?:fpga|zynq|versal|artix|kintex|virtex|cyclone|arria|lattice|ice40|ecp5)\b", _record_text(
        component, "label", "kind", "type", "role", "exact_part"
    ), re.I))


def _is_programmable_component(component: Mapping[str, Any]) -> bool:
    return bool(re.search(r"\b(?:controller|microcontroller|mcu|processor|computer|plc|fpga|soc|jetson|raspberry|beaglebone|stm32|esp32|rp2040|avr|pic)\b", _record_text(
        component, "label", "kind", "type", "role", "exact_part"
    ), re.I))


def _is_safety_critical_text(value: str) -> bool:
    text = str(value or "")
    # Safety scope must come from explicit system intent, not incidental words
    # in generic requirements. Word boundaries also prevent supplier/part text
    # from accidentally activating the hazard-model gate.
    return bool(re.search(
        r"\b(?:medical device|aerospace|automotive|autonomous vehicle|high[- ]voltage|"
        r"electrical grid|safety[- ]critical|fault[- ]tolerant|emergency stop|e-stop|"
        r"life support|SIL(?:\s*[1-4])?|ASIL(?:\s*[A-D])?)\b",
        text,
        re.I,
    ))


def _safety_context_text(model: Mapping[str, Any], category: str) -> str:
    """Use system intent, not supplier adjectives, to decide safety scope."""
    values = [_token(model.get("title")), _token(model.get("summary")), _token(category)]
    for collection in ("requirements", "subsystems"):
        for item in as_list(model.get(collection)):
            if isinstance(item, Mapping):
                values.append(_record_text(item, "id", "label", "title", "statement", "description", "role", "purpose", "value"))
    return " ".join(values).lower()


def _model_text(model: Mapping[str, Any]) -> str:
    values = [_token(model.get("title")), _token(model.get("summary"))]
    for collection in ("requirements", "components", "subsystems", "software_elements"):
        for item in as_list(model.get(collection)):
            if isinstance(item, Mapping):
                values.append(_record_text(item, "id", "label", "title", "statement", "description", "role", "kind", "type", "exact_part", "purpose"))
    return " ".join(values).lower()


def _metadata(model: Mapping[str, Any], context: Mapping[str, Any] | None) -> tuple[str, str, int | None]:
    context = context or {}
    architecture_id = _token(context.get("architecture_id") or model.get("project_id") or model.get("id"))
    category = _token(context.get("system_category") or model.get("system_category"))
    level_raw = context.get("complexity_level") or model.get("complexity_level")
    try:
        level = int(level_raw) if level_raw not in (None, "") else None
    except (TypeError, ValueError):
        level = None
    return architecture_id, category, level


def validate_multidisciplinary_architecture(
    value: Mapping[str, Any],
    *,
    context: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    model = _model_from(value)
    issues: list[dict[str, Any]] = []
    architecture_id, category, level = _metadata(model, context)
    components = _component_map(model)
    component_ids = set(components)
    interface_ids = _interface_ids(model)
    all_ids = _all_entity_ids(model)
    model_text = _model_text(model)

    def add(code: str, severity: str, subsystem: str, subject_id: Any, failure_type: str, description: str, **kwargs: Any) -> None:
        issues.append(_issue(
            code, severity, subsystem, subject_id, failure_type, description,
            architecture_id=architecture_id,
            system_category=category,
            complexity_level=level,
            **kwargs,
        ))

    compute_nodes = _extension_records(model, "compute_nodes")
    deployments = _extension_records(model, "software_deployments")
    programmable_logic = _extension_records(model, "programmable_logic")
    clock_domains = _extension_records(model, "clock_domains")
    reset_domains = _extension_records(model, "reset_domains")
    power_domains = _extension_records(model, "power_domains")
    isolation_boundaries = _extension_records(model, "isolation_boundaries")
    control_loops = _extension_records(model, "control_loops")
    networks = _extension_records(model, "networks")
    mechanical_constraints = _extension_records(model, "mechanical_constraints")
    safety_functions = _extension_records(model, "safety_functions")
    redundancy_groups = _extension_records(model, "redundancy_groups")
    real_time_constraints = _extension_records(model, "real_time_constraints")
    data_flows = _extension_records(model, "data_flows")
    thermal_zones = _extension_records(model, "thermal_zones")

    compute_by_component = {_token(item.get("component_id")): item for item in compute_nodes if _token(item.get("component_id"))}
    deployments_by_target = {_token(item.get("target_component_id")): item for item in deployments if _token(item.get("target_component_id"))}

    # Compute partition and deployment.
    for component_id, component in components.items():
        if not _is_programmable_component(component):
            continue
        if component_id not in compute_by_component:
            add(
                "SYSTEM.COMPUTE_ROLE_MISSING", "major", "compute", component_id,
                "compute_role_missing",
                "Programmable component has no canonical compute role or execution model.",
                evidence={"component": component_id},
                expected_behavior="Assign each MCU, MPU, PLC, FPGA, GPU, or safety controller a role and responsibility boundary.",
                recommended_correction="Create a compute_node record with role, execution model, responsibilities, criticality, and domain assignments.",
            )
        if component_id not in deployments_by_target and not _is_fpga_component(component):
            add(
                "SOFTWARE.DEPLOYMENT_TARGET_MISSING", "major", "software", component_id,
                "software_deployment_missing",
                "Programmable processor/controller has no software deployment record.",
                evidence={"component": component_id},
                expected_behavior="Every software-bearing compute target owns a runtime, modules/tasks/processes, update, recovery, and security boundary.",
                recommended_correction="Add a software_deployment bound to the component and allocate software elements to it.",
            )

    for deployment in deployments:
        target = _token(deployment.get("target_component_id"))
        if target not in component_ids:
            add(
                "CROSS.SOFTWARE_TARGET_NOT_FOUND", "blocker", "software", deployment.get("id"),
                "software_hardware_reference_missing",
                "Software deployment references a compute target that does not exist in the hardware architecture.",
                evidence={"target_component_id": target},
                expected_behavior="Software deployment targets must resolve to canonical components.",
                recommended_correction="Bind the deployment to an existing compute component or add the missing hardware component as an explicit design decision.",
            )
        if not _token(deployment.get("runtime")):
            add(
                "SOFTWARE.RUNTIME_MISSING", "major", "software", deployment.get("id"),
                "runtime_missing",
                "Software deployment does not define bare metal, RTOS, Linux/process, PLC runtime, or another execution model.",
                evidence={"target_component_id": target},
                expected_behavior="The runtime model must match the selected compute target and timing obligations.",
                recommended_correction="Specify runtime/OS, task or process ownership, boot path, update, and recovery behavior.",
            )
        connected = bool(re.search(r"wifi|ethernet|cellular|cloud|usb|network|bluetooth", model_text, re.I))
        if connected and not _token(deployment.get("update_strategy")):
            add(
                "SOFTWARE.UPDATE_STRATEGY_MISSING", "major", "software", deployment.get("id"),
                "update_recovery_missing",
                "Connected software target has no update/rollback strategy.",
                evidence={"target_component_id": target},
                expected_behavior="Production-connected targets define authenticated update, rollback, recovery, and version compatibility.",
                recommended_correction="Add update and recovery strategy plus secure-boot/debug-port obligations.",
            )

    # FPGA / programmable logic distinction.
    fpga_ids = {component_id for component_id, component in components.items() if _is_fpga_component(component)}
    logic_by_component = {_token(item.get("component_id")): item for item in programmable_logic if _token(item.get("component_id"))}
    clock_ids = {_token(item.get("id")) for item in clock_domains}
    reset_ids = {_token(item.get("id")) for item in reset_domains}
    for component_id in fpga_ids:
        logic = logic_by_component.get(component_id)
        if not logic:
            add(
                "FPGA.LOGIC_MODEL_MISSING", "blocker", "programmable_logic", component_id,
                "fpga_logic_missing",
                "FPGA component is represented as generic firmware/compute without an HDL architecture.",
                evidence={"component_id": component_id},
                expected_behavior="FPGA systems distinguish HDL modules, processor firmware, clocks, resets, memory, fabric interfaces, and timing-critical paths.",
                recommended_correction="Add programmable_logic with logical modules, clock/reset domains, memory/processor interfaces, timing constraints, and verification artifacts.",
            )
            continue
        if not as_list(logic.get("logical_modules")):
            add(
                "FPGA.HDL_MODULES_MISSING", "major", "programmable_logic", logic.get("id"),
                "hdl_partition_missing",
                "Programmable-logic record contains no logical module partition.",
                evidence={"component_id": component_id},
                expected_behavior="The architecture identifies major fabric blocks and responsibilities without pretending they are processor firmware.",
                recommended_correction="Define logical modules, interfaces, data paths, and verification ownership.",
            )
        missing_clocks = [value for value in unique_strings(logic.get("clock_domain_ids")) if value not in clock_ids]
        if not unique_strings(logic.get("clock_domain_ids")) or missing_clocks:
            add(
                "FPGA.CLOCK_DOMAIN_MISSING", "blocker", "programmable_logic", logic.get("id"),
                "clock_domain_missing",
                "FPGA logic has no complete clock-domain definition.",
                evidence={"declared_clock_domain_ids": unique_strings(logic.get("clock_domain_ids")), "missing_ids": missing_clocks},
                expected_behavior="Every synchronous fabric region has a source, frequency/range, consumers, CDC policy, and timing constraints.",
                recommended_correction="Create clock_domain records and bind all modules/interfaces, including CDC boundaries.",
            )
        missing_resets = [value for value in unique_strings(logic.get("reset_domain_ids")) if value not in reset_ids]
        if not unique_strings(logic.get("reset_domain_ids")) or missing_resets:
            add(
                "FPGA.RESET_DOMAIN_MISSING", "critical", "programmable_logic", logic.get("id"),
                "reset_domain_missing",
                "FPGA logic has no complete reset-domain and sequencing definition.",
                evidence={"declared_reset_domain_ids": unique_strings(logic.get("reset_domain_ids")), "missing_ids": missing_resets},
                expected_behavior="Resets define source, polarity, assertion/deassertion behavior, synchronization, and power/clock sequencing.",
                recommended_correction="Add reset_domain records and safe output state during configuration and reset.",
            )
        if not as_list(logic.get("timing_constraints")):
            add(
                "FPGA.TIMING_CONSTRAINTS_MISSING", "major", "programmable_logic", logic.get("id"),
                "timing_constraints_missing",
                "FPGA architecture has no timing-constraint obligations.",
                evidence={"component_id": component_id},
                expected_behavior="Clock definitions, I/O delays, false/multicycle paths, CDC, and implementation timing closure are explicit.",
                recommended_correction="Add timing constraints and simulation/synthesis/static-timing verification artifacts.",
            )

    # Power domains and isolation.
    if any(re.search(r"consumes_power|requires_positive|battery|supply|power", _record_text(component, "capabilities", "role", "kind", "type", "label"), re.I) for component in components.values()) and not power_domains:
        add(
            "POWER.DOMAIN_MODEL_MISSING", "blocker", "power", "architecture",
            "power_domain_missing",
            "Powered architecture has no canonical power-domain model.",
            evidence={"component_count": len(components)},
            expected_behavior="Power sources, rails, returns, consumers, protection, sequencing, and isolation are represented as typed domains.",
            recommended_correction="Derive or author power_domain records from the live source/protection/conversion/load graph.",
        )
    for domain in power_domains:
        domain_id = _token(domain.get("id"))
        consumers = unique_strings(domain.get("consumer_component_ids"))
        sources = unique_strings(domain.get("source_component_ids"))
        if consumers and not sources:
            add(
                "POWER.DOMAIN_SOURCE_MISSING", "blocker", "power", domain_id,
                "power_source_missing",
                "Power domain has consumers but no operating source or upstream converter.",
                evidence={"consumer_component_ids": consumers},
                expected_behavior="Every power domain traces to a source through protection/distribution/conversion.",
                recommended_correction="Bind the domain to an existing source or create a provisional source/converter obligation with explicit uncertainty.",
            )
        if consumers and not _token(domain.get("return_reference")) and not unique_strings(domain.get("return_net_ids")):
            add(
                "POWER.DOMAIN_RETURN_MISSING", "blocker", "power", domain_id,
                "return_reference_missing",
                "Power domain lacks a defined return/reference path.",
                evidence={"consumer_component_ids": consumers},
                expected_behavior="Positive and return trees are modeled together and share a traceable source reference.",
                recommended_correction="Bind return nets/reference and verify isolation boundaries rather than assuming global ground.",
            )
        unknown_components = [value for value in [*sources, *consumers, *unique_strings(domain.get("protection_component_ids"))] if value and value not in component_ids]
        if unknown_components:
            add(
                "CROSS.POWER_DOMAIN_COMPONENT_MISSING", "blocker", "power", domain_id,
                "power_domain_reference_missing",
                "Power domain references components absent from the canonical graph.",
                evidence={"missing_component_ids": unknown_components},
                expected_behavior="All power-domain members resolve to canonical components.",
                recommended_correction="Repair IDs or add the missing source/converter/load components before release.",
            )

    power_domain_ids = {_token(item.get("id")) for item in power_domains}
    for boundary in isolation_boundaries:
        boundary_id = _token(boundary.get("id"))
        from_domain = _token(boundary.get("from_domain_id"))
        to_domain = _token(boundary.get("to_domain_id"))
        if from_domain and from_domain not in power_domain_ids or to_domain and to_domain not in power_domain_ids:
            add(
                "ISOLATION.DOMAIN_REFERENCE_MISSING", "blocker", "isolation", boundary_id,
                "isolation_domain_missing",
                "Isolation boundary is not bound to two valid power/reference domains.",
                evidence={"from_domain_id": from_domain, "to_domain_id": to_domain},
                expected_behavior="Every galvanic boundary separates two explicit domains and lists the crossing components/interfaces.",
                recommended_correction="Bind both sides, isolation components, signal/power crossings, and PE/shield policy.",
            )
        if not unique_strings(boundary.get("isolation_component_ids")) and not unique_strings(boundary.get("interface_ids")):
            add(
                "ISOLATION.BOUNDARY_INCOMPLETE", "critical", "isolation", boundary_id,
                "isolation_implementation_missing",
                "Isolation boundary has no isolator, transformer, isolated transceiver, or crossing interface.",
                evidence={},
                expected_behavior="An isolation claim maps to physical components and each crossing conductor.",
                recommended_correction="Select or provision an isolation stage and add working-voltage, surge, creepage, clearance, and grounding obligations.",
            )

    # Control loops and real-time behavior.
    for loop in control_loops:
        loop_id = _token(loop.get("id"))
        missing_groups = [
            name for name, values in (
                ("sensor_ids", unique_strings(loop.get("sensor_ids"))),
                ("controller_ids", unique_strings(loop.get("controller_ids"))),
                ("actuator_ids", unique_strings(loop.get("actuator_ids"))),
            ) if not values
        ]
        unknown = [
            value for value in unique_strings([
                *unique_strings(loop.get("sensor_ids")),
                *unique_strings(loop.get("controller_ids")),
                *unique_strings(loop.get("actuator_ids")),
                *unique_strings(loop.get("setpoint_source_ids")),
            ]) if value not in all_ids
        ]
        if missing_groups or unknown:
            add(
                "CONTROL.LOOP_INCOMPLETE", "blocker", "control", loop_id,
                "control_loop_incomplete",
                "Closed-loop control record is missing sensor, controller, actuator, or valid endpoint references.",
                evidence={"missing_groups": missing_groups, "unknown_ids": unknown},
                expected_behavior="Every loop traces setpoint -> controller -> command -> actuator -> plant -> sensor -> feedback, with safe-state behavior.",
                recommended_correction="Bind real components/interfaces and define sample rate, latency, saturation, stability, and fault response.",
            )
        if loop.get("sample_rate_hz") in (None, "") and loop.get("latency_budget_ms") in (None, ""):
            add(
                "CONTROL.TIMING_UNDEFINED", "major", "control", loop_id,
                "control_timing_missing",
                "Control loop has no sample-rate or latency budget.",
                evidence={},
                expected_behavior="Timing budgets are allocated across sensing, compute, communication, and actuation.",
                recommended_correction="Specify period, deadline, jitter, latency, and stale-data behavior as real-time constraints.",
            )

    if (control_loops or re.search(r"real[- ]?time|deterministic|ethercat|motion control|safety controller", model_text, re.I)) and not real_time_constraints:
        add(
            "REALTIME.CONSTRAINTS_MISSING", "major", "software", "architecture",
            "real_time_constraints_missing",
            "Architecture claims real-time or deterministic behavior without deadline/jitter/WCET constraints.",
            evidence={},
            expected_behavior="Real-time obligations include owner, period, deadline, jitter, scheduling, and miss consequence.",
            recommended_correction="Add real_time_constraint records and allocate them to tasks, interrupts, DMA, networks, and control loops.",
        )

    # Networks.
    deterministic_protocols = {"ethercat", "profinet", "canopen", "tsn", "safetybus", "sercos"}
    for network in networks:
        network_id = _token(network.get("id"))
        protocol = clean_id(network.get("protocol"), "")
        nodes = unique_strings(network.get("node_ids"))
        unknown_nodes = [value for value in nodes if value not in component_ids]
        unknown_interfaces = [value for value in unique_strings(network.get("interface_ids")) if value not in interface_ids]
        if not protocol:
            add(
                "NETWORK.PROTOCOL_MISSING", "major", "network", network_id,
                "network_protocol_missing",
                "Network has no selected operating protocol.",
                evidence={"node_ids": nodes},
                expected_behavior="The architecture selects one operating transport per function and keeps alternatives non-operating.",
                recommended_correction="Set protocol, topology, node roles, addressing, physical layer, and connector/cable requirements.",
            )
        if len(nodes) < 2 or unknown_nodes or unknown_interfaces:
            add(
                "NETWORK.ENDPOINTS_INVALID", "blocker", "network", network_id,
                "network_endpoint_missing",
                "Network does not contain two valid nodes/interfaces.",
                evidence={"node_ids": nodes, "unknown_node_ids": unknown_nodes, "unknown_interface_ids": unknown_interfaces},
                expected_behavior="Every network relationship resolves to valid endpoint components and interfaces.",
                recommended_correction="Repair node/interface ownership and conductor completeness for the selected protocol.",
            )
        if protocol in deterministic_protocols and clean_id(network.get("determinism"), "") in {"", "best_effort"}:
            add(
                "NETWORK.DETERMINISM_UNDEFINED", "major", "network", network_id,
                "deterministic_network_constraints_missing",
                "Industrial/deterministic network has no cycle-time, synchronization, or failure behavior.",
                evidence={"protocol": protocol},
                expected_behavior="Deterministic networks define topology, cycle time, synchronization, jitter, redundancy, and loss response.",
                recommended_correction="Add cycle-time and synchronization obligations plus physical-layer/termination constraints.",
            )
        if protocol in {"can", "canopen", "rs_485", "modbus"} and not _token(network.get("termination")):
            add(
                "NETWORK.TERMINATION_UNDEFINED", "major", "network", network_id,
                "network_termination_missing",
                "Differential multi-drop network lacks a termination/biasing policy.",
                evidence={"protocol": protocol},
                expected_behavior="Bus topology identifies endpoint termination, biasing, shielding, grounding, and stub limits.",
                recommended_correction="Add network termination and cable/connector constraints without inventing exact values when topology is unresolved.",
            )

    # Mechanics / thermal / manufacturing.
    moving_or_physical = any(re.search(r"motor|actuator|wheel|propeller|pump|valve|frame|chassis|enclosure|mount|camera|lidar|antenna", _record_text(component, "label", "kind", "type", "role"), re.I) for component in components.values())
    if moving_or_physical and not mechanical_constraints:
        add(
            "MECHANICAL.CONSTRAINTS_MISSING", "major", "mechanical", "architecture",
            "mechanical_integration_missing",
            "Physical/moving architecture has no component-specific mechanical integration constraints.",
            evidence={},
            expected_behavior="Mounting, load paths, clearances, access, routing, cooling, sealing, vibration, FOV, antenna, mass, and CG derive from the actual architecture.",
            recommended_correction="Add mechanical_constraint records tied to components and requirements rather than generic prose.",
        )
    for constraint in mechanical_constraints:
        constraint_id = _token(constraint.get("id"))
        unknown = [value for value in unique_strings(constraint.get("component_ids")) if value not in component_ids]
        if unknown:
            add(
                "CROSS.MECHANICAL_COMPONENT_MISSING", "blocker", "mechanical", constraint_id,
                "mechanical_reference_missing",
                "Mechanical constraint references components not present in the architecture.",
                evidence={"missing_component_ids": unknown},
                expected_behavior="Mechanical constraints bind to the parts they locate, support, protect, cool, or make serviceable.",
                recommended_correction="Repair component IDs or add the missing physical assemblies.",
            )
        if not _token(constraint.get("description")):
            add(
                "MECHANICAL.CONSTRAINT_DESCRIPTION_MISSING", "minor", "mechanical", constraint_id,
                "mechanical_constraint_vague",
                "Mechanical constraint has no actionable description.",
                evidence={},
                expected_behavior="Each constraint states what is constrained, why, and how it will be verified.",
                recommended_correction="Add measurable geometry, load, environment, manufacturing, access, or verification details.",
            )

    high_heat = bool(re.search(r"gpu|jetson|fpga|inverter|motor drive|high power|sealed enclosure|battery pack|power electronics", model_text, re.I))
    if high_heat and not thermal_zones:
        add(
            "THERMAL.ZONE_MODEL_MISSING", "major", "mechanical", "architecture",
            "thermal_architecture_missing",
            "Thermally significant architecture has no heat-flow/zone model.",
            evidence={},
            expected_behavior="Dissipation, cooling path, airflow/conduction, sensors, derating, and temperature limits are allocated.",
            recommended_correction="Add thermal_zone records and verification obligations tied to actual heat sources and enclosure constraints.",
        )

    # Safety and redundancy.
    safety_critical = _is_safety_critical_text(_safety_context_text(model, category))
    if safety_critical and not safety_functions:
        add(
            "SAFETY.FUNCTION_MODEL_MISSING", "critical", "safety", "architecture",
            "safety_function_missing",
            "Safety-critical architecture has no explicit hazard-to-safe-state function model.",
            evidence={},
            expected_behavior="Each critical hazard maps detection, logic, actuation, safe state, response time, independence, diagnostics, and reset policy.",
            recommended_correction="Add safety_function records based on a hazard analysis and keep safety claims unverified until evidence exists.",
        )
    for safety in safety_functions:
        safety_id = _token(safety.get("id"))
        required_fields = {
            "hazard": _token(safety.get("hazard")),
            "safe_state": _token(safety.get("safe_state")),
            "detection_component_ids": unique_strings(safety.get("detection_component_ids")),
            "logic_component_ids": unique_strings(safety.get("logic_component_ids")),
            "actuation_component_ids": unique_strings(safety.get("actuation_component_ids")),
        }
        missing = [key for key, value in required_fields.items() if not value]
        referenced = unique_strings([
            *unique_strings(safety.get("detection_component_ids")),
            *unique_strings(safety.get("logic_component_ids")),
            *unique_strings(safety.get("actuation_component_ids")),
        ])
        unknown = [value for value in referenced if value not in component_ids]
        if missing or unknown:
            add(
                "SAFETY.FUNCTION_INCOMPLETE", "critical", "safety", safety_id,
                "safety_function_incomplete",
                "Safety function lacks a complete detection-logic-actuation-safe-state chain.",
                evidence={"missing_fields": missing, "unknown_component_ids": unknown},
                expected_behavior="Safety functions remain independent and testable with complete physical and logical paths.",
                recommended_correction="Bind valid components/interfaces and add response-time, diagnostic, reset, and integrity-level obligations.",
            )

    for group in redundancy_groups:
        group_id = _token(group.get("id"))
        members = unique_strings(group.get("member_ids"))
        unknown = [value for value in members if value not in all_ids]
        if len(members) < 2 or unknown or not _token(group.get("failover")):
            add(
                "REDUNDANCY.GROUP_INCOMPLETE", "critical", "redundancy", group_id,
                "redundancy_architecture_incomplete",
                "Redundancy group lacks two valid members, failover behavior, or valid references.",
                evidence={"member_ids": members, "unknown_ids": unknown},
                expected_behavior="Redundancy defines independence, voting/failover, fault detection, degraded mode, and common-cause mitigation.",
                recommended_correction="Complete the redundancy group and verify that supposedly redundant members do not share unmodeled single points of failure.",
            )
        if not _token(group.get("common_cause_mitigation")):
            add(
                "REDUNDANCY.COMMON_CAUSE_UNDEFINED", "major", "redundancy", group_id,
                "common_cause_analysis_missing",
                "Redundant architecture has no common-cause mitigation.",
                evidence={"member_ids": members},
                expected_behavior="Power, clock, network, software, sensing, and physical dependencies are checked for shared failure modes.",
                recommended_correction="Document separation/diversity and identify remaining shared dependencies.",
            )

    # Data flow and cross-domain consistency.
    for flow in data_flows:
        flow_id = _token(flow.get("id"))
        sources = unique_strings(flow.get("source_ids"))
        sinks = unique_strings(flow.get("sink_ids"))
        unknown = [value for value in [*sources, *sinks] if value not in all_ids]
        unknown_interfaces = [value for value in unique_strings(flow.get("interface_ids")) if value not in interface_ids and value not in all_ids]
        if not sources or not sinks or unknown or unknown_interfaces:
            add(
                "CROSS.DATA_FLOW_ENDPOINT_MISSING", "blocker", "data_flow", flow_id,
                "data_flow_incomplete",
                "Data flow lacks valid source, sink, or path interfaces.",
                evidence={"source_ids": sources, "sink_ids": sinks, "unknown_ids": unknown, "unknown_interface_ids": unknown_interfaces},
                expected_behavior="High-bandwidth and safety-relevant data paths trace from acquisition through processing, storage/networking, and consumers.",
                recommended_correction="Bind valid components/interfaces and allocate bandwidth, latency, storage, and security constraints.",
            )

    # Requirement traceability.
    requirements = [item for item in as_list(model.get("requirements")) if isinstance(item, Mapping)]
    functions = [item for item in as_list(model.get("functions")) if isinstance(item, Mapping)]
    subsystems = [item for item in as_list(model.get("subsystems")) if isinstance(item, Mapping)]
    interfaces = [item for item in as_list(model.get("interfaces")) if isinstance(item, Mapping)]
    verification = [item for item in as_list(model.get("verification_items")) if isinstance(item, Mapping)]
    trace_records: list[Mapping[str, Any]] = [
        *functions, *subsystems, *components.values(), *interfaces, *verification,
        *compute_nodes, *deployments, *programmable_logic, *clock_domains, *reset_domains,
        *power_domains, *isolation_boundaries, *control_loops, *networks,
        *mechanical_constraints, *safety_functions, *redundancy_groups,
        *real_time_constraints, *data_flows, *thermal_zones,
    ]
    for requirement in requirements:
        requirement_id = _token(requirement.get("id"))
        covered = any(requirement_id in unique_strings(record.get("requirement_ids")) for record in trace_records)
        if not covered:
            severity = "critical" if clean_id(requirement.get("priority"), "required") in {"critical", "safety", "mandatory"} else "major"
            add(
                "TRACE.REQUIREMENT_UNCOVERED", severity, "traceability", requirement_id,
                "requirement_trace_missing",
                "Requirement does not map to a function, subsystem, component, interface, or verification obligation.",
                evidence={"requirement_id": requirement_id},
                expected_behavior="Every requirement has implementation and verification allocations.",
                recommended_correction="Add requirement_ids to the implementing entities and create an acceptance/verification obligation.",
            )
        if not _token(requirement.get("verification_method")) and not _token(requirement.get("acceptance_criteria")):
            add(
                "REQ.VERIFICATION_METHOD_MISSING", "major", "requirements", requirement_id,
                "requirement_verification_missing",
                "Requirement has no verification method or acceptance criteria.",
                evidence={},
                expected_behavior="Requirements are objectively pass/fail and trace to a test, analysis, inspection, or demonstration.",
                recommended_correction="Add measurable condition, units/tolerance where relevant, verification method, and acceptance criteria.",
            )

    # Manufacturability and clarity checks.
    materials = [item for item in as_list(model.get("materials")) if isinstance(item, Mapping)]
    if not materials and isinstance(value.get("materials"), list):
        materials = [item for item in value.get("materials") if isinstance(item, Mapping)]
    if not materials and isinstance(value.get("architecture"), Mapping):
        materials = [item for item in as_list(value["architecture"].get("materials")) if isinstance(item, Mapping)]
    vague_components = [component_id for component_id, component in components.items() if re.fullmatch(r"(?:sensor|controller|processor|power system|mechanical system|communications?|peripherals?|electronics?)", _token(component.get("label")).lower())]
    if vague_components:
        add(
            "CLARITY.VAGUE_COMPONENTS", "minor", "clarity", "architecture",
            "vague_component_identity",
            "Architecture contains generic component labels that hide physical or functional boundaries.",
            evidence={"component_ids": vague_components},
            expected_behavior="Components represent selected modules/ICs or precise unresolved roles with clear boundaries.",
            recommended_correction="Split vague nodes and record selection constraints/uncertainty without inventing exact parts.",
        )
    if moving_or_physical and not any(_token(item.get("manufacturing_process")) or _token(item.get("service_access")) for item in mechanical_constraints):
        add(
            "MANUFACTURING.ASSEMBLY_SERVICE_UNDEFINED", "minor", "manufacturing", "architecture",
            "manufacturing_service_missing",
            "Physical architecture does not identify manufacturing/assembly or service-access constraints.",
            evidence={},
            expected_behavior="Production-oriented designs consider assembly sequence, tolerances, fastening, harnessing, test access, and replacement.",
            recommended_correction="Add manufacturing process and service-access fields to relevant mechanical constraints.",
        )

    issues.sort(key=lambda item: (SEVERITY_ORDER.get(item["severity"], 9), item["code"], item["affected_component_or_interface"]))
    return issues


def summarize_multidisciplinary_issues(issues: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    values = [dict(item) for item in issues if isinstance(item, Mapping)]
    return {
        "total": len(values),
        "by_severity": {
            severity: sum(1 for item in values if item.get("severity") == severity)
            for severity in SEVERITY_ORDER
        },
        "by_category": {
            category: sum(1 for item in values if item.get("score_category") == category)
            for category in sorted(set(item.get("score_category") for item in values if item.get("score_category")))
        },
    }


__all__ = [
    "CATEGORY_BY_PREFIX",
    "SEVERITY_ORDER",
    "validate_multidisciplinary_architecture",
    "summarize_multidisciplinary_issues",
]
