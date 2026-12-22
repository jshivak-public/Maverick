from __future__ import annotations

from copy import deepcopy

import pytest

from architecture.canonical_pipeline import run_canonical_pipeline
from architecture.electronic_engine import run_electronic_engine
from architecture.pattern_compiler import (
    audit_compiler_semantics,
    compile_pattern_architecture,
    deterministic_pattern_selection,
)


ROBOT_PROMPT = """
Design a protected 24 V battery-powered indoor autonomous robot. A Jetson-class
Linux computer must run perception, mapping, planning, and navigation from two
supported high-bandwidth cameras. Provide four independently controlled brushed
DC motors and four quadrature encoders. Stable closed-loop motor control must
continue and transition safely if Linux crashes, so use a separate real-time
MCU. Define bidirectional communication between the Linux processor and MCU.
Include command heartbeat, sequence, integrity/CRC, freshness and timeout-safe
behavior; a hardwired normally-closed emergency stop that disables motor drive;
separate compute and motor rails; controlled grounding and motor-noise handling;
active compute cooling and thermal monitoring; versioned updates and failsafe
startup. No wireless connectivity.
""".strip()


def _intent(*, transport: str | None = None) -> dict:
    selected = []
    if transport:
        selected.append(
            {
                "id": "DEC-TRANSPORT-001",
                "decision_slot_id": "SLOT-TRANSPORT-001",
                "selected_option": transport,
                "origin": "user_explicit" if transport in {"can", "can_fd", "uart", "ethernet"} else "architecture_pattern_selection",
                "rationale": f"Use the committed {transport} transport selection.",
                "satisfies_requirement_ids": ["REQ-COMMS"],
                "satisfies_obligation_ids": ["OBL-PROTOCOL"],
                "confidence": 1.0,
            }
        )
    return {
        "explicit_requirements": [
            {"id": "REQ-COMPUTE", "statement": "Run perception, mapping, planning and navigation on Linux using two high-bandwidth cameras."},
            {"id": "REQ-MOTION", "statement": "Provide four independently controlled brushed DC motors with four quadrature encoders."},
            {"id": "REQ-FAILURE", "statement": "Continue stable motor control and stop safely if Linux crashes."},
            {"id": "REQ-COMMS", "statement": "Define bidirectional communication between the Linux processor and MCU."},
            {"id": "REQ-SAFETY", "statement": "Provide a hardware emergency stop, separate rails, cooling, grounding, and motor-noise control."},
        ],
        "derived_obligations": [
            {"id": "OBL-REALTIME", "statement": "A separate real-time MCU owns local feedback loops and quadrature capture.", "derived_from_requirement_ids": ["REQ-FAILURE", "REQ-MOTION"]},
            {"id": "OBL-PROTOCOL", "statement": "Interprocessor commands and status require heartbeat, sequence, CRC, freshness, timeout, and startup-disabled behavior.", "derived_from_requirement_ids": ["REQ-COMMS", "REQ-FAILURE"]},
            {"id": "OBL-POWER", "statement": "Separate protected motor and compute rails require controlled returns, transient energy, and noise isolation.", "derived_from_requirement_ids": ["REQ-SAFETY"]},
        ],
        "architecture_decision_slots": [
            {
                "id": "SLOT-TRANSPORT-001",
                "capability_id": "processor_to_mcu_communication",
                "description": "Select the interprocessor transport.",
                "required": True,
                "allowed_options": ["usb_cdc", "uart", "can", "can_fd", "ethernet", "spi"],
                **({"selected_option": transport} if transport else {}),
            }
        ],
        "selected_decisions": selected,
        "prohibitions": [
            {"id": "PROH-WIRELESS", "statement": "No wireless, Wi-Fi, Bluetooth, or BLE connectivity."}
        ],
        "verification_obligations": [
            {"id": "VER-FAILSAFE", "statement": "Inject Linux loss, stale commands, CRC errors, E-stop, fan stall, and motor transients."}
        ],
        "required_domain_roles": [
            {"id": "ROLE-LINUX", "name": "Linux application compute"},
            {"id": "ROLE-MCU", "name": "real-time MCU"},
            {"id": "ROLE-MOTOR", "name": "motor and motor driver"},
            {"id": "ROLE-ENCODER", "name": "quadrature encoder"},
        ],
    }


