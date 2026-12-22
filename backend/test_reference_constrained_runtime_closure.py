from __future__ import annotations

from copy import deepcopy

from architecture import service
from architecture.peripheral_defaults import repair_unambiguous_peripheral_harnesses
from architecture.repair_guard import TOPOLOGY_REPLACEMENT, assess_repair_candidate


def _edge_roles(edge, component_id):
    if edge.get("from") == component_id:
        return str(edge.get("from_pin") or edge.get("source_pin") or ""), str(edge.get("to_pin") or edge.get("target_pin") or "")
    return str(edge.get("to_pin") or edge.get("target_pin") or ""), str(edge.get("from_pin") or edge.get("source_pin") or "")


def test_invalid_gps_receiver_tx_to_tx_is_removed_and_each_peripheral_gets_its_own_crossed_fc_uart():
    architecture = {
        "components": [
            {
                "id": "fc",
                "label": "STM32F405 flight controller",
                "type": "Controller",
                "pins": ["UART1_TX", "UART1_RX", "UART2_TX", "UART2_RX", "5V", "GND"],
            },
            {
                "id": "gps",
                "label": "Matek M10-5883 GNSS module",
                "type": "Sensor",
                "pins": ["TX", "5V", "GND"],
                "interfaces": ["UART navigation"],
            },
            {
                "id": "rx",
                "label": "ExpressLRS receiver",
                "type": "Communication",
                "pins": ["TX", "RX", "5V", "GND"],
                "interfaces": ["CRSF UART"],
            },
        ],
        "connections": [
            {
                "id": "c15",
                "from": "gps",
                "to": "rx",
                "from_pin": "TX",
                "to_pin": "TX",
                "protocol": "uart",
                "link_mode": "full_duplex",
                "wire_kind": "data",
            }
        ],
    }

    repaired = repair_unambiguous_peripheral_harnesses(deepcopy(architecture))
    assert all(edge.get("id") != "c15" for edge in repaired["connections"])

    gps_edges = [edge for edge in repaired["connections"] if "gps" in {edge.get("from"), edge.get("to")}]
    rx_edges = [edge for edge in repaired["connections"] if "rx" in {edge.get("from"), edge.get("to")}]
    assert all("fc" in {edge.get("from"), edge.get("to")} for edge in gps_edges if edge.get("protocol") == "uart")
    assert all("fc" in {edge.get("from"), edge.get("to")} for edge in rx_edges if edge.get("protocol") == "uart")

    gps_uart = [edge for edge in gps_edges if edge.get("protocol") == "uart"]
    rx_uart = [edge for edge in rx_edges if edge.get("protocol") == "uart"]
    assert len(gps_uart) == 2
    assert len(rx_uart) == 2
    assert {tuple(_edge_roles(edge, "gps")) for edge in gps_uart} == {("TX", "UART1_RX"), ("UART_RX", "UART1_TX")}
    assert {tuple(_edge_roles(edge, "rx")) for edge in rx_uart} == {("TX", "UART2_RX"), ("RX", "UART2_TX")}


def test_reference_constrained_driver_typed_motor_bank_gets_propeller_mechanical_coupling():
    architecture = {
        "synthesis_mode": "reference_constrained",
        "components": [
            {
                "id": "motor_bank",
                "label": "Four 2207 brushless motors",
                "type": "Driver",
                "role": "Propulsion motor bank with shaft outputs",
                "quantity": 4,
            },
            {
                "id": "props",
                "label": "5-inch tri-blade propeller set",
                "type": "Mechanical Load",
                "role": "Passive propeller load set",
                "quantity": 4,
            },
        ],
        "connections": [],
        "workflow_steps": [],
    }
    prepared = service.preprocess_architecture_for_validation(deepcopy(architecture))
    assert any(
        edge.get("wire_kind") == "mechanical"
        and {edge.get("from"), edge.get("to")} == {"motor_bank", "props"}
        for edge in prepared.get("connections", [])
    )


def test_recovery_buzzer_is_classified_from_live_supply_return_and_control_edges_even_when_pin_list_is_sparse():
    architecture = {
        "components": [
            {
                "id": "fc",
                "label": "STM32F405 flight controller",
                "type": "Controller",
                "pins": ["5V", "GND", "BUZ-"],
            },
            {
                "id": "buzzer",
                "label": "VIFLY Finder 2 lost-model buzzer",
                "type": "Actuator",
                "pins": [],
            },
        ],
        "connections": [
            {"id": "p", "from": "fc", "to": "buzzer", "from_pin": "5V", "to_pin": "5V", "wire_kind": "power", "label": "5V"},
            {"id": "g", "from": "fc", "to": "buzzer", "from_pin": "GND", "to_pin": "GND", "wire_kind": "power", "label": "GND"},
            {"id": "c", "from": "fc", "to": "buzzer", "from_pin": "BUZ-", "to_pin": "BUZ-", "wire_kind": "data", "label": "BUZZER_CONTROL"},
        ],
    }
    repaired = repair_unambiguous_peripheral_harnesses(deepcopy(architecture))
    buzzer = next(item for item in repaired["components"] if item["id"] == "buzzer")
    assert buzzer.get("self_contained_powered_module") is True
    assert buzzer.get("integrated_driver") is True


def test_topology_repair_guard_accepts_net_reduction_when_validator_refines_root_identities():
    before = {
        "architecture": {
            "components": [{"id": "source", "label": "Battery", "type": "Power Source"}, {"id": "fc"}],
            "connections": [{"id": "c1", "from": "source", "to": "fc"}],
        }
    }
    after = deepcopy(before)
    after["architecture"]["components"].append({"id": "gps", "label": "GPS receiver"})
    after["architecture"]["connections"].append({"id": "c2", "from": "fc", "to": "gps"})
    before_issues = [
        {"rule_id": "A", "root_cause_id": "root_a", "severity": "structural_blocker", "blocking": True},
        {"rule_id": "B", "root_cause_id": "root_b", "severity": "structural_blocker", "blocking": True},
        {"rule_id": "C", "root_cause_id": "root_c", "severity": "structural_blocker", "blocking": True},
        {"rule_id": "D", "root_cause_id": "root_d", "severity": "structural_blocker", "blocking": True},
    ]
    after_issues = [
        {"rule_id": "E", "root_cause_id": "root_e", "severity": "structural_blocker", "blocking": True},
        {"rule_id": "F", "root_cause_id": "root_f", "severity": "structural_blocker", "blocking": True},
        {"rule_id": "G", "root_cause_id": "root_g", "severity": "structural_blocker", "blocking": True},
    ]
    assessment = assess_repair_candidate(
        before, before_issues, after, after_issues,
        operation_count=1,
        repair_mode=TOPOLOGY_REPLACEMENT,
    )
    assert assessment.accepted is True
    assert assessment.reason == "topology_replacement_improved_candidate_score"
