from __future__ import annotations

from architecture.electronic_rules import validate_uart
from architecture.model_contract import evaluate_model_contract
from architecture.peripheral_defaults import repair_unambiguous_peripheral_harnesses


def _serial_candidate():
    return {
        "components": [
            {
                "id": "flight_controller",
                "label": "STM32F405 flight controller",
                "type": "Controller",
                "pins": [
                    "UART1_TX", "UART1_RX",
                    "UART2_TX", "UART2_RX",
                    "UART3_TX", "UART3_RX",
                ],
                "typed_interfaces": [],
            },
            {
                "id": "elrs_receiver",
                "label": "ExpressLRS receiver",
                "type": "Communication",
                "role": "Full-duplex CRSF receiver",
                "pins": ["TX", "RX"],
                "typed_interfaces": [],
            },
            {
                "id": "gps",
                "label": "Matek M10 GNSS module",
                "type": "Sensor",
                "role": "GPS telemetry and configuration over UART",
                "pins": ["TX", "RX"],
                "typed_interfaces": [],
            },
            {
                "id": "vtx",
                "label": "Analog 5.8 GHz VTX",
                "type": "Communication",
                "role": "Analog video transmitter with SmartAudio control",
                "pins": ["CONTROL"],
                "typed_interfaces": [],
            },
        ],
        "connections": [
            {
                "id": "elrs_tx",
                "from": "elrs_receiver",
                "to": "flight_controller",
                "source_component_id": "elrs_receiver",
                "target_component_id": "flight_controller",
                "from_pin": "TX",
                "to_pin": "UART1_RX",
                "source_pin": "TX",
                "target_pin": "UART1_RX",
                "protocol": "uart",
                "link_mode": "full_duplex",
                "classification": "data",
                "connection_kind": "data",
            },
            {
                "id": "vtx_control",
                "from": "flight_controller",
                "to": "vtx",
                "source_component_id": "flight_controller",
                "target_component_id": "vtx",
                "from_pin": "UART3_TX",
                "to_pin": "CONTROL",
                "source_pin": "UART3_TX",
                "target_pin": "CONTROL",
                "protocol": "uart",
                "link_mode": "full_duplex",
                "classification": "control",
                "connection_kind": "control",
                "label": "VTX CONTROL",
            },
        ],
        "materials": [],
    }


def test_partial_fpv_uart_harnesses_close_without_inventing_vtx_return_wire():
    fixed = repair_unambiguous_peripheral_harnesses(_serial_candidate())

    assert validate_uart(fixed) == []

    edges = {item["id"]: item for item in fixed["connections"]}
    assert any(
        item.get("from") == "flight_controller"
        and item.get("to") == "elrs_receiver"
        and item.get("from_pin") == "UART1_TX"
        and item.get("to_pin") == "RX"
        for item in edges.values()
    )
    assert any(
        item.get("from") == "gps"
        and item.get("to") == "flight_controller"
        and item.get("from_pin") == "TX"
        for item in edges.values()
    )
    assert any(
        item.get("from") == "flight_controller"
        and item.get("to") == "gps"
        and item.get("to_pin") == "RX"
        for item in edges.values()
    )

    vtx_edges = [
        item for item in fixed["connections"]
        if {item.get("from"), item.get("to")} == {"flight_controller", "vtx"}
        and item.get("protocol") == "uart"
    ]
    assert len(vtx_edges) == 1
    assert vtx_edges[0]["link_mode"] == "simplex_tx"
    assert next(item for item in fixed["components"] if item["id"] == "vtx")["uart_mode"] == "simplex_rx"


def _requirement(requirement_id: str, description: str, subject: str = "functional_capability"):
    return {
        "id": requirement_id,
        "description": description,
        "subject": subject,
        "required": True,
        "minimum_quantity": 1,
    }


def test_architecture_artifacts_cover_non_component_contract_requirements():
    contract = {
        "contract_id": "fpv_contract",
        "requirements": [
            _requirement("req_arch", "Generate the complete system architecture."),
            _requirement("req_bom", "Generate a BOM."),
            _requirement("req_mass_budget", "Generate a mass budget."),
            _requirement("req_mass_limit", "The quadcopter shall weigh less than 800 g ready to fly.", "mass"),
            _requirement("req_power", "Generate a power budget."),
            _requirement("req_cost", "The complete system shall cost less than $700 including one battery.", "project_cost"),
            _requirement("req_firmware", "Generate firmware configuration."),
            _requirement("req_comms", "Generate a communication mapping."),
            _requirement("req_mechanical", "Generate a mechanical integration plan."),
            _requirement("req_tests", "Generate validation tests."),
        ],
        "relationships": [],
    }
    architecture = {
        "components": [
            {"id": "flight_controller", "label": "F405 FC", "type": "Controller", "requirement_ids": []},
            {"id": "frame", "label": "5-inch frame", "type": "Mechanical Structure", "requirement_ids": []},
        ],
        "connections": [
            {"id": "fc_mount", "from": "flight_controller", "to": "frame", "kind": "mechanical_mount"},
            {"id": "crsf", "from": "receiver", "to": "flight_controller", "protocol": "uart", "link_mode": "full_duplex"},
        ],
        "materials": [
            {
                "id": "fc_part", "name": "F405 FC", "required": True,
                "unit_mass_g": 8.0, "unit_cost_usd": 55.0,
            },
            {
                "id": "frame_part", "name": "5-inch frame", "required": True,
                "unit_mass_g": 130.0, "unit_cost_usd": 70.0,
            },
        ],
        "power_budget": {"capacity_wh": 32.56, "estimated_runtime_min": 8.1},
        "mass_budget": {"total_mass_g": 742.0, "limit_mass_g": 800.0},
        "cost_budget": {"total_cost_usd": 511.0, "limit_cost_usd": 700.0},
        "communication_mapping": [{"id": "crsf_map", "protocol": "crsf", "connection_ids": ["crsf"]}],
        "firmware_configuration": {"platform": "Betaflight", "settings": [{"name": "serialrx_provider", "value": "CRSF"}]},
        "mechanical_integration_plan": [{"id": "stack", "description": "Mount FC stack and route antennas."}],
        "workflow_steps": [{"order": 1, "title": "Configure and inspect", "test": "Bench-test receiver failsafe."}],
        "validation_requirements": [{"id": "mass_test", "requirement": "Weigh RTF vehicle"}],
    }

    failures, metrics = evaluate_model_contract(architecture, contract)

    assert failures == []
    assert set(metrics["covered_requirement_ids"]) == {
        item["id"] for item in contract["requirements"]
    }


def test_missing_requested_mass_budget_remains_a_quality_failure():
    contract = {
        "contract_id": "missing_budget",
        "requirements": [_requirement("req_mass_budget", "Generate a mass budget.")],
        "relationships": [],
    }
    architecture = {
        "components": [{"id": "frame", "label": "Frame", "type": "Mechanical Structure"}],
        "connections": [],
        "materials": [{"id": "frame_part", "name": "Frame", "required": True}],
    }

    failures, _ = evaluate_model_contract(architecture, contract)

    assert any(item["code"] == "QUALITY.MODEL_REQUIREMENT_REQ_MASS_BUDGET_MISSING" for item in failures)
