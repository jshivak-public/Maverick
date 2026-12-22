from __future__ import annotations

from copy import deepcopy

from architecture.electronic_rules import validate_uart
from architecture.release_contract import apply_candidate_release_contract
from electrical_design.readiness import build_readiness_report
from electrical_design.realization import build_electrical_design_revision, classify_component


def _uart_architecture() -> dict:
    return {
        "project_id": "proj_uart_realization",
        "architecture_revision": 4,
        "system_revision_id": "proj_uart_realization:system_revision:4:test",
        "components": [
            {
                "id": "mcu",
                "label": "Controller",
                "type": "Controller",
                "component_form": "bare_ic",
                "mpn": "STM32G0B1CBT6",
                "package": "LQFP48",
                "capabilities": ["controller", "protocol_host"],
                "requirement_ids": ["req_control"],
            },
            {
                "id": "sensor",
                "label": "Commercial UART sensor breakout",
                "type": "Sensor",
                "exact_part": "Acme UART Sensor Breakout",
                "capabilities": ["sensor", "protocol_device"],
                "requirement_ids": ["req_sensor"],
            },
        ],
        "connections": [
            {
                "id": "uart_tx",
                "from": "mcu",
                "to": "sensor",
                "protocol": "uart",
                "wire_kind": "data",
                "source_signal_role": "TX",
                "target_signal_role": "RX",
                "requirement_ids": ["req_control", "req_sensor"],
            },
            {
                "id": "uart_rx",
                "from": "sensor",
                "to": "mcu",
                "protocol": "uart",
                "wire_kind": "data",
                "source_signal_role": "TX",
                "target_signal_role": "RX",
                "requirement_ids": ["req_control", "req_sensor"],
            },
        ],
    }


def _role_by_component(realization: dict) -> dict[str, dict]:
    return {item["component_id"]: item for item in realization["implementation_roles"]}


def _requirements_for(realization: dict, subject_id: str) -> set[str]:
    return {
        item["kind"]
        for item in realization["electrical_requirements"]
        if item.get("subject_id") == subject_id
    }


def test_a_semantic_uart_can_be_zero_blocker_with_unresolved_physical_terminals():
    architecture = _uart_architecture()

    uart_issues = validate_uart(architecture)
    assert uart_issues == []
    architecture["structural_blockers"] = uart_issues
    released = apply_candidate_release_contract({"architecture": deepcopy(architecture)})
    assert released["architecture"]["structural_blocker_count"] == 0
    assert released["architecture"]["commit_allowed"] is True

    realization = build_electrical_design_revision(architecture)
    assert realization["readiness_report"]["readiness_percent"] < 100
    intents = {item["architecture_interface_id"]: item for item in realization["interface_intents"]}
    assert intents["uart_tx"]["source"]["logical_role"] == "TX"
    assert intents["uart_tx"]["target"]["logical_role"] == "RX"
    assert intents["uart_tx"]["source"]["physical_terminal"] is None
    assert intents["uart_tx"]["target"]["physical_terminal"] is None
    assert intents["uart_tx"]["source"]["physical_terminal_status"] == "unresolved"
    assert intents["uart_tx"]["target"]["physical_terminal_status"] == "unresolved"
    assert {
        item["subject_id"]
        for item in realization["electrical_requirements"]
        if item["kind"] == "physical_terminal"
    } >= {"uart_tx:source", "uart_tx:target", "uart_rx:source", "uart_rx:target"}


def test_b_bare_mcu_requires_pin_datasheet_and_support_realization():
    component = {
        "id": "mcu",
        "label": "STM32G0 bare microcontroller",
        "type": "Microcontroller",
        "component_form": "bare_ic",
        "manufacturer": "STMicroelectronics",
        "mpn": "STM32G0B1CBT6",
        "package": "LQFP48",
    }
    role = classify_component(component, architecture_revision_id="arch:1")
    assert role["implementation_class"] == "bare_ic"
    assert role["requires_internal_circuit_synthesis"] is True

    realization = build_electrical_design_revision({"components": [component], "connections": []})
    kinds = _requirements_for(realization, "mcu")
    assert {"physical_pin_catalog", "datasheet", "support_circuit", "footprint"} <= kinds


