"""Regressions for the July 11 architecture-generation stall in Maverick 50."""

from __future__ import annotations

from copy import deepcopy

from architecture import service
from architecture.model_contract import evaluate_model_contract, normalize_model_contract


def _contract():
    raw = {
        "contract_id": "integrated_multichannel_system",
        "scope_summary": "One distributor supplies four integrated drive channels.",
        "assumptions": [],
        "requirements": [
            {
                "id": "distribution",
                "description": "Distribute operating power.",
                "required": True,
                "minimum_quantity": 1,
                "acceptance_evidence": "One distribution function is represented.",
            },
            {
                "id": "drive",
                "description": "Provide four independent drive channels.",
                "required": True,
                "minimum_quantity": 4,
                "acceptance_evidence": "Four independently controllable drive channels are represented.",
            },
        ],
        "relationships": [
            {
                "id": "distribution_powers_drives",
                "description": "Distribution supplies every drive channel.",
                "required": True,
                "from_requirement_ids": ["distribution"],
                "to_requirement_ids": ["drive"],
                "minimum_count": 4,
                "directional": True,
                "allow_colocated": True,
                "acceptance_evidence": "All four integrated channels receive distributed power.",
            }
        ],
        "constraints": [],
        "verification_targets": [],
        "open_questions": [],
    }
    contract, errors = normalize_model_contract(raw)
    assert errors == []
    return contract


def test_integrated_four_channel_module_counts_functional_not_physical_quantity():
    architecture = {
        "components": [
            {
                "id": "integrated_drive",
                "label": "Four-channel integrated drive board",
                "type": "power_distribution_and_four_channel_esc",
                "quantity": 1,
                "capabilities": ["four independent brushless drive channels"],
                "interfaces": [
                    "battery input",
                    "drive channel 1",
                    "drive channel 2",
                    "drive channel 3",
                    "drive channel 4",
                ],
                "requirement_ids": ["distribution", "drive"],
            }
        ],
        "connections": [],
    }

    failures, metrics = evaluate_model_contract(architecture, _contract())

    assert failures == []
    assert metrics["covered_requirement_ids"] == ["distribution", "drive"]
    assert metrics["covered_relationship_ids"] == ["distribution_powers_drives"]


def test_issue_screening_does_not_delete_required_external_charger_from_candidate():
    result = service.normalize_architecture_response({
        "mode": "architecture",
        "message": "candidate",
        "questions": [],
        "architecture": {
            "title": "Battery system",
            "materials": [],
            "components": [
                {
                    "id": "battery",
                    "label": "Battery",
                    "type": "rechargeable_battery_pack",
                    "voltage": "12V",
                    "interfaces": ["positive", "negative"],
                    "pins": ["+", "-"],
                    "requirement_ids": ["energy"],
                },
                {
                    "id": "charger",
                    "label": "External balance charger",
                    "type": "balance_charger",
                    "interfaces": ["charge output"],
                    "pins": ["+", "-"],
                    "requirement_ids": ["charging"],
                },
            ],
            "connections": [
                {
                    "id": "charge",
                    "from": "charger",
                    "to": "battery",
                    "label": "charge positive and return",
                    "interface": "charge output to battery input",
                    "wire_kind": "power",
                    "from_pin": "+/-",
                    "to_pin": "+/-",
                    "relationship_ids": ["charger_to_energy"],
                }
            ],
            "workflow_steps": [],
        },
    })
    before = deepcopy(result)

    service.collect_architecture_issues_isolated(result, [])

    assert result == before
    assert any(item["id"] == "charger" for item in result["architecture"]["components"])


def test_generated_type_aliases_power_pair_and_crsf_uart_survive_production_engine():
    raw = {
        "mode": "architecture",
        "message": "candidate",
        "questions": [],
        "architecture": {
            "title": "Ground controller link",
            "materials": [],
            "components": [
                {
                    "id": "cells",
                    "label": "Controller battery cells",
                    "type": "rechargeable_cell_set",
                    "voltage": "7.4V",
                    "interfaces": ["battery contacts"],
                    "pins": ["cell_positive", "cell_negative"],
                },
                {
                    "id": "transmitter",
                    "label": "Handheld command transmitter",
                    "type": "radio_transmitter",
                    "voltage": "7.4V input",
                    "interfaces": ["battery contacts", "RF link"],
                    "pins": ["battery_contacts", "antenna"],
                },
                {
                    "id": "receiver",
                    "label": "Airborne command receiver",
                    "type": "radio_receiver",
                    "self_powered": True,
                    "interfaces": ["if_rx_crsf"],
                    "pins": ["TX", "RX"],
                },
                {
                    "id": "controller",
                    "label": "Flight controller",
                    "type": "flight_controller",
                    "self_powered": True,
                    "interfaces": ["if_fc_rx_uart"],
                    "pins": ["receiver_UART_TX", "receiver_UART_RX"],
                },
            ],
            "connections": [
                {
                    "id": "controller_power",
                    "from": "cells",
                    "to": "transmitter",
                    "label": "Controller battery supply",
                    "interface": "battery cells to battery contacts",
                    "wire_kind": "power",
                    "from_pin": "cell_positive/cell_negative",
                    "to_pin": "battery_contacts",
                },
                {
                    "id": "rx_to_fc",
                    "from": "receiver",
                    "to": "controller",
                    "label": "CRSF UART commands",
                    "interface": "if_rx_crsf to if_fc_rx_uart",
                    "wire_kind": "data",
                    "protocol": "CRSF UART",
                    "from_pin": "TX",
                    "to_pin": "receiver_UART_RX",
                },
                {
                    "id": "fc_to_rx",
                    "from": "controller",
                    "to": "receiver",
                    "label": "CRSF UART return conductor",
                    "interface": "if_fc_rx_uart to if_rx_crsf",
                    "wire_kind": "data",
                    "protocol": "CRSF UART",
                    "from_pin": "receiver_UART_TX",
                    "to_pin": "RX",
                },
            ],
            "workflow_steps": [],
        },
    }

    normalized = service.normalize_architecture_response(raw)
    kinds = {
        component["id"]: service.component_kind(component)
        for component in normalized["architecture"]["components"]
    }
    assert kinds == {
        "cells": "power_source",
        "transmitter": "communication",
        "receiver": "communication",
        "controller": "controller",
    }

    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    engine = service.run_production_electronic_engine(prepared)
    blocker_ids = {
        str(item.get("rule_id") or item.get("id") or "")
        for item in (engine.get("validation_report") or {}).get("structural_blockers", [])
    }

    assert "POWER.MISSING_POSITIVE" not in blocker_ids
    assert "POWER.MISSING_RETURN" not in blocker_ids
    assert "UART.MISSING_TX_RX" not in blocker_ids
