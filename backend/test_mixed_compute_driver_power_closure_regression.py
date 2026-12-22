from __future__ import annotations

from architecture import service


def _raw_candidate() -> dict:
    motor_part = "Pololu 37D metal gearmotor 12V 50:1 with 64 CPR encoder"
    return {
        "mode": "architecture",
        "message": "mixed compute robot",
        "questions": [],
        "architecture": {
            "title": "Linux SBC plus real-time MCU four-motor robot",
            "summary": "Raspberry Pi perception with MCU motor safety control.",
            "materials": [
                {
                    "id": "battery_pack",
                    "name": "12 V LiFePO4 battery",
                    "exact_part": "12 V LiFePO4 battery pack",
                    "category": "Power Source",
                    "quantity": 1,
                    "required": True,
                    "selected_status": "selected",
                },
                {
                    "id": "drive_motor_part",
                    "name": motor_part,
                    "exact_part": motor_part,
                    "category": "Actuator",
                    "quantity": 4,
                    "required": True,
                    "selected_status": "selected",
                },
            ],
            "components": [
                {
                    "id": "battery_pack",
                    "part_id": "battery_pack",
                    "label": "12 V LiFePO4 battery",
                    "type": "Power Source",
                    "voltage": "12 V",
                    "pins": ["BAT+", "BAT-"],
                    "interfaces": ["12 V output", "return"],
                },
                {
                    "id": "raspberry_pi",
                    "label": "Raspberry Pi 5",
                    "type": "Computer",
                    "voltage": "5 V",
                    "pins": ["5V", "GND", "USB3"],
                    "interfaces": ["5 V accessory output", "Ground", "USB 3 host"],
                },
                {
                    "id": "pi_active_cooler",
                    "label": "Raspberry Pi Active Cooler",
                    "type": "Other",
                    "voltage": "5 V fan",
                    "pins": ["5V", "GND", "PWM"],
                    "interfaces": ["Fan power", "Ground", "PWM"],
                },
                {
                    "id": "safety_mcu",
                    "label": "Real-time safety MCU",
                    "type": "Controller",
                    "voltage": "5 V",
                    "pins": ["5V", "GND", "PWM_A", "PWM_B"],
                    "interfaces": ["5 V input", "Ground", "Motor control"],
                },
                {
                    "id": "driver_a",
                    "label": "Motor driver A",
                    "type": "Driver",
                    "voltage": "12 V motor supply",
                    "pins": ["VIN", "GND", "ENABLE", "M1A", "M1B", "M2A", "M2B"],
                    "interfaces": ["Source input", "Ground reference", "Control input", "Load output"],
                },
                {
                    "id": "driver_b",
                    "label": "Motor driver B",
                    "type": "Driver",
                    "voltage": "12 V motor supply",
                    "pins": ["VIN", "GND", "ENABLE", "M1A", "M1B", "M2A", "M2B"],
                    "interfaces": ["Source input", "Ground reference", "Control input", "Load output"],
                },
                {
                    "id": "motor_estop",
                    "label": "Motor emergency stop",
                    "type": "Passive",
                    "pins": ["NC", "COM"],
                    "interfaces": ["NC", "COM"],
                },
                *[
                    {
                        "id": component_id,
                        "part_id": "drive_motor_part",
                        "label": motor_part,
                        "type": "Actuator",
                        "voltage": "12 V via H-bridge",
                        "quantity": 1,
                        "pins": ["M+", "M-"],
                        "interfaces": ["Brushed motor winding"],
                    }
                    for component_id in ("motor_fl", "motor_fr", "motor_rl", "motor_rr")
                ],
            ],
            "connections": [
                {
                    "id": "c4",
                    "from": "motor_estop",
                    "to": "driver_a",
                    "from_pin": "NC",
                    "to_pin": "ENABLE",
                    "label": "MOTOR_ENABLE_INTERLOCK",
                    "interface": "dry contact safety inhibit",
                    "wire_kind": "data",
                    "classification": "control",
                },
                {
                    "id": "c21",
                    "from": "driver_a",
                    "to": "motor_fl",
                    "from_pin": "M1A,M1B",
                    "to_pin": "M+,M-",
                    "label": "MOTOR_FL",
                    "interface": "H-bridge output",
                    "wire_kind": "power",
                    "classification": "resource",
                },
                {
                    "id": "c22",
                    "from": "driver_a",
                    "to": "motor_fr",
                    "from_pin": "M2A,M2B",
                    "to_pin": "M+,M-",
                    "label": "MOTOR_FR",
                    "interface": "H-bridge output",
                    "wire_kind": "power",
                    "classification": "resource",
                },
                {
                    "id": "c23",
                    "from": "driver_b",
                    "to": "motor_rl",
                    "from_pin": "M1A,M1B",
                    "to_pin": "M+,M-",
                    "label": "MOTOR_RL",
                    "interface": "H-bridge output",
                    "wire_kind": "power",
                    "classification": "resource",
                },
                {
                    "id": "c24",
                    "from": "driver_b",
                    "to": "motor_rr",
                    "from_pin": "M2A,M2B",
                    "to_pin": "M+,M-",
                    "label": "MOTOR_RR",
                    "interface": "H-bridge output",
                    "wire_kind": "power",
                    "classification": "resource",
                },
            ],
            "workflow_steps": [],
            "validation_requirements": [
                {"id": "verify_driver_current", "requirement": "Verify driver current and thermal ratings.", "status": "needs_verification"}
            ],
        },
    }


