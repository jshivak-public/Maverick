from __future__ import annotations

import json
from pathlib import Path

from architecture import service


FIXTURE = Path(__file__).parent / "fixtures" / "rover_blocker_regression_raw.json"


def _production_architecture() -> dict:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def test_generated_rover_routine_wiring_omissions_are_repaired_before_audit():
    architecture = _production_architecture()
    blockers = {
        (str(item.get("rule_id") or item.get("id") or ""), str(item.get("subject_id") or ""))
        for item in architecture.get("structural_blockers") or []
    }

    false_blocker_subjects = {
        "camera_module",
        "front_lidar",
        "left_lidar",
        "right_lidar",
        "rc_receiver_component",
        "safety_relay_component",
    }
    assert not {
        (rule_id, subject_id)
        for rule_id, subject_id in blockers
        if rule_id in {
            "POWER.MISSING_POSITIVE",
            "POWER.MISSING_RETURN",
            "DRIVER.MISSING_POWER",
            "UART.MISSING_TX_RX",
        }
        and subject_id in false_blocker_subjects
    }
    assert len(architecture.get("structural_blockers") or []) == 0


def test_generated_power_edges_use_power_interfaces_not_uart_or_i2c_interfaces():
    architecture = _production_architecture()
    components = {item["id"]: item for item in architecture["components"]}
    interfaces = {
        component_id: {
            interface["id"]: interface
            for interface in component.get("typed_interfaces") or []
        }
        for component_id, component in components.items()
    }

    for connection_id in {"c07", "c08", "c09", "c10", "c11", "c12", "c13", "c14", "c15", "c16"}:
        connection = next(item for item in architecture["connections"] if item["id"] == connection_id)
        source_interface = interfaces[connection["from"]][connection["from_interface_id"]]
        target_interface = interfaces[connection["to"]][connection["to_interface_id"]]
        assert source_interface["interface_kind"] in {"power_source", "power_input", "ground"}
        assert target_interface["interface_kind"] in {"power_source", "power_input", "ground"}
        assert target_interface.get("protocol") not in {"uart", "i2c"}


def test_csi_camera_link_carries_host_power_and_return():
    architecture = _production_architecture()
    camera_link = next(item for item in architecture["connections"] if item["id"] == "c19")
    assert camera_link["protocol"] == "csi"
    assert set(camera_link["power_conductors"]) == {"positive", "return"}


def test_positive_only_module_supplies_receive_deterministic_ground_companions():
    architecture = _production_architecture()
    return_targets = {
        item["to"]
        for item in architecture["connections"]
        if item.get("classification") == "ground"
        and item.get("from") == "logic_buck_component"
    }
    assert {
        "front_lidar",
        "left_lidar",
        "right_lidar",
        "rc_receiver_component",
    }.issubset(return_targets)
    assert any(
        item.get("rule") == "REPAIR.MISSING_COMPANION_RETURN"
        for item in architecture.get("repair_log") or []
    )


def test_safety_relay_gets_dedicated_upstream_supply_without_becoming_load_driver():
    architecture = _production_architecture()
    relay = next(item for item in architecture["components"] if item["id"] == "safety_relay_component")
    assert "driver" not in set(relay.get("capabilities") or [])
    assert "safety_control" in set(relay.get("capabilities") or [])

    relay_edges = [
        item for item in architecture["connections"]
        if item.get("to") == "safety_relay_component"
    ]
    assert any(
        item.get("from") == "main_fuse_component"
        and item.get("classification") == "positive_power"
        for item in relay_edges
    )
    assert any(
        item.get("from") == "battery"
        and item.get("classification") == "ground"
        for item in relay_edges
    )
    supply = next(
        item for item in relay_edges
        if item.get("from") == "main_fuse_component"
        and item.get("classification") == "positive_power"
    )
    assert supply["to_interface_id"] == "safety_relay_component_positive_in"


def test_manual_override_receiver_link_is_explicitly_simplex_not_false_full_duplex():
    architecture = _production_architecture()
    receiver_link = next(item for item in architecture["connections"] if item["id"] == "c25")
    assert receiver_link["link_mode"] == "simplex_tx"
    receiver = next(item for item in architecture["components"] if item["id"] == "rc_receiver_component")
    assert receiver["uart_mode"] == "simplex_tx"