def _compile(prompt: str = ROBOT_PROMPT, *, transport: str | None = None) -> tuple[dict, dict]:
    intent = _intent(transport=transport)
    selection = deterministic_pattern_selection(prompt, intent)
    response = compile_pattern_architecture(prompt, selection, intent)
    return selection, response["architecture"]


def _by_id(items: list[dict]) -> dict[str, dict]:
    return {str(item.get("id")): item for item in items}


def _assert_canonical_and_electrical_gates(architecture: dict, prompt: str) -> None:
    electronic_report = run_electronic_engine(deepcopy(architecture))
    electronic_blockers = [
        item for item in electronic_report.get("findings", [])
        if item.get("severity") in {"structural_blocker", "blocker", "error"}
    ]
    assert electronic_blockers == []

    canonical_result, canonical_diagnostics = run_canonical_pipeline(
        {"architecture": deepcopy(architecture)},
        user_prompt=prompt,
        max_repair_passes=0,
    )
    gate = canonical_diagnostics["completion_gate"]
    assert gate["blocker_count"] == 0
    assert gate["error_count"] == 0
    assert gate["all_must_requirements_have_implementation"] is True
    assert gate["all_must_requirements_have_verification"] is True
    assert gate["canonical_model_schema_valid"] is True
    assert gate["complete"] is True
    assert canonical_result["architecture"]["buildable"] is True
    assert canonical_result["architecture"]["design_status"] == "architecture_complete"
    assert not [
        item for item in canonical_result["architecture"]["canonical_validation_issues"]
        if item.get("severity") in {"blocker", "error"}
    ]


