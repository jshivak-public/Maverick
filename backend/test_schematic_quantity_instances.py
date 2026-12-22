from __future__ import annotations

from copy import deepcopy
import json

from flask import Flask

import schematic_generation as generation


def aggregate_motor_architecture():
    return {
        "title": "6S aggregate motor replay",
        "materials": [
            {"id": "esc_material", "name": "55A 4-in-1 ESC", "quantity": 1},
            {"id": "motor_material", "name": "2207 motor", "quantity": 4},
        ],
        "components": [
            {
                "id": "esc_4in1",
                "label": "55A 4-in-1 ESC",
                "type": "Driver",
                "layer": "actuator",
                "part_id": "esc_material",
                "capabilities": ["motor_driver"],
                "pins": [f"M{i} U/V/W" for i in range(1, 5)],
            },
            {
                "id": "motor_set_live",
                "label": "Four 2207 Motors",
                "type": "Actuator",
                "layer": "actuator",
                "part_id": "motor_material",
                "quantity": 4,
                "pins": [f"M{i} U/V/W" for i in range(1, 5)],
            },
        ],
        "connections": [
            {
                "id": "c08_esc_motors",
                "from": "esc_4in1",
                "to": "motor_set_live",
                "from_pin": "M1-M4 U/V/W",
                "to_pin": "M1-M4 U/V/W",
                "kind": "resource",
            }
        ],
    }


def raw_motor_plan(alias_style="canonical", include_nets=True):
    if alias_style == "canonical":
        aliases = [f"motor_set_live_{index}" for index in range(1, 5)]
    elif alias_style == "model":
        aliases = [f"motor_m{index}" for index in range(1, 5)]
    elif alias_style == "aggregate":
        aliases = ["motor_set_live"]
    else:
        raise ValueError(alias_style)

    parts = [{"id": "esc_4in1", "source_component_ids": ["esc_4in1"]}]
    parts.extend({"id": alias, "source_component_ids": ["motor_set_live"]} for alias in aliases)
    nets = []
    if include_nets:
        for index in range(1, 5):
            target = aliases[index - 1] if len(aliases) > 1 else aliases[0]
            for phase in "UVW":
                nets.append(
                    {
                        "id": f"M{index}_{phase}",
                        "label": f"M{index}_PHASE_{phase}",
                        "net_class": "MOTOR_OUTPUT",
                        "source_connection_ids": ["c08_esc_motors"],
                        "endpoints": [
                            {"part_id": "esc_4in1", "pin": f"M{index} {phase}"},
                            {"part_id": target, "pin": phase},
                        ],
                    }
                )
    return {
        "generation_status": "complete",
        "parts": parts,
        "nets": nets,
        "architecture_change_proposals": [],
    }


def motor_parts(plan):
    return [part for part in plan["parts"] if part.get("source_component_id") == "motor_set_live"]


def motor_nets(plan):
    return [net for net in plan["nets"] if net["net_class"] == "MOTOR_OUTPUT"]


def test_quantity_four_expands_to_stable_physical_instances_with_local_pins():
    plan = generation.normalize_schematic_plan(raw_motor_plan(), aggregate_motor_architecture())
    motors = motor_parts(plan)
    assert [part["id"] for part in motors] == [f"motor_set_live_{index}" for index in range(1, 5)]
    assert [part["source_instance_index"] for part in motors] == [1, 2, 3, 4]
    assert all(part["source_component_ids"] == ["motor_set_live"] for part in motors)
    assert all(part["quantity_parent_id"] == "motor_set_live" for part in motors)
    assert all([pin["number"] for pin in part["pins"]] == ["U", "V", "W"] for part in motors)
    assert not any(pin["number"].isdigit() or "/" in pin["number"] for part in motors for pin in part["pins"])


def test_shared_source_lineage_and_model_aliases_do_not_deduplicate_instances():
    plan = generation.normalize_schematic_plan(raw_motor_plan("model"), aggregate_motor_architecture())
    assert [part["id"] for part in motor_parts(plan)] == [f"motor_set_live_{index}" for index in range(1, 5)]
    aliases = {item["alias"]: item["physical_id"] for item in plan["diagnostics"]["quantity_aliases"]}
    assert aliases == {f"motor_m{index}": f"motor_set_live_{index}" for index in range(1, 5)}
    assert len(motor_nets(plan)) == 12
    assert plan["diagnostics"]["dropped_endpoints"] == []


