from __future__ import annotations

from copy import deepcopy
import json

from flask import Flask

import schematic_generation as generation


def motor_architecture():
    esc_pins = ["VBAT", "GND", *[f"M{i}_A/B/C" for i in range(1, 5)], "S1-S4", "CUR", "TLM", "GND_SIGNAL"]
    components = [
        {"id": "battery", "label": "6S battery", "type": "Power Source", "layer": "power", "pins": ["VBAT", "GND"]},
        {"id": "esc", "label": "4-in-1 ESC", "type": "Driver", "layer": "actuator", "capabilities": ["motor_driver"], "pins": esc_pins},
        {"id": "fc", "label": "Flight controller", "type": "Controller", "layer": "compute", "pins": ["VBAT", "GND", "M1-M4", "CUR", "TLM"]},
        *[{"id": f"motor_{i}", "label": f"Motor {i}", "type": "Actuator", "layer": "actuator", "pins": ["A/B/C"]} for i in range(1, 5)],
    ]
    connections = [
        {"id": "battery_power", "from": "battery", "to": "esc", "from_pin": "VBAT", "to_pin": "VBAT", "kind": "resource"},
        {"id": "battery_return", "from": "battery", "to": "esc", "from_pin": "GND", "to_pin": "GND", "kind": "resource"},
        {"id": "motor_commands", "from": "fc", "to": "esc", "from_pin": "M1,M2,M3,M4", "to_pin": "S1,S2,S3,S4", "kind": "control"},
        *[{"id": f"motor_{i}_phases", "from": "esc", "to": f"motor_{i}", "from_pin": f"M{i}_A/B/C", "to_pin": "A/B/C", "kind": "resource", "net_class": "MOTOR_OUTPUT"} for i in range(1, 5)],
    ]
    return {"title": "6S quad", "components": components, "connections": connections}


def endpoint_only_plan():
    parts = [{"id": item, "source_component_ids": [item]} for item in ["battery", "esc", "fc", "motor_1", "motor_2", "motor_3", "motor_4"]]
    nets = [
        {"id": "vbat", "net_class": "BATTERY", "source_connection_ids": ["battery_power"], "endpoints": [{"part_id": "battery", "pin": "VBAT"}, {"part_id": "esc", "pin": "VBAT"}, {"part_id": "fc", "pin": "VBAT"}]},
        {"id": "gnd", "net_class": "GND", "source_connection_ids": ["battery_return"], "endpoints": [{"part_id": "battery", "pin": "GND"}, {"part_id": "esc", "pin": "GND"}, {"part_id": "fc", "pin": "GND"}]},
        {"id": "current", "net_class": "ANALOG", "endpoints": [{"part_id": "esc", "pin": "CUR"}, {"part_id": "fc", "pin": "CUR"}]},
        {"id": "telemetry", "net_class": "UART", "endpoints": [{"part_id": "esc", "pin": "TLM"}, {"part_id": "fc", "pin": "TLM"}]},
    ]
    for motor in range(1, 5):
        nets.append({"id": f"command_{motor}", "net_class": "CONTROL", "source_connection_ids": ["motor_commands"], "endpoints": [{"part_id": "fc", "pin": f"M{motor}"}, {"part_id": "esc", "pin": f"S{motor}"}]})
        for phase in "ABC":
            nets.append({"id": f"M{motor}_PHASE_{phase}", "net_class": "MOTOR_OUTPUT", "source_connection_ids": [f"motor_{motor}_phases"], "endpoints": [{"part_id": "esc", "pin": f"M{motor}_{phase}"}, {"part_id": f"motor_{motor}", "pin": phase}]})
    return {"generation_status": "complete", "parts": parts, "nets": nets, "architecture_change_proposals": []}


def production_replay_fixture():
    architecture = motor_architecture()
    extra_components = [
        {"id": "bulk_capacitor", "label": "ESC bulk capacitor", "type": "Capacitor", "layer": "power", "pins": ["VBAT", "GND"]},
        {"id": "camera", "label": "FPV camera", "type": "Sensor", "layer": "sensor", "pins": ["5V", "GND", "CVBS"]},
        {"id": "vtx", "label": "Video transmitter", "type": "Communication", "layer": "communication", "pins": ["5V", "GND", "VIDEO", "MMCX"]},
        {"id": "receiver", "label": "ELRS receiver", "type": "Communication", "layer": "communication", "pins": ["5V", "GND", "TX"]},
        {"id": "buzzer", "label": "Recovery buzzer", "type": "Actuator", "layer": "actuator", "pins": ["5V", "GND", "BUZ-"]},
        {"id": "vtx_antenna", "label": "VTX antenna", "type": "Communication", "layer": "communication", "pins": ["MMCX"]},
    ]
    architecture["components"].extend(extra_components)
    fc = next(component for component in architecture["components"] if component["id"] == "fc")
    fc["pins"].extend(["5V", "CAM", "VIDEO_OUT", "RX", "BUZ-"])
    plan = endpoint_only_plan()
    plan["parts"].extend({"id": component["id"], "source_component_ids": [component["id"]]} for component in extra_components)
    by_id = {net["id"]: net for net in plan["nets"]}
    by_id["vbat"]["endpoints"].append({"part_id": "bulk_capacitor", "pin": "VBAT"})
    by_id["gnd"]["endpoints"].extend({"part_id": part_id, "pin": "GND"} for part_id in ["bulk_capacitor", "camera", "vtx", "receiver", "buzzer"])
    plan["nets"].extend([
        {"id": "5V", "net_class": "REGULATED_POWER", "endpoints": [{"part_id": "fc", "pin": "5V"}, *[{"part_id": part_id, "pin": "5V"} for part_id in ["camera", "vtx", "receiver", "buzzer"]]]},
        {"id": "camera_video", "net_class": "ANALOG_VIDEO", "endpoints": [{"part_id": "camera", "pin": "CVBS"}, {"part_id": "fc", "pin": "CAM"}]},
        {"id": "vtx_video", "net_class": "ANALOG_VIDEO", "endpoints": [{"part_id": "fc", "pin": "VIDEO_OUT"}, {"part_id": "vtx", "pin": "VIDEO"}]},
        {"id": "receiver_control", "net_class": "UART", "endpoints": [{"part_id": "receiver", "pin": "TX"}, {"part_id": "fc", "pin": "RX"}]},
        {"id": "buzzer_control", "net_class": "CONTROL", "endpoints": [{"part_id": "fc", "pin": "BUZ-"}, {"part_id": "buzzer", "pin": "BUZ-"}]},
        {"id": "vtx_rf", "net_class": "RF", "endpoints": [{"part_id": "vtx", "pin": "MMCX"}, {"part_id": "vtx_antenna", "pin": "MMCX"}]},
    ])
    return architecture, plan