def test_c_commercial_sensor_breakout_is_module_without_internal_ic_synthesis():
    component = {
        "id": "imu_breakout",
        "label": "Orientation sensor",
        "type": "Sensor",
        "part_id": "imu_material",
    }
    realization = build_electrical_design_revision({
        "components": [component],
        "connections": [],
        "materials": [{
            "id": "imu_material",
            "exact_part": "Adafruit 9-DOF Orientation IMU Fusion Breakout - BNO085",
            "metadata": {"is_module": True},
        }],
    })
    role = _role_by_component(realization)["imu_breakout"]
    assert role["implementation_class"] in {"prebuilt_module", "board_module"}
    assert role["requires_internal_circuit_synthesis"] is False
    assert role["expose_external_terminals_only"] is True
    selected = realization["selected_parts"][0]
    # A material/reference label may describe the desired module form, but it is
    # not an authoritative selected identity until evidence anchors the product.
    assert selected["exact_part"] == ""
    assert selected["display_description"].startswith("Adafruit 9-DOF")
    assert selected["implementation_requirement"]["requires_product_selection"] is True
    assert "support_circuit" not in _requirements_for(realization, "imu_breakout")


def test_d_motor_is_external_device_not_driver_module():
    component = {
        "id": "drive_motor",
        "label": "24 V brushed DC drive motor",
        "type": "Actuator",
        "kind": "motor",
        "canonical_role": "motor",
        "capabilities": ["actuator", "consumes_power"],
    }
    role = classify_component(component, architecture_revision_id="arch:3")
    assert role["implementation_class"] == "external_device"
    assert role["requires_internal_circuit_synthesis"] is False
    assert role["expose_external_terminals_only"] is True


def test_e_pure_mechanical_propeller_is_excluded_from_realization_obligations():
    component = {
        "id": "propeller",
        "label": "5-inch tri-blade propeller",
        "type": "Mechanical Load",
        "layer": "mechanical",
        "domain": "mechanical",
    }
    realization = build_electrical_design_revision({"components": [component], "connections": []})
    role = _role_by_component(realization)["propeller"]
    assert role["implementation_class"] == "mechanical_only"
    assert role["included_in_electrical_realization"] is False
    assert not [item for item in realization["selected_parts"] if item["component_id"] == "propeller"]
    assert not [
        item for item in realization["electrical_requirements"]
        if "propeller" in item.get("traceability", {}).get("architecture_component_ids", [])
    ]


def test_f_readiness_is_deterministic_and_monotonic_as_obligations_close():
    realization = build_electrical_design_revision(_uart_architecture())
    obligations = deepcopy(realization["electrical_requirements"])

    first = build_readiness_report(obligations)
    repeated = build_readiness_report(deepcopy(obligations))
    assert repeated == first

    obligations[0]["status"] = "document_supported"
    second = build_readiness_report(obligations)
    assert second["readiness_percent"] >= first["readiness_percent"]
    assert second["closed_obligations"] >= first["closed_obligations"]

    for obligation in obligations:
        obligation["status"] = "deterministically_verified"
    complete = build_readiness_report(obligations)
    assert complete["readiness_percent"] == 100
    assert complete["open_obligations"] == 0
    assert complete["closed_obligations"] == complete["total_obligations"]


def test_realization_revision_traces_to_architecture_ids_not_labels():
    architecture = _uart_architecture()
    first = build_electrical_design_revision(architecture)
    second = build_electrical_design_revision(architecture, existing_revision=first)

    assert second["electrical_design_revision_id"] == first["electrical_design_revision_id"]
    assert second["revision"] == first["revision"]
    assert second["architecture_revision_id"] == architecture["system_revision_id"]
    assert second["traceability"]["architecture_component_ids"] == ["mcu", "sensor"]
    assert {item["architecture_interface_id"] for item in second["interface_intents"]} == {"uart_tx", "uart_rx"}


def test_realization_can_revision_independently_of_same_architecture_revision():
    architecture = {
        "project_id": "proj_revisioned_realization",
        "architecture_revision": 9,
        "system_revision_id": "proj_revisioned_realization:system_revision:9:stable",
        "components": [{"id": "sensor", "label": "Sensor", "type": "Sensor", "part_id": "sensor_part"}],
        "connections": [],
        "materials": [],
    }
    first = build_electrical_design_revision(architecture)
    enriched = deepcopy(architecture)
    enriched["materials"] = [{
        "id": "sensor_part",
        "exact_part": "Commercial Sensor Breakout",
        "metadata": {"is_module": True},
    }]
    second = build_electrical_design_revision(enriched, existing_revision=first)

    assert second["architecture_revision_id"] == first["architecture_revision_id"]
    assert second["revision"] == first["revision"] + 1
    assert second["electrical_design_revision_id"] != first["electrical_design_revision_id"]
    assert second["parent_electrical_design_revision_id"] == first["electrical_design_revision_id"]
    assert second["revision_history"][-1]["electrical_design_revision_id"] == second["electrical_design_revision_id"]