def test_aggregate_model_placeholder_uses_channel_evidence_for_each_endpoint():
    plan = generation.normalize_schematic_plan(raw_motor_plan("aggregate"), aggregate_motor_architecture())
    incident = {f"motor_set_live_{index}": [] for index in range(1, 5)}
    for net in motor_nets(plan):
        for endpoint in net["endpoints"]:
            if endpoint["part_id"] in incident:
                incident[endpoint["part_id"]].append(endpoint["pin"])
    assert {key: sorted(value) for key, value in incident.items()} == {
        f"motor_set_live_{index}": ["U", "V", "W"] for index in range(1, 5)
    }
    assert plan["diagnostics"]["unconnected_parts"] == []
    assert not any(issue["code"] == "CANONICAL_PART_UNCONNECTED" for issue in generation._semantic_plan_issues(plan))


def test_aggregate_architecture_connection_expands_to_exactly_twelve_fallback_nets():
    plan = generation.normalize_schematic_plan(
        raw_motor_plan("aggregate", include_nets=False),
        aggregate_motor_architecture(),
    )
    nets = motor_nets(plan)
    assert len(nets) == 12
    assert len({net["id"] for net in nets}) == 12
    assert all(net["source_connection_ids"] == ["c08_esc_motors"] for net in nets)
    endpoint_pairs = {
        tuple((endpoint["part_id"], endpoint["pin"]) for endpoint in net["endpoints"])
        for net in nets
    }
    assert len(endpoint_pairs) == 12
    assert all(not endpoint["part_id"] == "motor_set_live" for net in nets for endpoint in net["endpoints"])


def test_connectedness_and_driver_validation_are_per_physical_instance():
    plan = generation.normalize_schematic_plan(raw_motor_plan("model"), aggregate_motor_architecture())
    issues = generation._semantic_plan_issues(plan)
    assert not any(issue["code"] in {"CANONICAL_PART_UNCONNECTED", "DRIVER_LOAD_PATH_MISSING"} for issue in issues)
    for index in range(1, 5):
        incident = [
            net for net in motor_nets(plan)
            if any(endpoint["part_id"] == f"motor_set_live_{index}" for endpoint in net["endpoints"])
        ]
        assert len(incident) == 3


def test_complete_quantity_candidate_scores_above_collapsed_candidate():
    architecture = aggregate_motor_architecture()
    complete = generation.normalize_schematic_plan(raw_motor_plan("model"), architecture)
    collapsed_raw = deepcopy(raw_motor_plan("aggregate"))
    for net in collapsed_raw["nets"]:
        net["id"] = "phase"
        net["label"] = "phase"
        for endpoint in net["endpoints"]:
            if endpoint["part_id"] == "motor_set_live":
                endpoint["pin"] = "U"
    collapsed = generation.normalize_schematic_plan(collapsed_raw, architecture)
    complete_issues = generation._repair_plan_issues(complete)
    collapsed_issues = generation._repair_plan_issues(collapsed)
    assert generation._plan_score(complete, complete_issues) > generation._plan_score(collapsed, collapsed_issues)


def test_generation_endpoint_replays_aggregate_quantity_candidate_without_motor_redesign(monkeypatch):
    monkeypatch.setenv("SCHEMATIC_GENERATION_MODE", "legacy_ai")
    architecture = aggregate_motor_architecture()
    raw_plan = raw_motor_plan("model")
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["purpose"])
        return deepcopy(raw_plan)

    monkeypatch.setattr(generation, "call_llm_json", fake_call)
    monkeypatch.setattr(generation, "architecture_blockers_for_schematic", lambda _architecture: [])
    app = Flask(__name__)
    app.register_blueprint(generation.schematic_generation_bp, url_prefix="/api")
    response = app.test_client().post(
        "/api/schematic/generate/stream",
        json={"architecture": architecture, "user_request": "Generate the aggregate four-motor circuit."},
    )
    packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
    final = next(packet["data"] for packet in packets if packet.get("type") == "final")
    plan = final["schematic_plan"]
    assert calls == ["schematic_generation"]
    assert final["status"] == "complete"
    assert len(motor_parts(plan)) == 4
    assert len(motor_nets(plan)) == 12
    assert plan["diagnostics"]["dropped_endpoints"] == []
    assert not any(item.get("affected_component_ids") == ["motor_set_live"] for item in final["architecture_change_proposals"])
    assert not any(item.get("part_id", "").startswith("motor_set_live_") for item in final["blockers"])
