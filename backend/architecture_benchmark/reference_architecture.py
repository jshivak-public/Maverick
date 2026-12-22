"""Deterministic reference-output generator for the offline benchmark.

This is intentionally not presented as a substitute for live Terra output. It
creates reproducible model-like architecture payloads so canonical migration,
repair, validation, scoring, caching, and regression behavior can be measured
without spending API calls. The same manifest can be executed in live mode.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Mapping

from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
from architecture_test_fixtures.motifs import compile_archetype
from architecture_test_fixtures.mutations import compile_mutation


def _select_spec(case: Mapping[str, Any]):
    protocol = str(case.get("protocol") or "").lower()
    level = int(case.get("complexity_level") or 1)
    product = str(case.get("product") or "").lower()
    scored = []
    for spec in ARCHETYPE_SPECS:
        score = 0
        if spec.protocol and spec.protocol.lower() in protocol:
            score += 8
        if spec.protocol and protocol in spec.protocol.lower():
            score += 5
        if level == 5 and spec.domain == "power_energy":
            score += 6
        if level in {3, 7} and spec.domain == "robotics_actuation":
            score += 5
        if level == 6 and spec.domain in {"communications_instrumentation", "robotics_actuation"}:
            score += 4
        if any(word in product for word in spec.name.lower().split() if len(word) > 4):
            score += 2
        scored.append((score, spec.slug, spec))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return scored[0][2]


def _component_map(architecture: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item.get("id")): item for item in architecture.get("components", []) if isinstance(item, dict) and item.get("id")}


def _requires_redundancy(case: Mapping[str, Any]) -> bool:
    intent = " ".join(
        str(case.get(key) or "").lower()
        for key in ("compute_architecture", "runtime", "product", "context")
    )
    return case.get("redundancy") != "none" or bool(
        re.search(r"redundan|fault[_ -]?tolerant|triplex|dual[_ -]?channel|hot[_ -]?standby", intent)
    )


def _requires_safety(case: Mapping[str, Any]) -> bool:
    value = " ".join(
        str(case.get(key) or "").lower()
        for key in ("product", "context", "system_category", "power_source", "optimization")
    )
    return int(case.get("complexity_level") or 1) >= 5 or bool(re.search(
        r"safety|medical|aerospace|automotive|defense|rail|flight|life support|high[_ -]?voltage|grid|emergency|interlock",
        value,
    ))


def _requires_closed_loop(case: Mapping[str, Any]) -> bool:
    product = str(case.get("product") or "").lower()
    return case.get("control_mode") == "closed_loop" or bool(re.search(
        r"closed[- ]?loop|servo|autopilot|stabiliz|regulat(?:or|ion)|motion control|beamform|tracking",
        product,
    ))


def _component_text(component: Mapping[str, Any]) -> str:
    return " ".join(str(component.get(key) or "") for key in (
        "id", "label", "name", "type", "category", "role", "electrical_role", "capabilities"
    )).lower()


def _append_provisional_obligation(
    architecture: dict[str, Any],
    *,
    component_id: str,
    label: str,
    role: str,
    capability: str,
) -> None:
    if any(isinstance(item, Mapping) and item.get("id") == component_id for item in architecture.get("components", [])):
        return
    architecture.setdefault("components", []).append({
        "id": component_id,
        "part_id": f"part_{component_id}",
        "label": label,
        "name": label,
        "type": "Canonical selection obligation",
        "category": "Functional interface / selection obligation",
        "role": role,
        "electrical_role": role,
        "layer": "cross_domain",
        "optional": False,
        "required": True,
        "active": False,
        "passive": False,
        "live": False,
        "support_only": True,
        "tool_only": False,
        "mechanical_only": False,
        "self_powered": False,
        "capabilities": ["selection_obligation", capability],
        "interfaces": [],
        "typed_interfaces": [],
        "pins": [],
        "power_requirements": {
            "requires_positive_supply": False,
            "requires_return": False,
            "self_powered": False,
        },
        "verification_status": "requires_confirmation",
        "uncertainties": ["Exact technology, ratings, interfaces, placement, and evidence must be selected before release."],
        "constraints": [],
        "provenance": "benchmark_reference_obligation",
    })
    architecture.setdefault("materials", []).append({
        "id": f"part_{component_id}",
        "name": label,
        "category": "Selection obligation",
        "quantity": 1,
        "required": True,
        "selected_status": "provisional",
        "exact_part": None,
        "why": role,
        "notes": "This is an explicit unresolved architecture obligation, not a selected supplier part.",
        "verification_status": "requires_confirmation",
    })


def _add_missing_functional_obligations(architecture: dict[str, Any], case: Mapping[str, Any]) -> None:
    components = [item for item in architecture.get("components", []) if isinstance(item, Mapping)]
    if _requires_closed_loop(case):
        has_sensor = any(re.search(r"sensor|encoder|resolver|camera|lidar|radar|therm|current monitor|voltage monitor|feedback", _component_text(item)) for item in components)
        has_actuator = any(re.search(r"motor|actuator|servo|solenoid|valve|heater|pump|inverter|driver|load|power stage", _component_text(item)) for item in components)
        if not has_sensor:
            _append_provisional_obligation(
                architecture,
                component_id="feedback_sensor_obligation",
                label="Feedback sensing obligation",
                role="Select and integrate the feedback sensor required to close the requested control loop.",
                capability="feedback_sensor",
            )
        if not has_actuator:
            _append_provisional_obligation(
                architecture,
                component_id="actuator_obligation",
                label="Controlled output / actuator obligation",
                role="Select and integrate the actuator or controlled plant interface required by the requested closed-loop function.",
                capability="actuator",
            )
    if _requires_safety(case):
        components = [item for item in architecture.get("components", []) if isinstance(item, Mapping)]
        has_detection = any(re.search(r"sensor|monitor|watchdog|diagnostic|interlock|estop|e-stop|bumper", _component_text(item)) for item in components)
        has_actuation = any(re.search(r"contactor|relay|brake|shutdown|disconnect|driver|inverter|fuse|breaker", _component_text(item)) for item in components)
        if not has_detection:
            _append_provisional_obligation(
                architecture,
                component_id="safety_monitor_obligation",
                label="Safety fault-detection obligation",
                role="Define an independent or sufficiently diagnostic fault-detection path for the identified hazard.",
                capability="safety_detection",
            )
        if not has_actuation:
            _append_provisional_obligation(
                architecture,
                component_id="safety_shutdown_obligation",
                label="Safety shutdown / energy-isolation obligation",
                role="Select the hardware path that removes or limits hazardous energy and enforces the defined safe state.",
                capability="safety_actuation",
            )


def _rename_component_clone(component: Mapping[str, Any], *, source_id: str, target_id: str, label_suffix: str) -> dict[str, Any]:
    """Clone a component while preserving a valid, independently owned interface set."""
    clone = deepcopy(dict(component))
    clone["id"] = target_id
    clone["part_id"] = f"part_{target_id}"
    clone["label"] = f"{component.get('label') or component.get('name') or source_id} {label_suffix}".strip()
    clone["name"] = clone["label"]
    clone["role"] = "Independent standby/peer compute channel used only when the benchmark case requires redundancy."
    clone["exact_part"] = f"Provisional independent companion to {component.get('exact_part') or component.get('label') or source_id}"
    interface_id_map: dict[str, str] = {}
    typed_interfaces = []
    for interface in clone.get("typed_interfaces", []) or []:
        if not isinstance(interface, Mapping):
            continue
        item = deepcopy(dict(interface))
        old_id = str(item.get("id") or "")
        new_id = old_id.replace(source_id, target_id, 1) if old_id.startswith(source_id) else f"{target_id}_{old_id or len(typed_interfaces) + 1}"
        interface_id_map[old_id] = new_id
        item["id"] = new_id
        item["component_id"] = target_id
        typed_interfaces.append(item)
    clone["typed_interfaces"] = typed_interfaces
    clone["_benchmark_interface_id_map"] = interface_id_map
    return clone


def _add_redundant_compute_path(architecture: dict[str, Any], case: Mapping[str, Any]) -> None:
    """Create an actually distinct compute member for requested redundancy.

    A redundancy record that lists a sensor and one controller is not a redundant
    compute architecture. This compiler adds a powered companion controller and a
    bounded health/coordination link without pretending that shared outputs are
    already safely arbitrated.
    """
    if not _requires_redundancy(case):
        return
    components = architecture.setdefault("components", [])
    controller = next((item for item in components if isinstance(item, Mapping) and item.get("id") == "controller"), None)
    if not controller or any(isinstance(item, Mapping) and item.get("id") == "controller_backup" for item in components):
        return
    backup = _rename_component_clone(controller, source_id="controller", target_id="controller_backup", label_suffix="redundant channel")
    interface_map = dict(backup.pop("_benchmark_interface_id_map", {}))

    # Add an explicit health channel owned independently by each controller.
    primary_health = {
        "id": "controller_redundancy_health", "component_id": "controller", "name": "redundancy health/coordination",
        "kind": "communication", "protocol": "health_link", "direction": "bidirectional", "required": True,
        "signal_role": "redundancy_health", "multiplicity": "one", "required_companion_interfaces": [],
        "confidence": 0.72, "source_of_truth": "benchmark_reference", "verification_status": "requires_confirmation",
    }
    backup_health = deepcopy(primary_health)
    backup_health.update({"id": "controller_backup_redundancy_health", "component_id": "controller_backup"})
    controller.setdefault("typed_interfaces", []).append(primary_health)
    backup.setdefault("typed_interfaces", []).append(backup_health)
    controller.setdefault("interfaces", []).append("redundancy health/coordination")
    backup.setdefault("interfaces", []).append("redundancy health/coordination")
    components.append(backup)

    # Mirror only power/return connections. Shared output arbitration remains an
    # explicit verification obligation rather than an invented electrical edge.
    new_connections: list[dict[str, Any]] = []
    for connection in list(architecture.get("connections", []) or []):
        if not isinstance(connection, Mapping):
            continue
        target = str(connection.get("target_component_id") or connection.get("to") or "")
        classification = " ".join(str(connection.get(key) or "") for key in ("classification", "wire_class", "signal_role", "label")).lower()
        if target != "controller" or not any(token in classification for token in ("power", "positive", "return", "ground")):
            continue
        item = deepcopy(dict(connection))
        item["id"] = f"{connection.get('id')}_backup"
        for key in ("target_component_id", "to"):
            if key in item:
                item[key] = "controller_backup"
        for key in ("target_interface_id", "to_interface_id"):
            old_id = str(item.get(key) or "")
            if old_id:
                item[key] = interface_map.get(old_id, old_id.replace("controller", "controller_backup", 1))
        new_connections.append(item)
    new_connections.append({
        "id": "controller_redundancy_health_link", "from": "controller", "to": "controller_backup",
        "source_component_id": "controller", "target_component_id": "controller_backup",
        "source_interface_id": "controller_redundancy_health", "target_interface_id": "controller_backup_redundancy_health",
        "from_interface_id": "controller_redundancy_health", "to_interface_id": "controller_backup_redundancy_health",
        "net_id": "redundancy_health_link", "kind": "communication", "connection_kind": "communication",
        "protocol": "health_link", "direction": "bidirectional", "wire_class": "data", "wire_kind": "data",
        "classification": "redundancy_health", "signal_role": "redundancy_health", "label": "REDUNDANCY_HEALTH",
        "optional": False, "confidence": 0.72, "compatibility_status": "requires_confirmation",
        "assumptions": ["Exact physical link and independence must be selected from the target platform capabilities."],
        "repair_provenance": ["architecture_benchmark_reference"],
    })
    architecture.setdefault("connections", []).extend(new_connections)
    architecture.setdefault("materials", []).append({
        "id": "part_controller_backup", "name": backup["label"], "category": backup.get("category") or "Compute",
        "quantity": 1, "required": True, "selected_status": "provisional", "exact_part": backup.get("exact_part"),
        "why": "Provides the independent companion member required by the benchmark redundancy constraint.",
        "notes": "Power, clock, communication, software, and physical common-cause independence remain verification obligations.",
        "verification_status": "requires_confirmation",
    })


def _compute_identity(case: Mapping[str, Any]) -> tuple[str, str, list[str]]:
    compute = str(case.get("compute_architecture") or "mcu")
    if any(term in compute for term in ("fpga", "zynq", "rfsoc")):
        return "FPGA / Programmable Logic", compute.replace("_", " ").upper(), ["programmable_logic", "hardware_accelerator", "consumes_power"]
    if "plc" in compute:
        return "Programmable Logic Controller", compute.replace("_", " ").upper(), ["plc", "industrial_controller", "consumes_power"]
    if any(term in compute for term in ("linux", "mpu", "jetson", "gpu", "ros2")):
        return "Embedded Computer", compute.replace("_", " ").title(), ["application_processor", "linux_compute", "consumes_power"]
    return "Microcontroller", compute.replace("_", " ").upper(), ["microcontroller", "real_time_controller", "consumes_power"]


def _requirements(case: Mapping[str, Any]) -> list[dict[str, Any]]:
    level = int(case["complexity_level"])
    safety_needed = _requires_safety(case)
    requirements = [
        {
            "id": "req_primary_function",
            "title": f"Implement {case['product']}",
            "statement": f"The architecture shall implement the requested {case['product']} functional chain.",
            "subject": "functional_capability",
            "operator": "includes",
            "value": case["product"],
            "priority": "required",
            "source": "user",
            "verification_method": "inspection_and_functional_test",
            "acceptance_criteria": "All required input, processing, output, power, mechanical, and software paths are represented and testable.",
        },
        {
            "id": "req_mission_duration",
            "title": "Mission duration",
            "statement": "The system shall support the specified mission window.",
            "subject": "operating_time",
            "operator": ">=",
            "value": case["mission_duration_min"],
            "unit": "min",
            "priority": "required",
            "source": "user",
            "verification_method": "analysis_and_test",
            "acceptance_criteria": f"Operate for at least {case['mission_duration_min']} minutes at the defined duty cycle.",
        },
        {
            "id": "req_peak_load",
            "title": "Peak loading",
            "statement": "The selected architecture shall support the specified peak loading without violating component ratings.",
            "subject": "performance",
            "operator": ">=",
            "value": case["peak_load_percent"],
            "unit": "%",
            "priority": "required",
            "source": "user",
            "verification_method": "analysis_and_stress_test",
            "acceptance_criteria": "Peak electrical, compute, thermal, and mechanical budgets remain inside verified limits.",
        },
        {
            "id": "req_architecture_partition",
            "title": "Architecture partition",
            "statement": f"Use a {case['control_partition']} {case['compute_architecture']} partition with {case['runtime']} execution.",
            "subject": "architecture_constraint",
            "operator": "equals",
            "value": case["compute_architecture"],
            "priority": "required",
            "source": "user",
            "verification_method": "design_review",
            "acceptance_criteria": "Compute responsibilities, runtime ownership, interfaces, and failure containment are explicit.",
        },
        {
            "id": "req_manufacturing",
            "title": "Production scale",
            "statement": "The design shall be manufacturable and testable at the assumed production volume.",
            "subject": "manufacturability",
            "operator": "supports",
            "value": case["production_volume"],
            "unit": "units",
            "priority": "required" if case["maturity"] == "production_ready" else "desired",
            "source": "user",
            "verification_method": "manufacturing_review",
            "acceptance_criteria": "Assembly, programming, calibration, end-of-line test, service, and traceability steps are defined.",
        },
    ]
    if level >= 4:
        requirements.append({
            "id": "req_deterministic_timing", "title": "Deterministic timing", "statement": "Timing-critical paths shall have explicit clock, reset, latency, and verification constraints.",
            "subject": "latency", "operator": "<=", "value": max(1, 20 - level * 2), "unit": "ms", "priority": "required", "source": "user",
            "verification_method": "timing_analysis_and_test", "acceptance_criteria": "Worst-case timing is bounded and verified on the selected execution target.",
        })
    if safety_needed:
        requirements.append({
            "id": "req_safe_state", "title": "Safe state", "statement": "Detected hazardous faults shall transition the system to a defined safe state.",
            "subject": "safety", "operator": "requires", "value": "defined_safe_state", "priority": "required", "source": "user",
            "verification_method": "fault_injection_test", "acceptance_criteria": "Each critical fault is detected and the specified safe state is reached within the allocated fault-tolerant interval.",
        })
    if _requires_redundancy(case):
        redundancy_strategy = case.get("redundancy") if case.get("redundancy") != "none" else case.get("compute_architecture")
        requirements.append({
            "id": "req_redundancy", "title": "Redundancy", "statement": f"The architecture shall implement {redundancy_strategy} redundancy without hidden shared single points of failure.",
            "subject": "reliability", "operator": "requires", "value": redundancy_strategy, "priority": "required", "source": "user",
            "verification_method": "fault_tree_and_failover_test", "acceptance_criteria": "Independent paths, failure detection, switchover, and degraded operation are demonstrated.",
        })
    return requirements


def _software_elements(case: Mapping[str, Any], controller_id: str = "controller") -> list[dict[str, Any]]:
    runtime = str(case.get("runtime"))
    level = int(case.get("complexity_level") or 1)
    items = [
        {
            "id": "sw_boot_and_platform", "name": "Boot and platform layer", "responsibility": "Initialize clocks, power-state assumptions, peripherals, diagnostics, and recovery entry points.",
            "execution_target": controller_id, "hardware_dependency_ids": [controller_id], "requirement_ids": ["req_architecture_partition"],
            "verification_obligation_ids": ["verify_boot_recovery"], "status": "unverified", "provenance": "model_inferred",
        },
        {
            "id": "sw_application", "name": "Application and state management", "responsibility": "Own operating states, commands, data model, logging, diagnostics, and requirement-level behavior.",
            "execution_target": controller_id, "hardware_dependency_ids": [controller_id], "requirement_ids": ["req_primary_function", "req_mission_duration"],
            "verification_obligation_ids": ["verify_primary_function"], "status": "unverified", "provenance": "model_inferred",
        },
    ]
    if _requires_closed_loop(case):
        items.append({
            "id": "sw_control_loop", "name": "Real-time control loop", "responsibility": "Acquire feedback, compute the control law, command the actuator, detect faults, and enforce a safe state.",
            "execution_target": controller_id, "hardware_dependency_ids": [controller_id, "endpoint", "driver", "load"],
            "requirement_ids": ["req_primary_function", "req_peak_load"], "verification_obligation_ids": ["verify_control_timing"],
            "status": "unverified", "provenance": "model_inferred",
        })
    if level >= 3 or "linux" in runtime or "ros2" in runtime:
        items.append({
            "id": "sw_supervisory_services", "name": "Supervisory services", "responsibility": "Manage high-level planning, networking, storage, updates, observability, and IPC without owning hard real-time safety behavior.",
            "execution_target": controller_id, "hardware_dependency_ids": [controller_id], "requirement_ids": ["req_primary_function"],
            "verification_obligation_ids": ["verify_update_recovery"], "status": "unverified", "provenance": "model_inferred",
        })
    return items


def _extension_records(case: Mapping[str, Any], architecture: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    components = _component_map(architecture)
    component_ids = list(components)
    active_consumers = [cid for cid, item in components.items() if cid != "source" and item.get("active") is not False]
    compute = str(case.get("compute_architecture"))
    runtime = str(case.get("runtime"))
    level = int(case.get("complexity_level") or 1)
    protocol = str(case.get("protocol"))
    safety_needed = _requires_safety(case)
    output_id = "load" if "load" in components else "endpoint" if "endpoint" in components else next((cid for cid in component_ids if cid not in {"source", "fuse", "controller", "regulator"}), "controller")
    sensor_id = (
        "feedback_sensor_obligation" if "feedback_sensor_obligation" in components
        else "safety_monitor_obligation" if "safety_monitor_obligation" in components
        else "endpoint" if "endpoint" in components
        else "controller"
    )
    actuator_id = (
        "actuator_obligation" if "actuator_obligation" in components
        else "safety_shutdown_obligation" if "safety_shutdown_obligation" in components
        else "load" if "load" in components
        else "driver" if "driver" in components
        else output_id
    )
    controller_role = "programmable_logic" if any(term in compute for term in ("fpga", "zynq", "rfsoc")) else "plc" if "plc" in compute else "application_compute" if any(term in compute for term in ("mpu", "linux", "jetson", "gpu", "ros2")) else "real_time_control"
    compute_nodes = [{
        "id": "compute_primary", "component_id": "controller", "role": controller_role, "execution_model": runtime,
        "operating_system": "Linux" if "linux" in runtime or "ros2" in runtime else "IEC 61131-3 runtime" if "plc" in runtime else "RTOS" if "rtos" in runtime else "bare metal",
        "responsibilities": ["system coordination", "fault handling", "interface ownership"], "criticality": "safety_critical" if level >= 7 or case.get("optimization") == "safety" else "mission_critical" if level >= 5 else "noncritical",
        "software_deployment_ids": [] if controller_role == "programmable_logic" and runtime == "hdl_only" else ["deployment_primary"],
        "clock_domain_ids": ["clock_primary"] if controller_role == "programmable_logic" else [], "reset_domain_ids": ["reset_primary"] if controller_role == "programmable_logic" else [],
        "power_domain_ids": ["power_operating"], "requirement_ids": ["req_architecture_partition"], "status": "unverified", "provenance": "model_authored",
    }]
    if "controller_backup" in components:
        compute_nodes.append({
            "id": "compute_backup", "component_id": "controller_backup", "role": controller_role, "execution_model": runtime,
            "operating_system": compute_nodes[0]["operating_system"],
            "responsibilities": ["standby coordination", "health monitoring", "bounded failover"],
            "criticality": compute_nodes[0]["criticality"], "redundancy_group_id": "redundancy_primary",
            "software_deployment_ids": [] if controller_role == "programmable_logic" and runtime == "hdl_only" else ["deployment_backup"],
            "clock_domain_ids": ["clock_backup"] if controller_role == "programmable_logic" else [],
            "reset_domain_ids": ["reset_backup"] if controller_role == "programmable_logic" else [],
            "power_domain_ids": ["power_operating"], "requirement_ids": ["req_architecture_partition", "req_redundancy"],
            "status": "unverified", "provenance": "model_authored",
        })
    software_deployments = [] if controller_role == "programmable_logic" and runtime == "hdl_only" else [{
        "id": "deployment_primary", "target_component_id": "controller", "runtime": runtime, "operating_system": compute_nodes[0]["operating_system"],
        "software_element_ids": [item["id"] for item in architecture.get("software_elements", [])], "boot_sequence": ["power-on reset", "platform init", "self-test", "application start"],
        "task_or_process_ownership": ["drivers/HAL", "application state machine", "diagnostics", "communications"],
        "ipc": "message queues or typed services appropriate to runtime", "storage_strategy": "versioned configuration and bounded diagnostic log",
        "update_strategy": "signed image with rollback", "recovery_strategy": "known-good image and service mode", "security_boundary": "authenticated update and disabled production debug",
        "test_strategy": "unit, integration, hardware-in-loop, and recovery tests", "requirement_ids": ["req_primary_function", "req_architecture_partition"], "status": "unverified", "provenance": "model_authored",
    }]
    if "controller_backup" in components and software_deployments:
        software_deployments.append({
            **deepcopy(software_deployments[0]),
            "id": "deployment_backup",
            "target_component_id": "controller_backup",
            "software_element_ids": [],
            "task_or_process_ownership": ["health monitoring", "state synchronization", "failover readiness", "diagnostics"],
            "requirement_ids": ["req_architecture_partition", "req_redundancy"],
        })
    power_domains = [{
        "id": "power_operating", "name": case["power_source"].replace("_", " "), "source_component_ids": ["source"], "consumer_component_ids": active_consumers,
        "return_reference": "common_return", "positive_net_ids": ["source_raw_positive", "logic_positive"], "return_net_ids": ["common_return"],
        "protection_component_ids": ["fuse"] if "fuse" in components else [], "sequencing_order": 1, "requirement_ids": ["req_mission_duration", "req_peak_load"],
        "status": "unverified", "provenance": "model_authored",
    }]
    hazardous_power = level >= 5 or any(term in case["power_source"] for term in ("mains", "high_voltage", "three_phase", "vehicle_hv"))
    if hazardous_power:
        power_domains.insert(0, {
            "id": "power_hazardous", "name": f"{case['power_source'].replace('_', ' ')} upstream/hazardous domain",
            "source_component_ids": ["source"], "consumer_component_ids": [cid for cid in ["fuse", "regulator"] if cid in components],
            "return_reference": "hazardous_return", "positive_net_ids": ["source_raw_positive"], "return_net_ids": ["hazardous_return"],
            "protection_component_ids": ["fuse"] if "fuse" in components else [], "sequencing_order": 0,
            "requirement_ids": ["req_peak_load", "req_safe_state"] if level >= 5 else ["req_peak_load"],
            "status": "unverified", "provenance": "model_authored",
        })
    networks = [{
        "id": "network_primary", "protocol": protocol, "topology": "point_to_point" if len(component_ids) < 6 else "multi_drop",
        "participant_ids": [cid for cid in ["controller", "endpoint", "transceiver", "external_peer", "driver"] if cid in components],
        "physical_layer": protocol, "addressing": "explicit node/address allocation", "termination_biasing": "required where the selected physical layer needs it",
        "bandwidth_requirement": "derived from producer rates and payload sizes", "latency_requirement": "bounded by real-time constraints", "deterministic": level >= 4 or case.get("control_mode") == "closed_loop",
        "redundancy": case.get("redundancy"), "diagnostics": "link health, timeout, counters, and fault logging", "security": "authentication and least privilege for externally reachable interfaces",
        "requirement_ids": ["req_primary_function"], "status": "unverified", "provenance": "model_authored",
    }]
    mechanical_constraints = [{
        "id": "mechanical_integration", "component_ids": component_ids, "constraint_type": "packaging_and_service",
        "description": "Provide a primary structure/enclosure with verified mounting, connector access, cable routing, moving clearance, sensor field of view, antenna keep-out, environmental protection, and service access derived from the selected components.",
        "load_path": "functional loads and mass transfer through mounts into the primary structure", "access_requirements": ["connectors", "programming/debug", "fuses", "serviceable storage or battery"],
        "environmental_requirements": ["operating temperature", "shock/vibration", "ingress appropriate to context"], "manufacturing_requirements": ["assembly datums", "fastener strategy", "end-of-line access"],
        "requirement_ids": ["req_primary_function", "req_manufacturing"], "status": "unverified", "provenance": "model_authored",
    }]
    thermal_zones = [{
        "id": "thermal_primary", "component_ids": [cid for cid in component_ids if cid in {"controller", "driver", "regulator", "load", "source"}],
        "heat_source_ids": [cid for cid in component_ids if cid in {"controller", "driver", "regulator", "load"}], "cooling_method": "conduction to structure plus airflow when analysis requires it",
        "temperature_limits": "use selected-part datasheet limits", "monitoring_component_ids": [sensor_id] if sensor_id in components else [],
        "requirement_ids": ["req_peak_load"], "status": "unverified", "provenance": "model_authored",
    }]
    control_loops = []
    real_time_constraints = []
    if _requires_closed_loop(case) or level >= 5:
        control_loops.append({
            "id": "loop_primary", "name": "Primary closed-loop function", "sensor_ids": [sensor_id], "controller_ids": ["controller"], "actuator_ids": [actuator_id],
            "feedback_interface_ids": [], "command_interface_ids": [], "sample_rate_hz": 100 if level < 4 else 1000, "latency_budget_ms": max(1, 20 - level * 2),
            "stability_requirement": "stable across the declared operating envelope", "safe_state": "output disabled or controlled degraded state", "control_strategy": "bounded feedback controller",
            "requirement_ids": ["req_primary_function", "req_peak_load"], "status": "unverified", "provenance": "model_authored",
        })
        real_time_constraints.append({
            "id": "rt_primary", "owner_ids": ["controller", "loop_primary"], "deadline_ms": max(1, 20 - level * 2), "period_ms": max(1, 20 - level * 2),
            "jitter_ms": 0.2 if level >= 4 else 1.0, "priority": "high", "failure_response": "command safe state and log diagnostic",
            "verification_method": "worst-case timing analysis and hardware-in-loop measurement", "requirement_ids": ["req_deterministic_timing"] if level >= 4 else ["req_primary_function"],
            "status": "unverified", "provenance": "model_authored",
        })
    programmable_logic: list[dict[str, Any]] = []
    clock_domains: list[dict[str, Any]] = []
    reset_domains: list[dict[str, Any]] = []
    if controller_role == "programmable_logic":
        programmable_logic = [{
            "id": "pl_primary", "component_id": "controller", "implementation_language": "systemverilog",
            "logical_modules": [
                {"id": "pl_interface", "name": "Interface and framing"}, {"id": "pl_pipeline", "name": "Timing-critical processing pipeline"},
                {"id": "pl_dma", "name": "Memory/DMA bridge"}, {"id": "pl_control", "name": "Control and status registers"},
            ],
            "clock_domain_ids": ["clock_primary", "clock_io"], "reset_domain_ids": ["reset_primary", "reset_io"],
            "memory_interfaces": ["on-chip memory", "external memory when selected"], "processor_interfaces": ["AXI or equivalent control/data plane"],
            "timing_constraints": ["primary clock period", "I/O delays", "CDC exceptions only with justification"],
            "verification_artifacts": ["lint", "CDC analysis", "unit testbenches", "integration simulation", "synthesis", "static timing", "on-hardware test"],
            "configuration_method": "nonvolatile boot/configuration path with recovery", "requirement_ids": ["req_architecture_partition", "req_deterministic_timing"],
            "status": "unverified", "provenance": "model_authored",
        }]
        clock_domains = [
            {"id": "clock_primary", "owner_component_ids": ["controller"], "source_component_id": "controller", "frequency_hz": 100_000_000, "consumer_ids": ["pl_pipeline", "pl_control"], "crossing_policy": "synchronous within domain; explicit CDC at boundaries", "status": "unverified", "provenance": "model_authored"},
            {"id": "clock_io", "owner_component_ids": ["controller"], "source_component_id": "controller", "frequency_range_hz": [10_000_000, 250_000_000], "consumer_ids": ["pl_interface", "pl_dma"], "crossing_policy": "async FIFO or synchronized handshake", "status": "unverified", "provenance": "model_authored"},
        ]
        reset_domains = [
            {"id": "reset_primary", "owner_component_ids": ["controller"], "source_component_id": "controller", "assertion": "asynchronous on power fault", "deassertion": "synchronous after clock lock and power good", "synchronization": "per-clock reset synchronizer", "safe_state": "outputs disabled", "status": "unverified", "provenance": "model_authored"},
            {"id": "reset_io", "owner_component_ids": ["controller"], "source_component_id": "controller", "assertion": "on interface fault or global reset", "deassertion": "synchronous in I/O domain", "synchronization": "per-domain synchronizer", "safe_state": "interfaces idle", "status": "unverified", "provenance": "model_authored"},
        ]
        if "controller_backup" in components:
            programmable_logic.append({
                **deepcopy(programmable_logic[0]),
                "id": "pl_backup",
                "component_id": "controller_backup",
                "clock_domain_ids": ["clock_backup", "clock_backup_io"],
                "reset_domain_ids": ["reset_backup", "reset_backup_io"],
                "requirement_ids": ["req_architecture_partition", "req_deterministic_timing", "req_redundancy"],
                "configuration_method": "independent nonvolatile boot/configuration path with recovery and common-cause review",
            })
            clock_domains.extend([
                {"id": "clock_backup", "owner_component_ids": ["controller_backup"], "source_component_id": "controller_backup", "frequency_hz": 100_000_000, "consumer_ids": ["pl_pipeline", "pl_control"], "crossing_policy": "synchronous within domain; explicit CDC at boundaries", "status": "unverified", "provenance": "model_authored"},
                {"id": "clock_backup_io", "owner_component_ids": ["controller_backup"], "source_component_id": "controller_backup", "frequency_range_hz": [10_000_000, 250_000_000], "consumer_ids": ["pl_interface", "pl_dma"], "crossing_policy": "async FIFO or synchronized handshake", "status": "unverified", "provenance": "model_authored"},
            ])
            reset_domains.extend([
                {"id": "reset_backup", "owner_component_ids": ["controller_backup"], "source_component_id": "controller_backup", "assertion": "asynchronous on power fault", "deassertion": "synchronous after clock lock and power good", "synchronization": "per-clock reset synchronizer", "safe_state": "outputs disabled", "status": "unverified", "provenance": "model_authored"},
                {"id": "reset_backup_io", "owner_component_ids": ["controller_backup"], "source_component_id": "controller_backup", "assertion": "on interface fault or global reset", "deassertion": "synchronous in I/O domain", "synchronization": "per-domain synchronizer", "safe_state": "interfaces idle", "status": "unverified", "provenance": "model_authored"},
            ])
    isolation_boundaries = []
    if hazardous_power:
        isolation_boundaries = [{
            "id": "isolation_primary", "from_domain_id": "power_hazardous", "to_domain_id": "power_operating", "isolation_component_ids": [cid for cid in component_ids if "isolat" in str(components[cid]).lower()],
            "interface_ids": ["source_to_fuse"], "isolation_type": "galvanic", "rated_voltage_v": None, "creepage_mm": None, "clearance_mm": None,
            "protective_earth_required": "mains" in case["power_source"] or "three_phase" in case["power_source"],
            "unresolved_questions": ["Required working voltage, transient category, pollution degree, standards, creepage, clearance, and dielectric test"],
            "requirement_ids": ["req_safe_state"] if level >= 5 else [], "status": "unverified", "provenance": "model_authored",
        }]
    safety_functions = []
    if safety_needed:
        safety_functions = [{
            "id": "safety_primary", "name": "Primary hazard detection and safe-state function", "hazard": "uncontrolled energy, motion, thermal, electrical, or software output",
            "detection_component_ids": list(dict.fromkeys(["controller", sensor_id])), "logic_component_ids": ["controller"],
            "actuation_component_ids": list(dict.fromkeys(
                cid for cid in ["safety_shutdown_obligation", "fuse", "driver", actuator_id, output_id] if cid in components
            )),
            "safe_state": "remove or limit hazardous energy and preserve diagnostics", "fault_tolerant_time_interval_ms": 100,
            "independence": "safety path does not depend solely on non-safety supervisory software", "diagnostic_coverage": "to be quantified by hazard analysis",
            "requirement_ids": ["req_safe_state"], "status": "unverified", "provenance": "model_authored",
        }]
    redundancy_groups = []
    if _requires_redundancy(case):
        redundancy_strategy = case.get("redundancy") if case.get("redundancy") != "none" else case.get("compute_architecture")
        redundancy_groups = [{
            "id": "redundancy_primary", "member_ids": ["controller", "controller_backup"] if "controller_backup" in components else ["controller"],
            "strategy": redundancy_strategy, "voting": "compare and select/degrade as appropriate", "failover": "bounded transition to surviving or safe channel",
            "common_cause_controls": ["independent power/clock where required", "diverse diagnostics", "separate routing and fault containment"],
            "fault_detection": "reciprocal health monitoring, timeout, self-test, and disagreement detection",
            "degraded_mode": "maintain bounded functionality or transition to safe state", "requirement_ids": ["req_redundancy"], "status": "unverified", "provenance": "model_authored",
        }]
    data_flows = [{
        "id": "data_flow_primary", "source_ids": [sensor_id], "destination_ids": ["controller", output_id], "interface_ids": [],
        "data_type": "measurements, commands, status, and diagnostics", "rate_requirement": "derived from update rate and payload size", "latency_requirement_ms": max(1, 20 - level * 2),
        "storage_requirement": "bounded logging and configuration", "integrity_requirement": "sequence, timeout, range, and freshness checks",
        "security_requirement": "authenticate externally reachable command paths", "requirement_ids": ["req_primary_function"], "status": "unverified", "provenance": "model_authored",
    }]
    return {
        "compute_nodes": compute_nodes,
        "programmable_logic": programmable_logic,
        "clock_domains": clock_domains,
        "reset_domains": reset_domains,
        "power_domains": power_domains,
        "isolation_boundaries": isolation_boundaries,
        "control_loops": control_loops,
        "networks": networks,
        "mechanical_constraints": mechanical_constraints,
        "safety_functions": safety_functions,
        "redundancy_groups": redundancy_groups,
        "software_deployments": software_deployments,
        "real_time_constraints": real_time_constraints,
        "data_flows": data_flows,
        "thermal_zones": thermal_zones,
    }


def build_reference_architecture(case: Mapping[str, Any], *, include_extensions: bool, inject_fault: bool = False) -> dict[str, Any]:
    spec = _select_spec(case)
    if inject_fault:
        raw = deepcopy(compile_mutation(spec).architecture)
    else:
        raw = deepcopy(compile_archetype(spec))
    raw.update({
        "id": case["architecture_id"],
        "project_id": case["architecture_id"],
        "title": case["product"],
        "summary": f"Deterministic benchmark reference candidate for {case['product']} with {case['compute_architecture']} and {case['runtime']}.",
        "system_category": case["system_category"],
        "complexity_level": case["complexity_level"],
        "benchmark_case": dict(case),
        "prompt_fixture": case["prompt"],
        "planning_contract": {"contract_version": 2, "requirements": _requirements(case)},
    })
    _add_missing_functional_obligations(raw, case)
    _add_redundant_compute_path(raw, case)
    components = _component_map(raw)
    if "controller" in components:
        category, label, capabilities = _compute_identity(case)
        components["controller"]["category"] = category
        components["controller"]["type"] = category
        components["controller"]["label"] = label
        components["controller"]["name"] = label
        components["controller"]["role"] = f"Primary {case['compute_architecture']} target owning {case['runtime']} responsibilities."
        components["controller"]["capabilities"] = sorted(set(components["controller"].get("capabilities", [])) | set(capabilities))
    raw["software_elements"] = _software_elements(case)
    raw["validation_requirements"] = [
        "Verify every active component has power, return, control/data, and functional connectivity.",
        "Verify interfaces, buses, addresses, chip selects, connectors, cabling, and support circuitry.",
        "Verify mechanical placement, access, thermal path, moving clearance, field of view, and antenna keep-out.",
        "Verify boot, update, recovery, diagnostics, fault handling, and requirement traceability.",
    ]
    if case["specification_quality"] != "well_specified":
        raw.setdefault("assumptions", []).append(f"Benchmark request is {case['specification_quality']}; critical unknowns remain unverified and visible.")
    if include_extensions:
        raw.update(_extension_records(case, raw))
    else:
        for key in (
            "compute_nodes", "programmable_logic", "clock_domains", "reset_domains", "power_domains", "isolation_boundaries",
            "control_loops", "networks", "mechanical_constraints", "safety_functions", "redundancy_groups", "software_deployments",
            "real_time_constraints", "data_flows", "thermal_zones",
        ):
            raw.pop(key, None)
    return raw