def _production() -> dict:
    normalized = service.normalize_architecture_response(_raw_candidate())
    # Simulate a preliminary normalization snapshot left by a previous pass.
    normalized["architecture"]["_dropped_connections"] = [
        {"id": "c22", "from": "driver_a", "to": "motor_fr"}
    ]
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def _blocker_pairs(architecture: dict) -> set[tuple[str, str]]:
    return {
        (
            str(item.get("rule_id") or item.get("id") or ""),
            str(item.get("subject_id") or ""),
        )
        for item in architecture.get("structural_blockers") or []
    }


def test_existing_source_closes_both_motor_driver_power_and_return_contracts():
    architecture = _production()
    blockers = _blocker_pairs(architecture)
    forbidden = {
        ("POWER.MISSING_POSITIVE", "driver_a"),
        ("POWER.MISSING_RETURN", "driver_a"),
        ("DRIVER.MISSING_POWER", "driver_a"),
        ("POWER.MISSING_POSITIVE", "driver_b"),
        ("POWER.MISSING_RETURN", "driver_b"),
        ("DRIVER.MISSING_POWER", "driver_b"),
    }
    assert not (blockers & forbidden)

    edges = architecture.get("connections") or []
    for driver_id in ("driver_a", "driver_b"):
        incident = [edge for edge in edges if driver_id in {edge.get("from"), edge.get("to")}]
        assert any(edge.get("classification") == "positive_power" and edge.get("to") == driver_id for edge in incident)
        assert any(edge.get("classification") == "ground" and driver_id in {edge.get("from"), edge.get("to")} for edge in incident)


def test_driver_enable_dry_contact_gets_reference_without_fake_supply():
    architecture = _production()
    assert ("CONTACT.MISSING_REFERENCE", "motor_estop") not in _blocker_pairs(architecture)
    incident = [
        edge for edge in architecture.get("connections") or []
        if "motor_estop" in {edge.get("from"), edge.get("to")}
    ]
    assert any(edge.get("classification") == "control" for edge in incident)
    assert any(edge.get("classification") == "ground" for edge in incident)
    assert not any(
        edge.get("classification") == "positive_power" and edge.get("to") == "motor_estop"
        for edge in incident
    )


def test_active_compute_cooler_is_bound_to_its_host_power_header():
    architecture = _production()
    assert not any(
        item.get("subject_id") == "pi_active_cooler"
        for item in architecture.get("structural_blockers") or []
    )
    assert not any(
        "Raspberry Pi Active Cooler" in str(item)
        for item in service.validate_architecture(architecture)
    )
    cooler = next(item for item in architecture["components"] if item["id"] == "pi_active_cooler")
    assert cooler.get("host_component_id") == "raspberry_pi"
    assert any(
        edge.get("to") == "pi_active_cooler" and edge.get("classification") == "positive_power"
        for edge in architecture.get("connections") or []
    )
    assert any(
        "pi_active_cooler" in {edge.get("from"), edge.get("to")} and edge.get("classification") == "ground"
        for edge in architecture.get("connections") or []
    )


def test_stale_dropped_edges_and_repeated_exact_part_labels_are_not_false_blockers():
    architecture = _production()
    assert architecture.get("_dropped_connections") == []
    legacy = service.validate_architecture(architecture)
    assert not any("dropped during normalization" in str(item) for item in legacy)
    assert not any("Duplicate visual component label" in str(item) for item in legacy)
