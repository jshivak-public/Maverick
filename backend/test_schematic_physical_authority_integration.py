from __future__ import annotations

import pytest

pytest.importorskip("flask")

import schematic_generation
from schematic_compiler import compile_architecture_schematic


def _terminal(component_id: str, terminal_id: str, pin_number: str, pin_name: str, functions: list[str], direction: str) -> dict:
    return {
        "id": terminal_id,
        "component_id": component_id,
        "part_id": f"part:{component_id}",
        "terminal": pin_name,
        "physical_pin_number": pin_number,
        "pin_name": pin_name,
        "alternate_functions": functions,
        "electrical_type": "signal",
        "direction": direction,
        "status": "document_supported",
        "source": {"kind": "manufacturer_datasheet"},
        "evidence_ids": [f"evidence:{component_id}"],
        "exposed": True,
    }


def _selected(component_id: str) -> dict:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "Acme",
        "mpn": f"ACME-{component_id.upper()}",
        "selection_status": "document_supported",
        "hard_constraint_pass": True,
        "evidence_ids": [f"evidence:{component_id}"],
    }


def test_augment_does_not_mint_architecture_gpio18():
    component = {"id": "mcu", "pins": ["GPIO18"]}
    pins = schematic_generation._augment_component_pins_from_connections(component, ["GPIO18", "PA9"])
    assert pins == []


def test_compiler_refuses_physical_wiring_until_realization_is_ready():
    architecture = {
        "title": "Generic UART controller",
        "components": [
            {"id": "mcu", "type": "Microcontroller", "pins": ["PA9"]},
            {"id": "module", "type": "Module", "pins": ["RX1"]},
        ],
        "connections": [
            {"id": "uart_link", "from": "mcu", "to": "module", "from_pin": "PA9", "to_pin": "RX1", "protocol": "UART"}
        ],
        "electrical_design": {"parts_ready": True, "wiring_ready": False},
    }
    plan = compile_architecture_schematic(architecture)
    assert plan["generation_status"] == "partial"
    assert plan["nets"] == []
    assert plan["diagnostics"]["compiler_skipped_reason"] == "electrical_realization_not_wiring_ready"
    assert all(pin.get("label") != "PA9" for part in plan["parts"] for pin in part.get("pins", []))


def test_compiler_uses_realization_assignment_not_architecture_pin_text():
    mcu_terminal = _terminal("mcu", "terminal:mcu:gpio18", "12", "GPIO18", ["UART_TX", "GPIO18"], "output")
    module_terminal = _terminal("module", "terminal:module:rx", "J1-3", "RX", ["UART_RX"], "input")
    architecture = {
        "title": "Generic UART controller",
        "components": [
            {"id": "mcu", "type": "Microcontroller", "pins": ["PA9"]},
            {"id": "module", "type": "Module", "pins": ["RX1"]},
        ],
        "connections": [
            {"id": "uart_link", "from": "mcu", "to": "module", "from_pin": "PA9", "to_pin": "RX1", "protocol": "UART", "wire_kind": "data"}
        ],
        "electrical_design": {
            "electrical_design_revision_id": "electrical:1",
            "parts_ready": True,
            "wiring_ready": True,
            "terminal_resolution_status": "terminals_resolved",
            "selected_parts": [_selected("mcu"), _selected("module")],
            "physical_terminals": [mcu_terminal, module_terminal],
            "interface_intents": [
                {
                    "id": "intent:uart_link",
                    "architecture_interface_id": "uart_link",
                    "protocol": "UART",
                    "source": {
                        "component_id": "mcu",
                        "logical_role": "UART_TX",
                        "physical_terminal": "GPIO18",
                        "physical_terminal_id": "terminal:mcu:gpio18",
                        "physical_terminal_status": "document_supported",
                    },
                    "target": {
                        "component_id": "module",
                        "logical_role": "UART_RX",
                        "physical_terminal": "RX",
                        "physical_terminal_id": "terminal:module:rx",
                        "physical_terminal_status": "document_supported",
                    },
                }
            ],
        },
    }
    plan = compile_architecture_schematic(architecture)
    rendered_pins = {
        (endpoint["part_id"], endpoint["pin"])
        for net in plan["nets"]
        for endpoint in net.get("endpoints", [])
    }
    assert ("mcu", "GPIO18") in rendered_pins
    assert ("module", "RX") in rendered_pins
    assert all(pin != "PA9" for _, pin in rendered_pins)
    assert all(pin != "RX1" for _, pin in rendered_pins)
