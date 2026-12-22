from __future__ import annotations

from architecture import service
from architecture.quality_gate import evaluate_candidate_quality


def _candidate() -> dict:
    return {
        "mode": "architecture",
        "message": "mixed-compute indoor robot",
        "questions": [],
        "architecture": {
            "title": "Linux SBC plus real-time MCU robot",
            "summary": "Battery-powered robot with a compute buck and dual-channel E-stop.",
            "materials": [],
            "components": [
                {
                    "id": "battery_pack",
                    "label": "12 V LiFePO4 battery",
                    "type": "Battery Pack",
                    "voltage": "12.8 V nominal",
                    "pins": ["BAT+", "BAT-"],
                    "interfaces": ["BAT+", "BAT-"],
                },
                {
                    "id": "compute_buck",
                    "label": "5V compute buck",
                    "type": "DC-DC buck converter",
                    "voltage": "9-18 V input, 5 V output",
                    "pins": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
                    "interfaces": ["VIN+", "VIN-", "VOUT+", "VOUT-"],
                },
                {
                    "id": "sbc",
                    "label": "Linux SBC",
                    "type": "Computer",
                    "voltage": "5 V input",
                    "pins": ["5V", "GND"],
                    "interfaces": ["5V", "GND"],
                },
                {
                    "id": "safety_mcu",
                    "label": "Real-time safety MCU",
                    "type": "Controller",
                    "voltage": "5 V input",
                    "pins": ["5V", "GND", "ESTOP_A", "ESTOP_B"],
                    "interfaces": ["5V", "GND", "ESTOP_A", "ESTOP_B"],
                },
                {
                    "id": "estop",
                    "label": "SCHNEIDER ELECTRIC XB5AS8442 22mm Emergency Stop Pushbutton 2NC",
                    "type": "Passive",
                    "role": "Dual-channel emergency stop",
                    "pins": ["21", "22", "31", "32", "COM"],
                    "interfaces": ["Channel 1", "Channel 2", "COM"],
                },
            ],
            "connections": [
                {
                    "id": "battery_to_buck",
                    "from": "battery_pack",
                    "to": "compute_buck",
                    "from_pin": "BAT+",
                    "to_pin": "VIN+",
                    "label": "COMPUTE_INPUT_SUPPLY",
                    "interface": "DC input positive",
                    "classification": "positive_power",
                    "power_conductors": ["positive"],
                },
                {
                    "id": "buck_to_sbc",
                    "from": "compute_buck",
                    "to": "sbc",
                    "from_pin": "VOUT+",
                    "to_pin": "5V",
                    "label": "5V_COMPUTE",
                    "classification": "positive_power",
                    "power_conductors": ["positive"],
                },
                {
                    "id": "buck_to_mcu",
                    "from": "compute_buck",
                    "to": "safety_mcu",
                    "from_pin": "VOUT+",
                    "to_pin": "5V",
                    "label": "5V_SAFETY",
                    "classification": "positive_power",
                    "power_conductors": ["positive"],
                },
                {
                    "id": "c18",
                    "from": "estop",
                    "to": "safety_mcu",
                    "from_pin": "21-22",
                    "to_pin": "ESTOP_A",
                    "label": "ESTOP_CHANNEL_A",
                    "interface": "safety input channel",
                    "classification": "control",
                    "wire_kind": "data",
                },
                {
                    "id": "c19",
                    "from": "estop",
                    "to": "safety_mcu",
                    "from_pin": "31-32",
                    "to_pin": "ESTOP_B",
                    "label": "ESTOP_CHANNEL_B",
                    "interface": "safety input channel",
                    "classification": "control",
                    "wire_kind": "data",
                },
                {
                    "id": "estop_com_to_mcu_reference",
                    "from": "estop",
                    "to": "safety_mcu",
                    "from_pin": "COM",
                    "to_pin": "GND",
                    "label": "CONTACT_RETURN",
                    "interface": "common reference",
                    "classification": "ground",
                    "power_conductors": ["return"],
                },
            ],
            "workflow_steps": [],
        },
    }


def _production() -> dict:
    normalized = service.normalize_architecture_response(_candidate())
    prepared = service.preprocess_architecture_for_validation(normalized["architecture"])
    return service.run_production_electronic_engine(prepared)


def test_compute_buck_input_return_closes_to_unique_battery_reference():
    architecture = _production()
    blockers = {(item.get("rule_id"), item.get("subject_id")) for item in architecture.get("structural_blockers") or []}
    assert ("POWER.MISSING_RETURN", "compute_buck") not in blockers
    assert any(
        edge.get("to") == "compute_buck"
        and edge.get("classification") == "ground"
        and edge.get("from") == "battery_pack"
        for edge in architecture.get("connections") or []
    )


def test_explicit_2nc_identity_binds_existing_signal_edges_as_switched_contacts():
    architecture = _production()
    blockers = {(item.get("rule_id"), item.get("subject_id")) for item in architecture.get("structural_blockers") or []}
    assert ("CONTACT.MISSING_REFERENCE", "estop") not in blockers
    edges = {edge.get("id"): edge for edge in architecture.get("connections") or []}
    assert str(edges["c18"].get("source_pin") or edges["c18"].get("from_pin")).endswith("NC")
    assert str(edges["c19"].get("source_pin") or edges["c19"].get("from_pin")).endswith("NC")
    assert edges["c18"].get("signal_role") == "NC"
    assert edges["c19"].get("signal_role") == "NC"


def test_multidisciplinary_power_domains_do_not_keep_false_source_or_return_blockers():
    architecture = _production()
    quality = evaluate_candidate_quality(
        {"architecture": architecture, **{key: architecture.get(key) for key in ()}},
        user_prompt="Design a battery-powered indoor robot with a 5 V compute buck and a dual-channel 2NC E-stop.",
    )
    severe = {
        str(item.get("failure_type") or item.get("rule_id") or item.get("id") or "")
        for item in quality.get("multidisciplinary_issues") or []
        if str(item.get("severity") or "").lower() in {"blocker", "critical"}
    }
    assert "POWER.DOMAIN_SOURCE_MISSING" not in severe
    assert "POWER.DOMAIN_RETURN_MISSING" not in severe
