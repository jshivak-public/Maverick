"""Canonical multidisciplinary architecture extensions.

The legacy Maverick graph is intentionally permissive and electronics-first.
This module adds typed, backward-compatible records for system classes that
cannot be represented faithfully as a flat component/connection list:
compute partitioning, programmable logic, clock/reset/power domains,
real-time control, networks, isolation, mechanics, safety, redundancy,
software deployment, data flow, and thermal design.

The functions in this module never select a product-specific architecture.
They preserve explicit model-authored records and derive only obligations that
are justified by the existing graph, requirements, and interfaces. Derived
records are marked unverified and remain subject to the deterministic rules in
``architecture.multidisciplinary_rules``.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Iterable, Mapping

from ._utils import as_dict, as_list, clean_id, text, unique_strings

EXTENSION_SCHEMA_VERSION = 1
EXTENSION_COLLECTIONS = (
    "compute_nodes",
    "programmable_logic",
    "clock_domains",
    "reset_domains",
    "power_domains",
    "isolation_boundaries",
    "control_loops",
    "networks",
    "mechanical_constraints",
    "safety_functions",
    "redundancy_groups",
    "software_deployments",
    "real_time_constraints",
    "data_flows",
    "thermal_zones",
)


def _confidence(value: Any, default: float = 0.58) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def _record_text(item: Mapping[str, Any], *keys: str) -> str:
    return " ".join(text(item.get(key)).lower() for key in keys if item.get(key) not in (None, ""))


def _stable_record_id(prefix: str, *values: Any) -> str:
    return clean_id("_".join([prefix, *(text(value) for value in values if text(value))]), prefix)


def _normalize_common(item: Mapping[str, Any], index: int, prefix: str) -> dict[str, Any]:
    record = deepcopy(dict(item))
    record.update({
        "id": clean_id(record.get("id"), f"{prefix}_{index + 1}"),
        "requirement_ids": unique_strings(record.get("requirement_ids")),
        "verification_obligation_ids": unique_strings(
            record.get("verification_obligation_ids") or record.get("verification_ids")
        ),
        "status": clean_id(record.get("status") or record.get("verification_status"), "unverified"),
        "confidence": _confidence(record.get("confidence")),
        "provenance": clean_id(record.get("provenance") or record.get("source"), "model_inferred"),
        "source_artifact": clean_id(record.get("source_artifact"), "system_model"),
        "assumptions": [text(value) for value in as_list(record.get("assumptions")) if text(value)],
        "unresolved_questions": [
            text(value) for value in as_list(record.get("unresolved_questions")) if text(value)
        ],
    })
    return record


def normalize_compute_node(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "compute")
    record.update({
        "component_id": text(record.get("component_id") or record.get("target_component_id")),
        "role": clean_id(record.get("role") or record.get("compute_role"), "general_compute"),
        "execution_model": clean_id(record.get("execution_model") or record.get("runtime_model"), "unspecified"),
        "operating_system": text(record.get("operating_system") or record.get("os")),
        "responsibilities": unique_strings(record.get("responsibilities")),
        "criticality": clean_id(record.get("criticality") or record.get("safety_class"), "noncritical"),
        "redundancy_group_id": text(record.get("redundancy_group_id")),
        "software_deployment_ids": unique_strings(record.get("software_deployment_ids")),
        "clock_domain_ids": unique_strings(record.get("clock_domain_ids")),
        "reset_domain_ids": unique_strings(record.get("reset_domain_ids")),
        "power_domain_ids": unique_strings(record.get("power_domain_ids")),
    })
    return record


def normalize_programmable_logic(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "pl")
    record.update({
        "component_id": text(record.get("component_id")),
        "implementation_language": clean_id(record.get("implementation_language") or record.get("hdl"), "unspecified_hdl"),
        "logical_modules": [
            deepcopy(dict(value)) if isinstance(value, Mapping) else {"id": clean_id(value, "module"), "name": text(value)}
            for value in as_list(record.get("logical_modules") or record.get("modules"))
            if isinstance(value, Mapping) or text(value)
        ],
        "clock_domain_ids": unique_strings(record.get("clock_domain_ids")),
        "reset_domain_ids": unique_strings(record.get("reset_domain_ids")),
        "memory_interfaces": unique_strings(record.get("memory_interfaces")),
        "processor_interfaces": unique_strings(record.get("processor_interfaces")),
        "timing_constraints": [deepcopy(value) for value in as_list(record.get("timing_constraints"))],
        "verification_artifacts": unique_strings(record.get("verification_artifacts")),
        "configuration_method": text(record.get("configuration_method")),
    })
    return record


def normalize_clock_domain(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "clock")
    record.update({
        "owner_component_ids": unique_strings(record.get("owner_component_ids") or record.get("component_ids")),
        "source_component_id": text(record.get("source_component_id")),
        "frequency_hz": record.get("frequency_hz"),
        "frequency_range_hz": deepcopy(record.get("frequency_range_hz")),
        "consumer_ids": unique_strings(record.get("consumer_ids")),
        "crossing_policy": text(record.get("crossing_policy")),
        "jitter_constraint": deepcopy(record.get("jitter_constraint")),
        "phase_relationship": text(record.get("phase_relationship")),
    })
    return record


def normalize_reset_domain(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "reset")
    record.update({
        "owner_component_ids": unique_strings(record.get("owner_component_ids") or record.get("component_ids")),
        "source_component_id": text(record.get("source_component_id")),
        "assertion": text(record.get("assertion")),
        "deassertion": text(record.get("deassertion")),
        "synchronization": text(record.get("synchronization")),
        "sequence_after_power_domain_ids": unique_strings(record.get("sequence_after_power_domain_ids")),
        "safe_state": text(record.get("safe_state")),
    })
    return record


def normalize_power_domain(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "power_domain")
    record.update({
        "name": text(record.get("name") or record.get("label") or record.get("id")),
        "nominal_voltage_v": record.get("nominal_voltage_v"),
        "voltage_range_v": deepcopy(record.get("voltage_range_v")),
        "source_component_ids": unique_strings(record.get("source_component_ids")),
        "consumer_component_ids": unique_strings(record.get("consumer_component_ids")),
        "return_reference": text(record.get("return_reference") or record.get("return_net")),
        "positive_net_ids": unique_strings(record.get("positive_net_ids") or record.get("net_ids")),
        "return_net_ids": unique_strings(record.get("return_net_ids")),
        "sequencing_order": record.get("sequencing_order"),
        "enable_dependency_ids": unique_strings(record.get("enable_dependency_ids")),
        "isolation_boundary_ids": unique_strings(record.get("isolation_boundary_ids")),
        "continuous_current_a": record.get("continuous_current_a"),
        "peak_current_a": record.get("peak_current_a"),
        "protection_component_ids": unique_strings(record.get("protection_component_ids")),
    })
    return record


def normalize_isolation_boundary(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "isolation")
    record.update({
        "from_domain_id": text(record.get("from_domain_id")),
        "to_domain_id": text(record.get("to_domain_id")),
        "isolation_component_ids": unique_strings(record.get("isolation_component_ids")),
        "interface_ids": unique_strings(record.get("interface_ids")),
        "isolation_type": clean_id(record.get("isolation_type"), "unspecified"),
        "rated_voltage_v": record.get("rated_voltage_v"),
        "creepage_mm": record.get("creepage_mm"),
        "clearance_mm": record.get("clearance_mm"),
        "protective_earth_required": bool(record.get("protective_earth_required")),
    })
    return record


def normalize_control_loop(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "loop")
    record.update({
        "name": text(record.get("name") or record.get("label") or record.get("id")),
        "sensor_ids": unique_strings(record.get("sensor_ids") or record.get("monitoring_component_ids")),
        "controller_ids": unique_strings(record.get("controller_ids")),
        "actuator_ids": unique_strings(record.get("actuator_ids")),
        "setpoint_source_ids": unique_strings(record.get("setpoint_source_ids")),
        "feedback_interface_ids": unique_strings(record.get("feedback_interface_ids")),
        "command_interface_ids": unique_strings(record.get("command_interface_ids")),
        "sample_rate_hz": record.get("sample_rate_hz"),
        "latency_budget_ms": record.get("latency_budget_ms") if record.get("latency_budget_ms") is not None else record.get("latency_requirement_ms"),
        "stability_requirement": text(record.get("stability_requirement")),
        "safe_state": text(record.get("safe_state")),
        "control_strategy": text(record.get("control_strategy")),
    })
    return record


def normalize_network(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "network")
    record.update({
        "protocol": text(record.get("protocol")),
        "node_ids": unique_strings(record.get("node_ids") or record.get("participant_ids") or record.get("component_ids")),
        "interface_ids": unique_strings(record.get("interface_ids")),
        "topology": clean_id(record.get("topology"), "unspecified"),
        "determinism": clean_id(record.get("determinism") or ("deterministic" if record.get("deterministic") else ""), "best_effort"),
        "redundancy": text(record.get("redundancy")),
        "data_rate_bps": record.get("data_rate_bps"),
        "cycle_time_ms": record.get("cycle_time_ms"),
        "termination": text(record.get("termination") or record.get("termination_biasing")),
        "addressing": text(record.get("addressing")),
        "security_boundary": text(record.get("security_boundary") or record.get("security")),
    })
    return record


def normalize_mechanical_constraint(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "mechanical_constraint")
    record.update({
        "component_ids": unique_strings(record.get("component_ids")),
        "kind": clean_id(record.get("kind") or record.get("constraint_type"), "integration"),
        "description": text(record.get("description") or record.get("constraint")),
        "value": record.get("value"),
        "unit": text(record.get("unit")),
        "environment": text(record.get("environment")),
        "verification_method": text(record.get("verification_method")),
        "manufacturing_process": text(record.get("manufacturing_process") or "; ".join(unique_strings(record.get("manufacturing_requirements")))),
        "service_access": text(record.get("service_access") or "; ".join(unique_strings(record.get("access_requirements")))),
    })
    return record


def normalize_safety_function(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "safety")
    record.update({
        "name": text(record.get("name") or record.get("label") or record.get("id")),
        "hazard": text(record.get("hazard")),
        "detection_component_ids": unique_strings(record.get("detection_component_ids")),
        "logic_component_ids": unique_strings(record.get("logic_component_ids") or record.get("controller_component_ids")),
        "actuation_component_ids": unique_strings(record.get("actuation_component_ids") or record.get("mitigation_component_ids")),
        "interface_ids": unique_strings(record.get("interface_ids")),
        "safe_state": text(record.get("safe_state")),
        "response_time_ms": record.get("response_time_ms"),
        "independence": text(record.get("independence")),
        "diagnostic_coverage": text(record.get("diagnostic_coverage")),
        "safety_integrity_target": text(record.get("safety_integrity_target")),
        "reset_policy": text(record.get("reset_policy")),
    })
    return record


def normalize_redundancy_group(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "redundancy")
    record.update({
        "member_ids": unique_strings(record.get("member_ids")),
        "mode": clean_id(record.get("mode") or record.get("architecture"), "unspecified"),
        "voting": text(record.get("voting")),
        "failover": text(record.get("failover")),
        "common_cause_mitigation": text(record.get("common_cause_mitigation") or "; ".join(unique_strings(record.get("common_cause_controls")))),
        "fault_detection": text(record.get("fault_detection")),
        "degraded_mode": text(record.get("degraded_mode")),
    })
    return record


def normalize_software_deployment(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "deployment")
    record.update({
        "target_component_id": text(record.get("target_component_id") or record.get("execution_target")),
        "runtime": text(record.get("runtime")),
        "operating_system": text(record.get("operating_system") or record.get("os")),
        "software_element_ids": unique_strings(record.get("software_element_ids") or record.get("module_ids")),
        "processes": unique_strings(record.get("processes")),
        "tasks": unique_strings(record.get("tasks")),
        "interrupt_owners": unique_strings(record.get("interrupt_owners")),
        "dma_owners": unique_strings(record.get("dma_owners")),
        "update_strategy": text(record.get("update_strategy")),
        "recovery_strategy": text(record.get("recovery_strategy")),
        "security_boundary": text(record.get("security_boundary") or record.get("security")),
        "storage_ids": unique_strings(record.get("storage_ids")),
    })
    return record


def normalize_real_time_constraint(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "rt")
    record.update({
        "owner_ids": unique_strings(record.get("owner_ids")),
        "deadline_ms": record.get("deadline_ms"),
        "period_ms": record.get("period_ms"),
        "jitter_ms": record.get("jitter_ms"),
        "latency_ms": record.get("latency_ms"),
        "criticality": clean_id(record.get("criticality"), "normal"),
        "miss_consequence": text(record.get("miss_consequence")),
        "scheduling_policy": text(record.get("scheduling_policy")),
    })
    return record


def normalize_data_flow(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "flow")
    record.update({
        "source_ids": unique_strings(record.get("source_ids")),
        "sink_ids": unique_strings(record.get("sink_ids") or record.get("destination_ids")),
        "interface_ids": unique_strings(record.get("interface_ids") or record.get("path_ids")),
        "data_type": text(record.get("data_type")),
        "bandwidth_bps": record.get("bandwidth_bps"),
        "latency_budget_ms": record.get("latency_budget_ms") if record.get("latency_budget_ms") is not None else record.get("latency_requirement_ms"),
        "storage_component_ids": unique_strings(record.get("storage_component_ids")),
        "retention": text(record.get("retention")),
        "security_classification": text(record.get("security_classification")),
    })
    return record


def normalize_thermal_zone(item: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    record = _normalize_common(item, index, "thermal")
    record.update({
        "component_ids": unique_strings(record.get("component_ids")),
        "estimated_dissipation_w": record.get("estimated_dissipation_w"),
        "maximum_temperature_c": record.get("maximum_temperature_c"),
        "cooling_strategy": text(record.get("cooling_strategy") or record.get("cooling_method")),
        "airflow_requirement": text(record.get("airflow_requirement")),
        "thermal_interface": text(record.get("thermal_interface")),
        "sensor_ids": unique_strings(record.get("sensor_ids") or record.get("monitoring_component_ids")),
    })
    return record


NORMALIZERS = {
    "compute_nodes": normalize_compute_node,
    "programmable_logic": normalize_programmable_logic,
    "clock_domains": normalize_clock_domain,
    "reset_domains": normalize_reset_domain,
    "power_domains": normalize_power_domain,
    "isolation_boundaries": normalize_isolation_boundary,
    "control_loops": normalize_control_loop,
    "networks": normalize_network,
    "mechanical_constraints": normalize_mechanical_constraint,
    "safety_functions": normalize_safety_function,
    "redundancy_groups": normalize_redundancy_group,
    "software_deployments": normalize_software_deployment,
    "real_time_constraints": normalize_real_time_constraint,
    "data_flows": normalize_data_flow,
    "thermal_zones": normalize_thermal_zone,
}


def normalize_extension_collection(name: str, values: Iterable[Any]) -> list[dict[str, Any]]:
    normalizer = NORMALIZERS[name]
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for value in as_list(values):
        if not isinstance(value, Mapping):
            continue
        record = normalizer(value, len(output))
        if not record.get("id") or record["id"] in seen:
            continue
        seen.add(record["id"])
        output.append(record)
    return output


def _component_index(components: list[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {text(item.get("id")): item for item in components if text(item.get("id"))}


def _component_matches(component: Mapping[str, Any], pattern: str) -> bool:
    return bool(re.search(pattern, _record_text(
        component, "id", "label", "name", "kind", "type", "category", "role", "exact_part", "layer"
    ), re.I))


def _component_ids(components: list[Mapping[str, Any]], pattern: str) -> list[str]:
    return unique_strings(item.get("id") for item in components if _component_matches(item, pattern))


def _architecture_text(architecture: Mapping[str, Any], requirements: list[Mapping[str, Any]]) -> str:
    values = [
        text(architecture.get("title")),
        text(architecture.get("summary")),
        " ".join(text(value) for value in as_list(architecture.get("assumptions"))),
        " ".join(text(value) for value in as_list(architecture.get("safety_notes"))),
    ]
    for requirement in requirements:
        values.append(_record_text(requirement, "title", "statement", "description", "subject", "value", "unit"))
    for component in as_list(architecture.get("components")):
        if isinstance(component, Mapping):
            values.append(_record_text(component, "id", "label", "type", "role", "exact_part", "interfaces", "pins"))
    return " ".join(values).lower()


def _infer_compute_role(component: Mapping[str, Any]) -> tuple[str, str, str]:
    value = _record_text(component, "label", "kind", "type", "role", "exact_part")
    if re.search(r"\b(?:safety plc|safety controller|lockstep|asil|sil)\b", value):
        return "safety_controller", "real_time", ""
    if re.search(r"\b(?:plc|programmable logic controller)\b", value):
        return "plc", "scan_cycle", "PLC runtime"
    if re.search(r"\b(?:fpga|zynq|cyclone|artix|kintex|virtex|lattice|versal)\b", value):
        return "programmable_logic", "hardware_concurrent", ""
    if re.search(r"\b(?:gpu|cuda|tensor|npu|accelerator)\b", value):
        return "accelerator", "parallel_compute", ""
    if re.search(r"\b(?:jetson|raspberry pi|beaglebone|linux|application processor|mpu|cortex-a)\b", value):
        return "application_processor", "processes", "Linux"
    if re.search(r"\b(?:microcontroller|\bmcu\b|stm32|esp32|rp2040|avr|pic|arduino|cortex-m)\b", value):
        runtime = "rtos" if re.search(r"\b(?:rtos|freertos|zephyr)\b", value) else "bare_metal_or_rtos"
        return "real_time_controller", runtime, ""
    if re.search(r"\b(?:processor|computer|controller|soc)\b", value):
        return "general_compute", "unspecified", ""
    return "", "", ""


def _derive_compute_nodes(components: list[Mapping[str, Any]], software_elements: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for component in components:
        role, execution_model, os_name = _infer_compute_role(component)
        if not role:
            continue
        component_id = text(component.get("id"))
        responsibilities = unique_strings(
            element.get("responsibility")
            for element in software_elements
            if text(element.get("execution_target")) == component_id
        )
        output.append(normalize_compute_node({
            "id": f"compute_{component_id}",
            "component_id": component_id,
            "role": role,
            "execution_model": execution_model,
            "operating_system": os_name,
            "responsibilities": responsibilities,
            "criticality": "safety_related" if role == "safety_controller" else "noncritical",
            "status": "unverified",
            "confidence": 0.72,
            "provenance": "derived_deterministically",
        }, len(output)))
    return output


def _derive_programmable_logic(compute_nodes: list[Mapping[str, Any]], components: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_id = _component_index(components)
    output: list[dict[str, Any]] = []
    for node in compute_nodes:
        component_id = text(node.get("component_id"))
        component = by_id.get(component_id, {})
        if clean_id(node.get("role"), "") != "programmable_logic" and not _component_matches(component, r"\bfpga\b|\bzynq\b|\bversal\b"):
            continue
        output.append(normalize_programmable_logic({
            "id": f"pl_{component_id}",
            "component_id": component_id,
            "implementation_language": "hdl_unspecified",
            "logical_modules": [],
            "clock_domain_ids": [f"clock_{component_id}_primary"],
            "reset_domain_ids": [f"reset_{component_id}_primary"],
            "timing_constraints": [],
            "verification_artifacts": [],
            "configuration_method": "unresolved",
            "status": "unverified",
            "confidence": 0.55,
            "provenance": "derived_deterministically",
            "unresolved_questions": [
                "Define HDL modules, clock/reset domains, timing constraints, configuration memory, and verification artifacts."
            ],
        }, len(output)))
    return output


def _derive_clock_reset_domains(programmable_logic: list[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    clocks: list[dict[str, Any]] = []
    resets: list[dict[str, Any]] = []
    for logic in programmable_logic:
        component_id = text(logic.get("component_id"))
        clock_ids = unique_strings(logic.get("clock_domain_ids")) or [f"clock_{component_id}_primary"]
        reset_ids = unique_strings(logic.get("reset_domain_ids")) or [f"reset_{component_id}_primary"]
        for clock_id in clock_ids:
            clocks.append(normalize_clock_domain({
                "id": clock_id,
                "owner_component_ids": [component_id],
                "consumer_ids": [component_id],
                "crossing_policy": "define CDC policy for every crossing",
                "status": "unverified",
                "confidence": 0.52,
                "provenance": "derived_deterministically",
                "unresolved_questions": ["Confirm source, frequency, jitter, phase relationships, and timing constraints."],
            }, len(clocks)))
        for reset_id in reset_ids:
            resets.append(normalize_reset_domain({
                "id": reset_id,
                "owner_component_ids": [component_id],
                "synchronization": "asynchronous assertion with synchronized deassertion unless architecture specifies otherwise",
                "safe_state": "hold outputs inactive until clocks and power domains are valid",
                "status": "unverified",
                "confidence": 0.52,
                "provenance": "derived_deterministically",
                "unresolved_questions": ["Confirm reset source, polarity, sequencing, and deassertion synchronization."],
            }, len(resets)))
    return clocks, resets


def _float_from_values(*values: Any) -> float | None:
    for value in values:
        if isinstance(value, (int, float)):
            return float(value)
        match = re.search(r"(?<![a-z0-9])([0-9]+(?:\.[0-9]+)?)\s*v\b", text(value), re.I)
        if match:
            return float(match.group(1))
    return None


def _derive_power_domains(components: list[Mapping[str, Any]], interfaces: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    component_by_id = _component_index(components)
    domains: dict[str, dict[str, Any]] = {}
    for interface in interfaces:
        kind_text = _record_text(interface, "kind", "type", "wire_kind", "classification", "label", "net_name", "wire_label")
        if not re.search(r"power|positive|supply|vcc|vdd|vbat|rail|ground|return|gnd|0v", kind_text, re.I):
            continue
        voltage = _float_from_values(interface.get("nominal_voltage"), interface.get("voltage"), interface.get("rail_name"), interface.get("net_name"), interface.get("label"))
        rail_name = text(interface.get("rail_name") or interface.get("net_name") or interface.get("wire_label"))
        if voltage is not None:
            domain_id = f"power_{str(voltage).replace('.', '_')}v"
        else:
            domain_id = clean_id(f"power_{rail_name}", "power_unresolved")
        record = domains.setdefault(domain_id, {
            "id": domain_id,
            "name": rail_name or (f"{voltage:g} V domain" if voltage is not None else "Unresolved power domain"),
            "nominal_voltage_v": voltage,
            "source_component_ids": [],
            "consumer_component_ids": [],
            "positive_net_ids": [],
            "return_net_ids": [],
            "return_reference": "",
            "protection_component_ids": [],
            "status": "unverified",
            "confidence": 0.62,
            "provenance": "derived_deterministically",
        })
        source_id = text(interface.get("from_component_id") or interface.get("from") or interface.get("source"))
        target_id = text(interface.get("to_component_id") or interface.get("to") or interface.get("target"))
        classification = kind_text.lower()
        net_id = text(interface.get("net_id") or interface.get("net_name") or interface.get("wire_label"))
        if re.search(r"ground|return|gnd|0v", classification):
            record["return_net_ids"] = unique_strings([*record["return_net_ids"], net_id])
            record["return_reference"] = record["return_reference"] or net_id or "common_return"
        else:
            record["positive_net_ids"] = unique_strings([*record["positive_net_ids"], net_id])
        source_component = component_by_id.get(source_id, {})
        source_text = _record_text(source_component, "kind", "type", "label", "role", "capabilities")
        if source_id and re.search(r"power|positive|supply|vbus|ground|return|gnd|0v", classification, re.I):
            # A power domain's source is the upstream endpoint of that local
            # rail segment. This is intentionally broader than classification
            # of the architecture's *operating energy source*: a USB host,
            # protected distribution node, bridge, or converter output can
            # legitimately source a downstream VBUS/return domain.
            record["source_component_ids"] = unique_strings([*record["source_component_ids"], source_id])
        elif re.search(r"battery|source|supply|converter|regulator|generator|inverter|charger|distribution", source_text, re.I):
            record["source_component_ids"] = unique_strings([*record["source_component_ids"], source_id])
        elif re.search(r"load[_ -]?output|controlled[_ -]?output|motor[_ -]?output|actuator[_ -]?output", classification, re.I) and re.search(
            r"driver|bridge|power stage|switch|contactor|relay|inverter|amplifier", source_text, re.I
        ):
            # A switched/controlled output rail is sourced by the selected power
            # stage even though that stage is not the system's primary energy
            # source. Treating the load as an orphan domain creates false
            # POWER.DOMAIN_SOURCE_MISSING blockers.
            record["source_component_ids"] = unique_strings([*record["source_component_ids"], source_id])
        if target_id:
            record["consumer_component_ids"] = unique_strings([*record["consumer_component_ids"], target_id])
        target_component = component_by_id.get(target_id, {})
        target_text = _record_text(target_component, "kind", "type", "label", "role", "capabilities")
        if (
            source_id
            and target_id
            and re.search(r"driver|bridge|power stage|esc|inverter|amplifier", source_text, re.I)
            and re.search(r"motor|actuator|speaker|solenoid|coil|load", target_text, re.I)
            and re.search(r"motor|phase|load|output|drive", classification, re.I)
            and not record.get("return_net_ids")
            and not record.get("return_reference")
        ):
            # Bridge/ESC/amplifier outputs close their load current through the
            # same power stage. They are not referenced to the system ground
            # conductor and must not be rejected merely because no direct load
            # return edge exists. The exact phase/bridge topology remains an
            # explicit verification obligation.
            record["return_reference"] = "controlled_load_return"
            record.setdefault("assumptions", []).append(
                "Controlled load current returns through the selected driver/power stage; verify bridge/phase topology and current rating."
            )
        for candidate_id in (source_id, target_id):
            candidate = component_by_id.get(candidate_id, {})
            if _component_matches(candidate, r"fuse|breaker|protection|contactor|disconnect|tvs"):
                record["protection_component_ids"] = unique_strings([*record["protection_component_ids"], candidate_id])
    # Fall back to explicit component voltage evidence only for components not
    # already represented by a connection-derived domain. A string such as
    # ``13.2-16.8 V input`` describes an admissible range, not a second 16.8 V
    # rail. Creating an exact consumer domain from that endpoint causes false
    # source-missing blockers even when the real VBAT path is present.
    represented_component_ids = {
        component_id
        for record in domains.values()
        for component_id in [*(record.get("source_component_ids") or []), *(record.get("consumer_component_ids") or [])]
        if component_id
    }
    for component in components:
        component_id = text(component.get("id"))
        if component_id in represented_component_ids:
            continue
        voltage = _float_from_values(component.get("nominal_voltage_v"), component.get("voltage"), component.get("input_voltage"))
        if voltage is None:
            continue
        domain_id = f"power_{str(voltage).replace('.', '_')}v"
        record = domains.setdefault(domain_id, {
            "id": domain_id,
            "name": f"{voltage:g} V domain",
            "nominal_voltage_v": voltage,
            "source_component_ids": [],
            "consumer_component_ids": [],
            "positive_net_ids": [],
            "return_net_ids": [],
            "return_reference": "",
            "protection_component_ids": [],
            "status": "unverified",
            "confidence": 0.45,
            "provenance": "derived_deterministically",
        })
        if _component_matches(component, r"battery|power source|external supply|generator|alternator|fuel cell|solar|converter|regulator|inverter|power distribution"):
            record["source_component_ids"] = unique_strings([*record["source_component_ids"], component_id])
        else:
            record["consumer_component_ids"] = unique_strings([*record["consumer_component_ids"], component_id])
    # Pair positive/output domain fragments with their explicit return-domain
    # counterparts before falling back to a global reference. This preserves
    # separated bridge/load returns while avoiding false missing-return blockers.
    pairs = (("power_positive_supply", "power_return"), ("power_load_output", "power_load_return"))
    for positive_id, return_id in pairs:
        positive = domains.get(positive_id)
        return_domain = domains.get(return_id)
        if positive and return_domain and return_domain.get("return_net_ids"):
            positive["return_net_ids"] = unique_strings([*positive.get("return_net_ids", []), *return_domain.get("return_net_ids", [])])
            positive["return_reference"] = positive.get("return_reference") or return_domain.get("return_reference")
            # A paired return is part of the same switched/conversion stage, not
            # a separate source-less consumer domain. Preserve the power-stage
            # source on both halves so validation reasons over the closed loop.
            if positive.get("source_component_ids") and not return_domain.get("source_component_ids"):
                return_domain["source_component_ids"] = unique_strings(positive.get("source_component_ids"))
    # Generic pairing for named rails such as VBAT/GND, 5V/GND, and
    # MONITOR_VBAT/MONITOR_GND. Model output rarely uses the exact canonical
    # IDs above, so pair a positive domain with a return domain when they share
    # an upstream source and at least one downstream consumer. This is a local
    # connectivity inference, not an assertion that all grounds are globally
    # common.
    return_candidates = [
        candidate for candidate in domains.values()
        if candidate.get("return_reference") or candidate.get("return_net_ids")
    ]
    for record in domains.values():
        if record.get("return_reference") or record.get("return_net_ids"):
            continue
        record_sources = set(record.get("source_component_ids") or [])
        record_consumers = set(record.get("consumer_component_ids") or [])
        if not record_sources or not record_consumers:
            continue
        matches = [
            candidate for candidate in return_candidates
            if candidate is not record
            and record_sources.intersection(candidate.get("source_component_ids") or [])
            and record_consumers.intersection(candidate.get("consumer_component_ids") or [])
        ]
        if len(matches) == 1:
            candidate = matches[0]
            record["return_net_ids"] = unique_strings(candidate.get("return_net_ids"))
            record["return_reference"] = candidate.get("return_reference") or (record["return_net_ids"][0] if record["return_net_ids"] else "")
            record.setdefault("assumptions", []).append(
                "Paired this positive rail with the uniquely matching local return domain by shared source and consumer; verify intentional isolation boundaries."
            )

    global_return_nets = unique_strings(
        net_id
        for record in domains.values()
        for net_id in record.get("return_net_ids", [])
        if net_id
    )
    preferred_return = "common_return" if "common_return" in global_return_nets else (global_return_nets[0] if len(global_return_nets) == 1 else "")
    if preferred_return:
        for record in domains.values():
            if record.get("consumer_component_ids") and not record.get("return_net_ids") and not record.get("return_reference"):
                record["return_net_ids"] = [preferred_return]
                record["return_reference"] = preferred_return
                record.setdefault("assumptions", []).append("Assigned the canonical operating return; verify any intentional isolation or bridge-specific return.")
    normalized_domains = []
    for record in domains.values():
        domain_id_token = clean_id(record.get("id"), "")
        domain_name_token = clean_id(record.get("name"), "")
        generic_return_domain = (
            domain_id_token in {"power_gnd", "power_ground", "power_return", "power_common_return"}
            or domain_name_token in {"gnd", "ground", "return", "common_return", "0v"}
        )
        return_only = bool(
            not record.get("positive_net_ids")
            and record.get("return_net_ids")
            and generic_return_domain
        )
        # A return net is part of its positive operating domain, not an
        # independently sourced load domain. Keeping it as a standalone domain
        # reverses source/consumer semantics and creates false missing-component
        # blockers in otherwise closed power trees.
        if return_only:
            continue
        normalized_domains.append(normalize_power_domain(record, len(normalized_domains)))
    return normalized_domains


def _derive_networks(components: list[Mapping[str, Any]], interfaces: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_protocol: dict[str, dict[str, Any]] = {}
    for interface in interfaces:
        protocol = text(interface.get("protocol") or interface.get("bus") or interface.get("interface"))
        if not protocol:
            label = _record_text(interface, "label", "wire_label", "net_name", "from_pin", "to_pin")
            match = re.search(r"\b(i2c|spi|uart|can|canopen|rs-?485|modbus|ethercat|profinet|ethernet|usb|pcie|lvds|serdes|opc ua|wifi|bluetooth|lora|cellular|gnss)\b", label, re.I)
            protocol = match.group(1) if match else ""
        if not protocol:
            continue
        key = clean_id(protocol, "network")
        network_protocols = {
            "i2c", "spi", "uart", "can", "canopen", "rs_485", "modbus",
            "modbus_rtu", "ethercat", "profinet", "ethernet", "opc_ua",
            "usb", "pcie", "lvds", "serdes", "wifi", "bluetooth", "ble",
            "lora", "cellular", "gnss", "swd", "jtag", "mipi", "mipi_csi",
        }
        if _network_protocol_family(key) not in network_protocols:
            continue
        record = by_protocol.setdefault(key, {
            "id": f"network_{key}",
            "protocol": protocol,
            "node_ids": [],
            "interface_ids": [],
            "topology": "unspecified",
            "determinism": "deterministic" if key in {"ethercat", "canopen", "profinet", "tsn"} else "best_effort",
            "termination": "",
            "status": "unverified",
            "confidence": 0.66,
            "provenance": "derived_deterministically",
        })
        record["node_ids"] = unique_strings([
            *record["node_ids"],
            interface.get("from_component_id") or interface.get("from") or interface.get("source"),
            interface.get("to_component_id") or interface.get("to") or interface.get("target"),
        ])
        record["interface_ids"] = unique_strings([*record["interface_ids"], interface.get("id")])
        if key in {"can", "canopen", "rs_485", "modbus", "ethercat"}:
            record["topology"] = "bus_or_daisy_chain"
        elif key in {"ethernet", "profinet", "opc_ua", "pcie", "usb"}:
            record["topology"] = "point_to_point_or_switched"
    return [normalize_network(record, index) for index, record in enumerate(by_protocol.values())]


def _network_protocol_family(value: Any) -> str:
    protocol = clean_id(value, "")
    if protocol.startswith("can"):
        return "can"
    if protocol in {"rs485", "rs_485", "modbus", "modbus_rtu"}:
        return "rs_485"
    if protocol.startswith("ethernet") or protocol in {"profinet", "opc_ua", "tsn"}:
        return "ethernet"
    if protocol.startswith("usb"):
        return "usb"
    if protocol.startswith("pcie"):
        return "pcie"
    return protocol


def _derive_control_loops(architecture_text: str, components: list[Mapping[str, Any]], interfaces: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    sensor_ids = _component_ids(components, r"sensor|encoder|imu|camera|lidar|radar|therm|current monitor|voltage monitor|resolver")
    controller_ids = _component_ids(components, r"controller|microcontroller|mcu|processor|plc|fpga|computer")
    actuator_ids = _component_ids(components, r"motor|actuator|servo|solenoid|valve|heater|pump|inverter|converter|driver")
    requested = bool(re.search(r"closed[ -]?loop|feedback|pid|servo control|regulation|stabilization|motion control|temperature control|current control|voltage control", architecture_text, re.I))
    if not requested and not (sensor_ids and controller_ids and actuator_ids):
        return []
    return [normalize_control_loop({
        "id": "loop_primary_control",
        "name": "Primary closed-loop control",
        "sensor_ids": sensor_ids,
        "controller_ids": controller_ids,
        "actuator_ids": actuator_ids,
        "feedback_interface_ids": unique_strings(
            item.get("id") for item in interfaces
            if text(item.get("from_component_id") or item.get("from")) in sensor_ids
            and text(item.get("to_component_id") or item.get("to")) in controller_ids
        ),
        "command_interface_ids": unique_strings(
            item.get("id") for item in interfaces
            if text(item.get("from_component_id") or item.get("from")) in controller_ids
            and text(item.get("to_component_id") or item.get("to")) in actuator_ids
        ),
        "control_strategy": "unresolved closed-loop controller",
        "safe_state": "disable or de-energize the controlled output on invalid feedback",
        "status": "unverified",
        "confidence": 0.52,
        "provenance": "derived_deterministically",
        "unresolved_questions": ["Confirm sample rate, latency budget, plant limits, stability margins, saturation, and fault response."],
    }, 0)]


def _derive_mechanical_constraints(architecture_text: str, components: list[Mapping[str, Any]], requirements: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    mechanical_ids = _component_ids(components, r"frame|chassis|enclosure|housing|mount|bracket|wheel|propeller|gearbox|shaft|bearing|payload|mechanical")
    moving_ids = _component_ids(components, r"motor|actuator|servo|solenoid|wheel|propeller|fan|pump|valve|gearbox|shaft")
    sensor_ids = _component_ids(components, r"camera|lidar|radar|antenna|ultrasonic|sensor")
    thermal_ids = _component_ids(components, r"processor|jetson|gpu|fpga|inverter|converter|driver|motor|battery|heater|power supply")
    if mechanical_ids or moving_ids:
        output.append(normalize_mechanical_constraint({
            "id": "mechanical_structural_load_path",
            "component_ids": unique_strings([*mechanical_ids, *moving_ids]),
            "kind": "structural_load_path",
            "description": "Define mounting, load transfer, fastener retention, tolerance stack, and clearance for every carried and moving component.",
            "verification_method": "drawing review plus load, vibration, and interference verification appropriate to the product class",
            "status": "unverified",
            "confidence": 0.68,
            "provenance": "derived_deterministically",
        }, len(output)))
    if sensor_ids:
        output.append(normalize_mechanical_constraint({
            "id": "mechanical_sensor_field_of_view",
            "component_ids": sensor_ids,
            "kind": "sensor_placement",
            "description": "Preserve field of view, calibration datum, environmental protection, cable bend radius, and service access.",
            "verification_method": "coverage and occlusion review on the physical integration model",
            "status": "unverified",
            "confidence": 0.7,
            "provenance": "derived_deterministically",
        }, len(output)))
    if thermal_ids and re.search(r"thermal|cooling|high power|high current|gpu|jetson|inverter|motor drive|sealed", architecture_text, re.I):
        output.append(normalize_mechanical_constraint({
            "id": "mechanical_thermal_integration",
            "component_ids": thermal_ids,
            "kind": "thermal_integration",
            "description": "Define heat paths, airflow or conduction, hot-surface separation, derating, and service clearances.",
            "verification_method": "worst-case thermal analysis followed by instrumented thermal test",
            "status": "unverified",
            "confidence": 0.7,
            "provenance": "derived_deterministically",
        }, len(output)))
    # Preserve quantitative mechanical requirements as explicit constraints.
    for requirement in requirements:
        subject = clean_id(requirement.get("subject"), "")
        if subject not in {"size", "mass", "payload_capacity", "operating_environment", "sensing_range"}:
            continue
        output.append(normalize_mechanical_constraint({
            "id": f"mechanical_requirement_{requirement.get('id')}",
            "component_ids": mechanical_ids or unique_strings(item.get("id") for item in components),
            "kind": subject,
            "description": text(requirement.get("statement") or requirement.get("description") or requirement.get("title")),
            "value": requirement.get("value"),
            "unit": requirement.get("unit"),
            "requirement_ids": [requirement.get("id")],
            "verification_method": text(requirement.get("verification_method")),
            "status": "unverified",
            "confidence": 0.85,
            "provenance": "derived_deterministically",
        }, len(output)))
    return output


def _derive_safety_functions(architecture_text: str, components: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    detection_ids = _component_ids(components, r"sensor|watchdog|diagnostic|monitor|bumper|interlock|estop|e-stop|emergency stop")
    logic_ids = _component_ids(components, r"safety controller|safety plc|controller|mcu|plc|relay")
    actuation_ids = _component_ids(components, r"contactor|relay|brake|shutdown|disconnect|driver enable|motor driver|inverter")
    # Do not infer a safety function solely from a supplier/category adjective
    # such as "automotive blade fuse". Safety architecture must be justified by
    # an explicit hazard/safe-state requirement or a real safety component.
    safety_requested = bool(re.search(
        r"safety[- ]?critical|functional safety|hazard|safe state|fault[- ]?tolerant|fail[- ]?safe|emergency stop|e-stop|interlock|asil|sil[ -]?[1-4]",
        architecture_text,
        re.I,
    ))
    if not safety_requested and not _component_ids(components, r"estop|e-stop|emergency stop|safety plc|contactor|interlock"):
        return []
    return [normalize_safety_function({
        "id": "safety_primary_safe_state",
        "name": "Primary hazard response",
        "hazard": "unsafe energy or motion following a detected fault or emergency command",
        "detection_component_ids": detection_ids,
        "logic_component_ids": logic_ids,
        "actuation_component_ids": actuation_ids,
        "safe_state": "remove hazardous energy, inhibit restart, and preserve diagnostics until deliberate reset",
        "independence": "confirm independence from non-safety application software for the required integrity level",
        "diagnostic_coverage": "unresolved",
        "reset_policy": "manual or supervised reset after fault clearance",
        "status": "unverified",
        "confidence": 0.58,
        "provenance": "derived_deterministically",
        "unresolved_questions": ["Determine hazard analysis, required integrity level, response time, diagnostics, and single-fault behavior."],
    }, 0)]


def _derive_redundancy_groups(architecture_text: str, components: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    # Do not infer system redundancy from phrases such as "redundant battery
    # measurement" or "redundant ADC check". A redundancy group requires
    # explicit duplicated architecture or failover intent.
    if not re.search(
        r"(?:redundant\s+(?:controller|processor|computer|plc|fpga|power supply|network|channel|system)|"
        r"dual\s+(?:controller|processor|computer|plc|fpga|channel)|triplex|n\+1|hot standby|active[- ]?standby|failover|fault[- ]?tolerant\s+(?:architecture|system|controller))",
        architecture_text,
        re.I,
    ):
        return []
    controller_ids = _component_ids(components, r"controller|processor|computer|plc|fpga|network switch|power supply")
    return [normalize_redundancy_group({
        "id": "redundancy_primary",
        "member_ids": controller_ids,
        "mode": "redundant",
        "voting": "unresolved",
        "failover": "detect fault, isolate failed member, and transition without violating safe-state constraints",
        "common_cause_mitigation": "separate power, clock, communication, software, and physical dependencies where required",
        "fault_detection": "unresolved",
        "degraded_mode": "unresolved",
        "status": "unverified",
        "confidence": 0.48,
        "provenance": "derived_deterministically",
    }, 0)]


def _derive_software_deployments(compute_nodes: list[Mapping[str, Any]], software_elements: list[Mapping[str, Any]], architecture_text: str) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for node in compute_nodes:
        component_id = text(node.get("component_id"))
        role = clean_id(node.get("role"), "general_compute")
        runtime = text(node.get("execution_model"))
        os_name = text(node.get("operating_system"))
        if role == "programmable_logic":
            runtime = "HDL fabric"
        elif role == "plc":
            runtime = "PLC scan-cycle runtime"
        elif role == "application_processor" and not os_name:
            os_name = "Linux"
        linked = unique_strings(
            item.get("id") for item in software_elements
            if text(item.get("execution_target")) == component_id
            or component_id in unique_strings(item.get("hardware_dependency_ids"))
        )
        output.append(normalize_software_deployment({
            "id": f"deployment_{component_id}",
            "target_component_id": component_id,
            "runtime": runtime or "unspecified",
            "operating_system": os_name,
            "software_element_ids": linked,
            "update_strategy": "A/B or rollback-capable update" if re.search(r"production|field update|remote update|connected|cloud", architecture_text, re.I) else "unresolved",
            "recovery_strategy": "watchdog plus recoverable boot or safe fallback appropriate to the target",
            "security_boundary": "define trust boundary, credentials, secure boot, and debug-port policy for connected targets" if re.search(r"wifi|ethernet|cellular|cloud|usb|network", architecture_text, re.I) else "local device boundary",
            "status": "unverified",
            "confidence": 0.62,
            "provenance": "derived_deterministically",
        }, len(output)))
    return output


def _derive_real_time_constraints(architecture_text: str, control_loops: list[Mapping[str, Any]], compute_nodes: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not control_loops and not re.search(r"real[- ]?time|deterministic|deadline|latency|control loop|ethercat|motion control", architecture_text, re.I):
        return []
    owner_ids = unique_strings([
        *(loop.get("id") for loop in control_loops),
        *(node.get("component_id") for node in compute_nodes if clean_id(node.get("role"), "") in {"real_time_controller", "safety_controller", "plc", "programmable_logic"}),
    ])
    return [normalize_real_time_constraint({
        "id": "rt_primary_deadline",
        "owner_ids": owner_ids,
        "criticality": "safety_critical" if re.search(r"safety|medical|aerospace|automotive", architecture_text, re.I) else "control_critical",
        "miss_consequence": "enter a bounded degraded or safe state; never continue hazardous output with stale control data",
        "scheduling_policy": "define periodic tasks, interrupt/DMA ownership, priority inversion controls, and WCET evidence",
        "status": "unverified",
        "confidence": 0.5,
        "provenance": "derived_deterministically",
        "unresolved_questions": ["Specify period, deadline, jitter, WCET, and end-to-end latency budgets."],
    }, 0)]


def _derive_data_flows(components: list[Mapping[str, Any]], interfaces: list[Mapping[str, Any]], networks: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    sensor_ids = set(_component_ids(components, r"sensor|camera|lidar|radar|encoder|adc|data acquisition|gnss"))
    compute_ids = set(_component_ids(components, r"controller|processor|computer|fpga|plc|gpu|storage"))
    output: list[dict[str, Any]] = []
    for network in networks:
        network_nodes = set(unique_strings(network.get("node_ids")))
        sources = sorted(network_nodes & sensor_ids)
        sinks = sorted(network_nodes & compute_ids)
        if not sources or not sinks:
            continue
        output.append(normalize_data_flow({
            "id": f"flow_{network.get('id')}",
            "source_ids": sources,
            "sink_ids": sinks,
            "interface_ids": unique_strings(network.get("interface_ids")),
            "data_type": text(network.get("protocol")) + " data",
            "status": "unverified",
            "confidence": 0.58,
            "provenance": "derived_deterministically",
        }, len(output)))
    return output


def _derive_thermal_zones(architecture_text: str, components: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    hot_ids = _component_ids(components, r"gpu|jetson|fpga|processor|motor|inverter|converter|driver|battery|heater|power supply|charger")
    if not hot_ids:
        return []
    if not re.search(r"thermal|cooling|sealed|high power|high current|motor|inverter|gpu|fpga|charger|battery", architecture_text, re.I):
        return []
    return [normalize_thermal_zone({
        "id": "thermal_primary_zone",
        "component_ids": hot_ids,
        "cooling_strategy": "unresolved; select passive conduction, natural convection, forced air, or liquid cooling from worst-case dissipation and environment",
        "airflow_requirement": "preserve inlet/outlet and recirculation clearances when airflow is used",
        "thermal_interface": "define heat spreader, heat sink, enclosure conduction, and sensor locations",
        "status": "unverified",
        "confidence": 0.52,
        "provenance": "derived_deterministically",
        "unresolved_questions": ["Confirm dissipation, ambient, altitude, enclosure sealing, derating, and maximum junction/case temperatures."],
    }, 0)]


def _merge_records(explicit: list[dict[str, Any]], derived: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for record in [*explicit, *derived]:
        record_id = text(record.get("id"))
        if not record_id:
            continue
        if record_id not in by_id:
            by_id[record_id] = deepcopy(record)
            output.append(by_id[record_id])
            continue
        existing = by_id[record_id]
        # Explicit/model-authored fields win over derived blanks. Merge ID lists.
        for key, value in record.items():
            if key.endswith("_ids") or key in {"assumptions", "unresolved_questions", "responsibilities", "processes", "tasks"}:
                existing[key] = unique_strings([*as_list(existing.get(key)), *as_list(value)])
            elif existing.get(key) in (None, "", [], {}, "unspecified", "unverified") and value not in (None, "", [], {}):
                existing[key] = deepcopy(value)
    return output


def derive_architecture_extensions(
    architecture: Mapping[str, Any],
    *,
    components: list[Mapping[str, Any]],
    interfaces: list[Mapping[str, Any]],
    software_elements: list[Mapping[str, Any]],
    subsystems: list[Mapping[str, Any]],
    requirements: list[Mapping[str, Any]],
    existing_model: Mapping[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Return normalized explicit + deterministic derived extension records."""
    existing_model = as_dict(existing_model)
    explicit_container = as_dict(architecture.get("architecture_extensions"))
    explicit: dict[str, list[dict[str, Any]]] = {}
    for name in EXTENSION_COLLECTIONS:
        values = (
            architecture.get(name)
            or explicit_container.get(name)
            or existing_model.get(name)
            or []
        )
        explicit[name] = normalize_extension_collection(name, values)

    architecture_text = _architecture_text(architecture, requirements)

    explicit_compute_components = {
        text(item.get("component_id")) for item in explicit["compute_nodes"] if text(item.get("component_id"))
    }
    derived_compute = [
        item for item in _derive_compute_nodes(components, software_elements)
        if text(item.get("component_id")) not in explicit_compute_components
    ]
    compute_nodes = _merge_records(explicit["compute_nodes"], derived_compute)

    explicit_logic_components = {
        text(item.get("component_id")) for item in explicit["programmable_logic"] if text(item.get("component_id"))
    }
    derived_logic = [
        item for item in _derive_programmable_logic(compute_nodes, components)
        if text(item.get("component_id")) not in explicit_logic_components
    ]
    programmable_logic = _merge_records(explicit["programmable_logic"], derived_logic)
    derived_clocks, derived_resets = _derive_clock_reset_domains(programmable_logic)
    clock_domains = _merge_records(explicit["clock_domains"], derived_clocks)
    reset_domains = _merge_records(explicit["reset_domains"], derived_resets)
    # A compiler-owned topology already contains authoritative domain records
    # produced from the same positive/return transactions that generated the
    # graph. Re-deriving one domain per wire/net fragments complete rails into
    # synthetic source-less or return-less domains (for example a 24 VAC
    # branch and its common conductor), which then creates blockers that do not
    # exist in the compiled circuit. Legacy/model-authored graphs still use the
    # deterministic derivation as a recovery aid.
    if bool(architecture.get("compiler_owned_topology")) and explicit["power_domains"]:
        power_domains = explicit["power_domains"]
    else:
        power_domains = _merge_records(explicit["power_domains"], _derive_power_domains(components, interfaces))
    explicit_network_protocols = {
        _network_protocol_family(item.get("protocol")) for item in explicit["networks"] if _network_protocol_family(item.get("protocol"))
    }
    derived_networks = [
        item for item in _derive_networks(components, interfaces)
        if _network_protocol_family(item.get("protocol")) not in explicit_network_protocols
    ]
    networks = _merge_records(explicit["networks"], derived_networks)
    control_loops = explicit["control_loops"] or _derive_control_loops(architecture_text, components, interfaces)
    mechanical_constraints = _merge_records(
        explicit["mechanical_constraints"],
        _derive_mechanical_constraints(architecture_text, components, requirements),
    )
    safety_functions = explicit["safety_functions"] or _derive_safety_functions(architecture_text, components)
    redundancy_groups = explicit["redundancy_groups"] or _derive_redundancy_groups(architecture_text, components)
    explicit_deployment_targets = {
        text(item.get("target_component_id")) for item in explicit["software_deployments"] if text(item.get("target_component_id"))
    }
    derived_deployments = [
        item for item in _derive_software_deployments(compute_nodes, software_elements, architecture_text)
        if text(item.get("target_component_id")) not in explicit_deployment_targets
    ]
    software_deployments = _merge_records(explicit["software_deployments"], derived_deployments)
    real_time_constraints = _merge_records(
        explicit["real_time_constraints"],
        _derive_real_time_constraints(architecture_text, control_loops, compute_nodes),
    )
    data_flows = explicit["data_flows"] or _derive_data_flows(components, interfaces, networks)
    thermal_zones = explicit["thermal_zones"] or _derive_thermal_zones(architecture_text, components)

    # Isolation is not safely inferred from mere voltage differences. Preserve
    # explicit boundaries and derive only when an isolator/transformer/optical
    # component is already present in the graph.
    derived_isolation: list[dict[str, Any]] = []
    isolation_ids = _component_ids(components, r"isolator|isolation transformer|opto|optocoupler|digital isolator|isolated transceiver|galvanic")
    if isolation_ids:
        derived_isolation.append(normalize_isolation_boundary({
            "id": "isolation_explicit_components",
            "isolation_component_ids": isolation_ids,
            "isolation_type": "galvanic_unspecified",
            "status": "unverified",
            "confidence": 0.58,
            "provenance": "derived_deterministically",
            "unresolved_questions": ["Bind both sides to explicit power/ground domains and confirm working voltage, surge, creepage, and clearance."],
        }, 0))
    isolation_boundaries = _merge_records(explicit["isolation_boundaries"], derived_isolation)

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


def extension_summary(extensions: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": EXTENSION_SCHEMA_VERSION,
        "counts": {name: len(as_list(extensions.get(name))) for name in EXTENSION_COLLECTIONS},
    }


__all__ = [
    "EXTENSION_SCHEMA_VERSION",
    "EXTENSION_COLLECTIONS",
    "derive_architecture_extensions",
    "extension_summary",
    "normalize_extension_collection",
]
