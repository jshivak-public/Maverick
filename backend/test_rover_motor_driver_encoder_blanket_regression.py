from __future__ import annotations

import json
from pathlib import Path

from architecture import service


FIXTURE = Path(__file__).parent / "fixtures" / "rover_7_blocker_raw.json"


def _architecture() -> dict:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def _issues(architecture: dict) -> set[tuple[str, str]]:
    return {
        (
            str(issue.get("rule_id") or issue.get("id") or ""),
            str(issue.get("subject_id") or ""),
        )
        for issue in architecture.get("structural_blockers") or []
    }


def test_exact_rover_generation_has_no_false_structural_blockers():
    architecture = _architecture()
    assert architecture["structural_blockers"] == []


def test_motor_driver_b_minus_edges_remain_real_returns():
    architecture = _architecture()
    connections = {edge["id"]: edge for edge in architecture["connections"]}

    for edge_id in ("c09", "c10"):
        edge = connections[edge_id]
        assert edge["classification"] == "ground"
        assert edge["power_conductors"] == ["return"]
        assert edge["to_pin"] == "B-"

    assert not (
        {
            ("POWER.MISSING_RETURN", "motor_driver_left"),
            ("POWER.MISSING_RETURN", "motor_driver_right"),
            ("DRIVER.MISSING_POWER", "motor_driver_left"),
            ("DRIVER.MISSING_POWER", "motor_driver_right"),
        }
        & _issues(architecture)
    )


def test_one_wire_motor_serial_inputs_are_explicit_simplex_control():
    architecture = _architecture()
    components = {component["id"]: component for component in architecture["components"]}
    connections = {edge["id"]: edge for edge in architecture["connections"]}

    for edge_id in ("c30", "c31", "c32"):
        edge = connections[edge_id]
        assert edge["protocol"] == "uart"
        assert edge["link_mode"] == "simplex_tx"
        assert edge["classification"] == "control"

    assert components["motor_driver_left"]["uart_mode"] == "simplex_rx"
    assert components["motor_driver_right"]["uart_mode"] == "simplex_rx"
    assert not any(rule == "UART.MISSING_TX_RX" for rule, _ in _issues(architecture))


def test_encoder_auxiliary_power_does_not_inherit_motor_winding_voltage():
    architecture = _architecture()
    components = {component["id"]: component for component in architecture["components"]}
    connections = {edge["id"]: edge for edge in architecture["connections"]}

    positive = connections["c35_positive"]
    return_edge = connections["c35_return"]
    target_interfaces = {
        interface["id"]: interface
        for interface in components["motors"].get("typed_interfaces") or []
    }

    assert positive["classification"] == "positive_power"
    assert return_edge["classification"] == "ground"
    encoder_supply = target_interfaces[positive["to_interface_id"]]
    assert encoder_supply["name"] == "Encoder electronics supply"
    assert encoder_supply["voltage_domain"]["min_v"] == 3.3
    assert encoder_supply["voltage_domain"]["max_v"] == 5.0
    assert not any(rule == "POWER.VOLTAGE_INCOMPATIBLE" for rule, _ in _issues(architecture))


def test_legacy_role_validator_sees_translated_controller_to_driver_path():
    architecture = _architecture()
    translator = next(
        component for component in architecture["components"]
        if component["id"] == "uart_level_shifter"
    )

    assert service.component_kind(translator) == "communication"
    assert service.validate_role_paths(architecture) == []


def test_low_side_estop_coil_loop_gets_one_real_common_return():
    architecture = _architecture()
    matching = [
        edge for edge in architecture["connections"]
        if "coil_common_return" in str(edge.get("id") or "")
    ]

    assert len(matching) == 1
    edge = matching[0]
    assert edge["from"] == "battery"
    assert edge["to"] == "estop"
    assert edge["classification"] == "ground"
    assert edge["power_conductors"] == ["return"]


def test_repaired_architecture_is_idempotent():
    import copy

    first = _architecture()
    second = service.run_production_electronic_engine(copy.deepcopy(first))

    assert second["structural_blockers"] == []
    assert len(second["connections"]) == len(first["connections"])
    assert len({edge["id"] for edge in second["connections"]}) == len(second["connections"])
