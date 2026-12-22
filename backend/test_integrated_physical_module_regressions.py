"""Regressions for integrated physical modules and internal functional blocks."""

from architecture import service
from architecture.electronic_model import normalize_electronic_architecture
from architecture.electronic_rules import validate_electronic_architecture


def _rule_ids(issues):
    return {str(issue.get("rule_id") or issue.get("id") or "") for issue in issues}


def test_integrated_receiver_and_driver_do_not_require_fictional_external_links():
    architecture = {
        "materials": [
            {
                "id": "aio",
                "name": "Integrated control board",
                "category": "Controller",
                "quantity": 1,
                "exact_part": "Integrated control board with onboard receiver and driver",
            },
            {
                "id": "battery_part",
                "name": "Battery",
                "category": "Power Source",
                "quantity": 1,
                "exact_part": "1-cell battery pack",
            },
            {
                "id": "motor_part",
                "name": "Motor",
                "category": "Actuator",
                "quantity": 1,
                "exact_part": "Three-phase motor",
            },
        ],
        "components": [
            {
                "id": "controller",
                "label": "Main controller",
                "type": "Controller",
                "part_id": "aio",
                "role": "Main logic on an all-in-one control board",
                "pins": ["BAT+", "GND", "MOTOR_CMD"],
            },
            {
                "id": "receiver",
                "label": "Onboard radio receiver",
                "type": "Communication",
                "part_id": "aio",
                "role": "Integrated receiver powered internally on the same PCB",
                "pins": ["Internal serial link"],
            },
            {
                "id": "driver",
                "label": "Integrated motor driver",
                "type": "Driver",
                "part_id": "aio",
                "role": "Integrated driver powered by internal copper planes",
                "pins": ["Internal command", "A", "B", "C"],
            },
            {
                "id": "battery",
                "label": "Battery pack",
                "type": "Power Source",
                "part_id": "battery_part",
                "pins": ["+", "-"],
            },
            {
                "id": "motor",
                "label": "Motor",
                "type": "Actuator",
                "part_id": "motor_part",
                "pins": ["A", "B", "C"],
            },
        ],
        "connections": [
            {
                "id": "battery_positive",
                "from": "battery",
                "to": "controller",
                "from_pin": "+",
                "to_pin": "BAT+",
                "wire_kind": "power",
                "label": "VBAT",
            },
            {
                "id": "battery_return",
                "from": "battery",
                "to": "controller",
                "from_pin": "-",
                "to_pin": "GND",
                "wire_kind": "power",
                "label": "GND",
            },
            {
                "id": "receiver_internal",
                "from": "receiver",
                "to": "controller",
                "from_pin": "Internal serial link",
                "to_pin": "Internal receiver link",
                "wire_kind": "data",
                "interface": "internal serial link on same PCB",
            },
            {
                "id": "driver_internal",
                "from": "controller",
                "to": "driver",
                "from_pin": "MOTOR_CMD",
                "to_pin": "Internal command",
                "wire_kind": "signal",
                "interface": "internal digital motor commands",
            },
            {
                "id": "driver_to_motor",
                "from": "driver",
                "to": "motor",
                "from_pin": "A, B, C",
                "to_pin": "A, B, C",
                "wire_kind": "power",
                "interface": "three-phase output",
            },
        ],
    }

    normalized_response = service.normalize_architecture_response({
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": architecture,
    })
    normalized_architecture = normalized_response["architecture"]
    by_id = {component["id"]: component for component in normalized_architecture["components"]}
    assert by_id["receiver"]["internal_subcomponent"] is True
    assert by_id["driver"]["internal_subcomponent"] is True
    assert by_id["receiver"]["host_component_id"] == "controller"
    assert by_id["driver"]["host_component_id"] == "controller"

    internal_edges = {
        connection["id"]: connection
        for connection in normalized_architecture["connections"]
        if connection["id"] in {"receiver_internal", "driver_internal"}
    }
    assert all(connection["connection_scope"] == "internal" for connection in internal_edges.values())
    assert all(connection["render_in_schematic"] is False for connection in internal_edges.values())

    electronic = normalize_electronic_architecture(normalized_architecture)
    rule_ids = _rule_ids(validate_electronic_architecture(electronic))
    assert "POWER.MISSING_POSITIVE" not in rule_ids
    assert "POWER.MISSING_RETURN" not in rule_ids
    assert "UART.MISSING_TX_RX" not in rule_ids


def test_normalization_preserves_explicit_integrated_contract_fields():
    normalized = service.normalize_component(
        {
            "id": "radio",
            "label": "Embedded radio",
            "type": "Communication",
            "part_id": "board",
            "physical_part_id": "board",
            "host_component_id": "controller",
            "internal_subcomponent": True,
            "embedded": True,
            "onboard": True,
            "internal_powered": True,
        },
        0,
        {},
    )
    assert normalized["physical_part_id"] == "board"
    assert normalized["host_component_id"] == "controller"
    assert normalized["internal_subcomponent"] is True
    assert normalized["embedded"] is True
    assert normalized["onboard"] is True
    assert normalized["internal_powered"] is True
