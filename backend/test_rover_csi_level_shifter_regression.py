from __future__ import annotations

import json
from pathlib import Path

from architecture import service


FIXTURE = Path(__file__).parent / "fixtures" / "rover_csi_level_shifter_regression_raw.json"


def _production_architecture() -> dict:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def test_exact_chat_conversion_has_no_routine_structural_blockers():
    architecture = _production_architecture()
    assert architecture.get("structural_blockers") == []


def test_host_provided_csi_ribbon_carries_camera_power_and_return():
    architecture = _production_architecture()
    connection = next(item for item in architecture["connections"] if item["id"] == "c11")

    assert connection["protocol"] == "csi"
    assert set(connection["power_conductors"]) == {"positive", "return"}
    assert connection["composite_power_transport"] == "csi_host_power"


def test_level_shifter_rails_and_common_returns_are_completed_from_existing_domains():
    architecture = _production_architecture()
    connections = architecture["connections"]

    for side in ("left", "right"):
        component_id = f"encoder_shifter_{side}"
        incoming = [item for item in connections if item.get("to") == component_id]
        by_target_pin = {
            str(item.get("to_pin") or ""): item
            for item in incoming
            if item.get("classification") in {"positive_power", "ground"}
        }

        assert by_target_pin["HV"]["from"] == "logic_buck"
        assert by_target_pin["HV"]["label"] == "5V_HV_SUPPLY"
        assert by_target_pin["LV"]["from"] == "stm32_f405"
        assert by_target_pin["LV"]["label"] == "3V3_LV_SUPPLY"
        assert by_target_pin["GND"]["from"] == "power_bus"
        assert by_target_pin["GND"]["classification"] == "ground"

    for connection_id in ("c51", "c52"):
        connection = next(item for item in connections if item["id"] == connection_id)
        assert connection["classification"] == "data"
        assert connection.get("power_conductors") == []


def test_external_wifi_operator_station_is_not_a_rover_power_consumer():
    architecture = _production_architecture()
    station = next(item for item in architecture["components"] if item["id"] == "operator_wifi")

    assert station["self_powered"] is True
    assert "external_interface" in set(station.get("capabilities") or [])
    assert station["power_requirements"]["requires_positive_supply"] is False
    assert station["power_requirements"]["requires_return"] is False