def test_canonical_bundle_expansion_never_uses_ordinal_labels():
    assert generation._expand_explicit_pin_bundle("M1_A/B/C") == ["M1_A", "M1_B", "M1_C"]
    all_phases = [pin for motor in range(1, 5) for pin in generation._expand_explicit_pin_bundle(f"M{motor}_A/B/C")]
    assert len(set(all_phases)) == 12
    assert not ({"4", "5", "7", "8", "10", "11", "13", "14"} & set(all_phases))


def test_command_bundles_zip_and_endpoint_only_plan_recovers_all_paths():
    architecture = motor_architecture()
    assert list(zip(generation._expand_explicit_pin_bundle("M1,M2,M3,M4"), generation._expand_explicit_pin_bundle("S1,S2,S3,S4"))) == [("M1", "S1"), ("M2", "S2"), ("M3", "S3"), ("M4", "S4")]
    plan = generation.normalize_schematic_plan(endpoint_only_plan(), architecture)
    assert plan["diagnostics"]["dropped_endpoints"] == []
    assert plan["diagnostics"]["dropped_nets"] == []
    assert len([net for net in plan["nets"] if net["net_class"] == "MOTOR_OUTPUT"]) == 12
    assert len([net for net in plan["nets"] if net["net_class"] == "CONTROL"]) == 4
    assert not any(issue["code"] == "DRIVER_LOAD_PATH_MISSING" for issue in generation._semantic_plan_issues(plan))
    esc = next(part for part in plan["parts"] if part["id"] == "esc")
    phase_numbers = {pin["number"] for pin in esc["pins"] if pin["label"].startswith("M") and pin["label"][-1:] in "ABC"}
    assert phase_numbers == {f"M{motor}_{phase}" for motor in range(1, 5) for phase in "ABC"}


def test_motor_phases_do_not_require_motor_ground_and_complete_candidate_wins():
    architecture = motor_architecture()
    complete = generation.normalize_schematic_plan(endpoint_only_plan(), architecture)
    corrupted_raw = deepcopy(endpoint_only_plan())
    for net in corrupted_raw["nets"]:
        for endpoint in net["endpoints"]:
            if endpoint["part_id"] == "esc" and endpoint["pin"] in {"M1_B", "M1_C"}:
                endpoint["pin"] = "4" if endpoint["pin"] == "M1_B" else "5"
    corrupted = generation.normalize_schematic_plan(corrupted_raw, architecture)
    complete_issues = generation._repair_plan_issues(complete)
    corrupted_issues = generation._repair_plan_issues(corrupted)
    assert generation._plan_score(complete, complete_issues) > generation._plan_score(corrupted, corrupted_issues)
    assert not any(issue["code"] in {"POWER_INPUT_UNCONNECTED", "RETURN_INPUT_UNCONNECTED", "DRIVER_LOAD_PATH_MISSING"} and issue.get("part_id", "").startswith("motor_") for issue in complete_issues)


def test_real_generation_endpoint_replays_complete_13_part_candidate_without_repair(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_GENERATION_MODE", "legacy_ai")
    architecture, raw_plan = production_replay_fixture()
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["purpose"])
        return deepcopy(raw_plan)

    monkeypatch.setattr(generation, "call_llm_json", fake_call)
    monkeypatch.setattr(generation, "architecture_blockers_for_schematic", lambda _architecture: [])
    app = Flask(__name__)
    app.register_blueprint(generation.schematic_generation_bp, url_prefix="/api")
    response = app.test_client().post("/api/schematic/generate/stream", json={"architecture": architecture, "user_request": "Generate the logged 6S FPV drone schematic."})
    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    final = next(packet["data"] for packet in packets if packet.get("type") == "final")
    plan = final["schematic_plan"]
    assert calls == ["schematic_generation"]
    assert final["status"] == "complete"
    assert final["blockers"] == []
    assert final["architecture_change_proposals"] == []
    assert len(plan["parts"]) == 13
    assert len([net for net in plan["nets"] if net["net_class"] == "MOTOR_OUTPUT"]) == 12
    assert len([net for net in plan["nets"] if net["net_class"] == "CONTROL" and net["id"].startswith("command_")]) == 4
    assert not any(item.get("reason") == "numeric_ordinal_is_not_a_canonical_pin_label" for item in plan["diagnostics"]["rejected_model_pin_evidence"])