@pytest.mark.parametrize("run_number", range(3))
def test_reference_robot_compiles_repeatedly_with_default_usb(run_number: int) -> None:
    selection, architecture = _compile()
    assert run_number in range(3)  # fixture is intentionally exercised three independent times
    assert architecture["compiler_semantic_audit"]["passed"], architecture["compiler_semantic_audit"]["blockers"]
    assert not any(block["id"] == "primary_io" for block in selection["blocks"])

    components = _by_id(architecture["components"])
    assert components["primary_controller"]["architecture_pattern"] == "linux_sbc"
    assert components["realtime_mcu"]["hard_realtime_owner"] is True
    assert components["perception_cameras"]["quantity"] == 2
    assert components["motor_driver_bank"]["quantity"] == 4
    assert components["motor_bank"]["quantity"] == 4
    assert components["quadrature_encoder_bank"]["quantity"] == 4
    assert "controlled_load" not in components["realtime_mcu"]["capabilities"]
    assert "controlled_load" not in components["quadrature_encoder_bank"]["capabilities"]

    usb = components["interprocessor_transport"]
    assert usb["selected_transport"] == "usb_cdc"
    assert {
        "HOST_VBUS", "HOST_GND", "HOST_D+", "HOST_D-",
        "DEVICE_VBUS", "DEVICE_GND", "DEVICE_D+", "DEVICE_D-",
    } <= set(usb["pins"])
    protocol = _by_id(architecture["fabric_interfaces"])["interprocessor_command_status_contract"]
    assert protocol["protocol"] == "usb_cdc"
    assert protocol["integrity"] == {
        "crc_required": True,
        "sequence_required": True,
        "freshness_timestamp_required": True,
    }
    assert protocol["timing"]["heartbeat_required"] is True
    assert "disable all motor-driver channels" in protocol["timing"]["timeout_behavior"]
    assert "disabled" in protocol["timing"]["startup_state"]

    safety_gate = components["motor_safety_gate"]
    assert safety_gate["software_bypass_possible"] is False
    assert safety_gate["wire_break_state"] == "disabled"
    safety_edges = _by_id(architecture["connections"])
    assert {
        "estop_to_motor_safety_gate",
        "realtime_mcu_to_motor_safety_gate_permission",
        "motor_safety_gate_to_driver_enable",
    } <= set(safety_edges)
    driver_enable_edges = [
        item for item in architecture["connections"]
        if item.get("target_component_id") == "motor_driver_bank"
        and item.get("target_interface_id") == "motor_driver_bank_enable"
    ]
    assert [item["source_component_id"] for item in driver_enable_edges] == ["motor_safety_gate"]
    gate_interfaces = {item["interface_role"]: item for item in safety_gate["typed_interfaces"]}
    assert gate_interfaces["conditioned_nc_estop"]["default_state"] == "low"
    assert gate_interfaces["hardware_gate_enable"]["default_state"] == "low"
    gate_feeds = [item for item in architecture["connections"] if item.get("target_component_id") == "motor_safety_gate"]
    assert any(item["classification"] == "positive_power" for item in gate_feeds)
    assert any(item["classification"] == "ground" for item in gate_feeds)

    relationship_types = {item["relationship_type"] for item in architecture["connections"]}
    assert "thermal_interface" in relationship_types
    assert "mechanical_mount" in relationship_types
    assert {item["id"] for item in architecture["power_domains"]} >= {"compute_rail", "motor_rail"}
    assert architecture["thermal_strategy"]["mechanical_attachment_present"] is True
    assert {item["id"] for item in architecture["functional_partitions"]} >= {
        "linux_autonomy_services", "mcu_realtime_services", "software_update_and_failsafe"
    }

    materials = {
        item["canonical_bom_item_id"]: item for item in architecture["materials"]
    }
    for component in architecture["components"]:
        assert component["canonical_bom_item_id"] in materials
        assert component["selected_status"] not in {"provisional", "placeholder", "candidate"}
        assert component["traceability_paths"]
        for interface in component["typed_interfaces"]:
            assert interface["traceability_paths"]
    for canonical_id, material in materials.items():
        represented = sum(
            component["physical_instance_representation"]["quantity"]
            for component in architecture["components"]
            if component["canonical_bom_item_id"] == canonical_id
        )
        if represented:
            assert material["quantity"] == represented

    assert architecture["power_sources"]
    assert architecture["power_rails"]
    assert architecture["firmware_modules"]
    assert architecture["mechanical_elements"]
    assert architecture["power_states"]
    assert architecture["storage_architecture"]["allocated_storage_bytes"] >= architecture["storage_architecture"]["required_storage_bytes"]
    assert components["mcu_support_network"]["custom_designed"] is True
    assert components["battery_monitor"]["manufacturer"] == "Texas Instruments"
    assert components["battery_monitor"]["mpn"] == "INA228AIDGSR"
    _assert_canonical_and_electrical_gates(architecture, ROBOT_PROMPT)


def test_explicit_can_compiles_both_complete_physical_endpoints() -> None:
    prompt = ROBOT_PROMPT + " Use CAN-FD as the SBC-to-MCU transport."
    selection, architecture = _compile(prompt, transport="can_fd")
    assert architecture["compiler_semantic_audit"]["passed"], architecture["compiler_semantic_audit"]["blockers"]
    components = _by_id(architecture["components"])
    assert "host_can_adapter" in components
    assert "host_can_transceiver" in components
    assert "mcu_can_transceiver" in components
    assert components["interprocessor_can_bus"]["termination_count"] == 2
    assert components["interprocessor_can_bus"]["termination_ohms_each"] == 120
    assert sum("can_controller" in item.get("capabilities", []) for item in architecture["components"]) == 1
    assert sum("can_transceiver" in item.get("capabilities", []) for item in architecture["components"]) == 2

    labels = {str(item.get("label") or "").upper() for item in architecture["connections"]}
    assert any("CANH" in label for label in labels)
    assert any("CANL" in label for label in labels)
    powered = {
        item["target_component_id"] for item in architecture["connections"]
        if item["classification"] in {"positive_power", "power"}
    }
    returned = {
        item["target_component_id"] for item in architecture["connections"]
        if item["classification"] in {"ground", "return"}
    }
    physical = {"host_can_adapter", "host_can_transceiver", "mcu_can_transceiver"}
    assert physical <= powered
    assert physical <= returned
    materials = {item["canonical_bom_item_id"] for item in architecture["materials"]}
    assert all(components[item]["canonical_bom_item_id"] in materials for item in physical)
    assert not any(item.get("selected_status") == "provisional" for item in architecture["components"])

    decision = next(item for item in selection["selected_decisions"] if item["id"] == "DEC-TRANSPORT-001")
    assert decision["selected_option"] == "can_fd"
    assert decision["origin"] == "user_explicit"
    contract = _by_id(architecture["fabric_interfaces"])["interprocessor_command_status_contract"]
    assert contract["selected_decision_id"] == "DEC-TRANSPORT-001"
    _assert_canonical_and_electrical_gates(architecture, prompt)


