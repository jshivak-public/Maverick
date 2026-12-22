from __future__ import annotations

import json
from pathlib import Path

from architecture import service
from domain.system_model import migrate_architecture_to_system_model


FIXTURE = Path(__file__).parent / "fixtures" / "rover_chat_convert_regression_raw.json"


def _converted_architecture() -> dict:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    normalized = service.normalize_architecture_response(raw)
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def test_chat_conversion_repairs_false_power_blockers_and_keeps_mechanics_out_of_electrical_graph():
    architecture = _converted_architecture()

    assert architecture.get("structural_blockers") == []
    camera_link = next(item for item in architecture["connections"] if item["id"] == "c37")
    assert camera_link["protocol"] == "csi"
    assert set(camera_link.get("power_conductors") or []) == {"positive", "return"}

    mosfet = next(item for item in architecture["components"] if item["id"] == "relay_mosfet_switch")
    assert "switching_element" in set(mosfet.get("capabilities") or [])
    assert "driver" not in set(mosfet.get("capabilities") or [])
    assert "requires_positive_supply" not in set(mosfet.get("capabilities") or [])

    operator_station = next(item for item in architecture["components"] if item["id"] == "operator_wifi")
    assert {"external_interface", "self_powered"}.issubset(set(operator_station.get("capabilities") or []))

    for connection_id in {"c53", "c54", "c55", "c56"}:
        connection = next(item for item in architecture["connections"] if item["id"] == connection_id)
        assert connection["classification"] == "mechanical"
        assert connection["wire_kind"] == "mechanical"


def test_chat_conversion_builds_detailed_mechanical_and_software_cards():
    architecture = _converted_architecture()
    model, diagnostics = migrate_architecture_to_system_model(architecture)

    assert diagnostics["validation"]["valid"] is True
    mechanical = [item for item in model["subsystems"] if item.get("domain") == "mechanical"]
    software = [item for item in model["subsystems"] if item.get("domain") == "software"]
    assert len(mechanical) >= 4
    assert len(software) >= 4
    assert {"mechanical_chassis_payload", "mechanical_drivetrain_mounting", "mechanical_sensor_mounting"}.issubset({item["id"] for item in mechanical})
    assert {"software_motion_control", "software_route_localization", "software_safety_supervision", "software_communications_service"}.issubset({item["id"] for item in software})
    assert all(not str(item.get("purpose") or "").lower().startswith("implement programmable behavior") for item in software)

    component_ids = {item["id"] for item in model["components"]}
    assert not component_ids.intersection({item["id"] for item in model["subsystems"]})
    assert len(model["software_elements"]) >= 4
    assert all(item.get("execution_target") for item in model["software_elements"])
    assert all(len(str(item.get("responsibility") or "")) > 80 for item in model["software_elements"])