def test_uart_is_compiled_and_unsupported_authoritative_transport_is_not_replaced() -> None:
    uart_selection, uart_architecture = _compile(ROBOT_PROMPT + " Use UART between the SBC and MCU.", transport="uart")
    assert uart_architecture["compiler_semantic_audit"]["passed"], uart_architecture["compiler_semantic_audit"]["blockers"]
    assert _by_id(uart_architecture["components"])["interprocessor_transport"]["selected_transport"] == "uart"
    uart_decision = next(item for item in uart_selection["selected_decisions"] if item["id"] == "DEC-TRANSPORT-001")
    assert uart_decision["selected_option"] == "uart"

    ethernet_selection, ethernet_architecture = _compile(
        ROBOT_PROMPT + " Use Ethernet between the SBC and MCU.", transport="ethernet"
    )
    ethernet_decision = next(item for item in ethernet_selection["selected_decisions"] if item["id"] == "DEC-TRANSPORT-001")
    assert ethernet_decision["selected_option"] == "ethernet"
    blockers = ethernet_architecture["compiler_semantic_audit"]["blockers"]
    assert any(item["code"] == "COMPILER.UNSUPPORTED_TRANSPORT_DECISION" for item in blockers)
    assert not any(
        item.get("selected_transport") == "usb_cdc"
        for item in ethernet_architecture["components"]
    )


def test_trace_gate_and_structured_prohibition_reject_unrelated_physical_function() -> None:
    selection, architecture = _compile()
    mutated = deepcopy(architecture)
    mutated["components"].append(
        {
            "id": "phantom_telemetry_radio",
            "label": "Phantom telemetry radio",
            "type": "Communication",
            "layer": "communication",
            "canonical_bom_item_id": "compute",
            "part_id": "compute",
            "bom_part_id": "compute",
            "capabilities": ["wireless", "wifi"],
            "typed_interfaces": [],
            "traceability_paths": [],
            "selected_status": "selected",
            "physical_instance_representation": {"mode": "aggregate", "quantity": 1},
        }
    )
    audit = audit_compiler_semantics(ROBOT_PROMPT, mutated, selection)
    codes = {item["code"] for item in audit["blockers"]}
    assert "COMPILER.TRACEABILITY_EDGE_MISSING" in codes
    assert "COMPILER.PROHIBITED_FUNCTION_PRESENT" in codes
    trace_blocker = next(item for item in audit["blockers"] if item["code"] == "COMPILER.TRACEABILITY_EDGE_MISSING" and item["subject_id"] == "phantom_telemetry_radio")
    assert trace_blocker["missing_traceability_edge"] == "phantom_telemetry_radio -> accepted_design_intent_root"


def test_generic_primary_io_and_placeholder_physical_identity_are_blocked() -> None:
    selection, architecture = _compile()
    placeholder_selection = deepcopy(selection)
    placeholder_selection["blocks"].append(
        {
            "id": "primary_io", "pattern": "generic_powered_peripheral",
            "label": "Primary application I/O", "quantity": 1,
            "exact_part": "Requirement-selected application interface module",
            "supply_voltage_v": 3.3, "protocol": "gpio", "external": False,
            "reason": "Generic fallback.",
        }
    )
    placeholder_architecture = deepcopy(architecture)
    placeholder_architecture["materials"][0]["exact_part"] = "TBD generic production-equivalent module"
    audit = audit_compiler_semantics(ROBOT_PROMPT, placeholder_architecture, placeholder_selection)
    codes = {item["code"] for item in audit["blockers"]}
    assert "COMPILER.UNSUPPORTED_GENERIC_FALLBACK" in codes
    assert "COMPILER.GENERIC_PHYSICAL_IDENTITY" in codes
