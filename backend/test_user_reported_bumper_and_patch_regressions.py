from __future__ import annotations

from copy import deepcopy

from architecture.electronic_engine import run_electronic_engine
from system_patch import apply_system_patch_transaction, preview_requirement_change


def _bumper_architecture():
    return {
        "title": "Indoor rover contact inputs",
        "architecture_revision": 1,
        "components": [
            {
                "id": "battery_pack",
                "label": "12 V battery",
                "type": "Power Source",
                "layer": "power",
                "voltage": "12 V",
                "interfaces": ["BAT+", "BAT-"],
                "pins": ["BAT+", "BAT-"],
            },
            {
                "id": "logic_buck",
                "label": "5 V logic regulator",
                "type": "Regulator",
                "layer": "power",
                "voltage": "12 V input; 5 V output",
                "interfaces": ["VIN", "GND", "VOUT"],
                "pins": ["VIN", "GND", "VOUT"],
            },
            {
                "id": "controller",
                "label": "ESP32 controller",
                "type": "Controller",
                "layer": "compute",
                "voltage": "5 V board power; 3.3 V GPIO",
                "interfaces": ["5 V power", "Ground", "Bumper GPIO"],
                "pins": ["5V", "GND", "GPIO32", "GPIO33"],
            },
            {
                "id": "left_bumper",
                "label": "Left normally-closed bumper sensor",
                "type": "Sensor",
                "layer": "sensor",
                "voltage": "3.3 V GPIO pull-up",
                "interfaces": ["NC contact", "COM contact"],
                "pins": ["NC", "COM"],
                "description": "Opens on impact or wire break.",
            },
            {
                "id": "right_bumper",
                "label": "Right normally-closed bumper sensor",
                "type": "Sensor",
                "layer": "sensor",
                "voltage": "3.3 V GPIO pull-up",
                "interfaces": ["NC contact", "COM contact"],
                "pins": ["NC", "COM"],
                "description": "Opens on impact or wire break.",
            },
        ],
        "connections": [
            {
                "id": "battery_to_buck",
                "from": "battery_pack",
                "to": "logic_buck",
                "from_pin": "BAT+",
                "to_pin": "VIN",
                "label": "12V_RAW",
                "wire_kind": "power",
                "kind": "resource",
            },
            {
                "id": "battery_ground_to_buck",
                "from": "battery_pack",
                "to": "logic_buck",
                "from_pin": "BAT-",
                "to_pin": "GND",
                "label": "GND_LOGIC",
                "wire_kind": "power",
                "kind": "resource",
            },
            {
                "id": "buck_to_controller",
                "from": "logic_buck",
                "to": "controller",
                "from_pin": "VOUT",
                "to_pin": "5V",
                "label": "5V_LOGIC",
                "wire_kind": "power",
                "kind": "resource",
            },
            {
                "id": "buck_ground_to_controller",
                "from": "logic_buck",
                "to": "controller",
                "from_pin": "GND",
                "to_pin": "GND",
                "label": "GND_LOGIC",
                "wire_kind": "power",
                "kind": "resource",
            },
            {
                "id": "left_bumper_to_controller",
                "from": "left_bumper",
                "to": "controller",
                "from_pin": "NC",
                "to_pin": "GPIO32",
                "label": "BUMPER_LEFT_NC",
                "wire_kind": "signal",
                "kind": "signal",
                "description": "Switch contact grounds the input until impact opens it.",
                "assumptions": ["Connect bumper COM to controller GND_LOGIC."],
            },
            {
                "id": "right_bumper_to_controller",
                "from": "right_bumper",
                "to": "controller",
                "from_pin": "NC",
                "to_pin": "GPIO33",
                "label": "BUMPER_RIGHT_NC",
                "wire_kind": "signal",
                "kind": "signal",
                "description": "Switch contact grounds the input until impact opens it.",
                "assumptions": ["Connect bumper COM to controller GND_LOGIC."],
            },
        ],
        "materials": [],
    }


def _system_map_only_rover(*, planning_id: str | None = None):
    architecture = {
        "title": "Indoor delivery rover",
        "architecture_revision": 1,
        "components": [],
        "connections": [],
        "materials": [],
        "system_map": {
            "version": 1,
            "nodes": [
                {
                    "id": "req_payload",
                    "domain": "requirements",
                    "kind": "payload_requirement",
                    "label": "Carry 20 lb",
                    "summary": "Cargo payload capacity is 20 lb.",
                    "specifications": {"payload_lb": 20},
                    "requirement_ids": [planning_id] if planning_id else [],
                    "verification_status": "specified",
                    "source": "user",
                },
                {
                    "id": "req_runtime",
                    "domain": "requirements",
                    "kind": "runtime_requirement",
                    "label": "Run two hours",
                    "summary": "Target runtime is two hours.",
                    "specifications": {"runtime_hours": 2},
                    "requirement_ids": [],
                    "verification_status": "specified",
                    "source": "user",
                },
            ],
            "relationships": [],
        },
    }
    if planning_id:
        architecture["planning_contract"] = {
            "requirements": [{
                "id": planning_id,
                "description": "Carry a 20 lb payload.",
                "payload_lb": 20,
                "required": True,
            }]
        }
    return architecture


def test_normally_closed_bumper_contacts_are_passive_and_receive_explicit_com_ground_repairs():
    result = run_electronic_engine(_bumper_architecture())
    blockers = {
        (item.get("rule_id"), item.get("subject_id"))
        for item in result["structural_blockers"]
    }
    for bumper_id in ("left_bumper", "right_bumper"):
        assert ("POWER.MISSING_POSITIVE", bumper_id) not in blockers
        assert ("POWER.MISSING_RETURN", bumper_id) not in blockers
        component = next(item for item in result["architecture"]["components"] if item["id"] == bumper_id)
        assert {"dry_contact", "passive"} <= set(component.get("capabilities") or [])
        assert component["power_requirements"]["requires_positive_supply"] is False
        assert component["power_requirements"]["requires_return"] is False
        return_edges = [
            edge for edge in result["architecture"]["connections"]
            if bumper_id in {edge.get("from"), edge.get("to")}
            and edge.get("classification") == "ground"
        ]
        assert len(return_edges) == 1
        assert "COM" in str(return_edges[0].get("from_pin")).upper()
        assert "GND" in str(return_edges[0].get("to_pin")).upper()
    repair_subjects = {
        item.get("subject_id")
        for item in result["repair_log"]
        if item.get("rule") == "REPAIR.PASSIVE_CONTACT_RETURN"
    }
    assert {"left_bumper", "right_bumper"} <= repair_subjects


def test_payload_patch_applies_when_project_has_system_map_requirements_but_no_planning_contract():
    architecture = _system_map_only_rover()
    before = deepcopy(architecture)
    preview = preview_requirement_change(
        architecture,
        "Increase payload from 20 pounds to 40 pounds while keeping the two-hour runtime.",
        current_revision=1,
    )
    assert preview["ok"] is True
    assert preview["intent"]["preserved_constraints"][0]["value"] == 2
    assert architecture == before

    result = apply_system_patch_transaction(
        architecture,
        preview["system_patch"],
        preview["impact_analysis"],
        current_revision=1,
    )
    assert result["ok"] is True
    updated = result["architecture"]
    payload_node = next(item for item in updated["system_map"]["nodes"] if item["id"] == "req_payload")
    assert payload_node["specifications"]["payload_lb"] == 40
    assert payload_node["specifications"]["minimum_payload_lb"] == 40
    planning_requirement = updated["planning_contract"]["requirements"][0]
    assert planning_requirement["id"] == "req_payload"
    assert planning_requirement["payload_lb"] == 40
    assert planning_requirement["minimum_payload_lb"] == 40


def test_payload_patch_resolves_existing_planning_requirement_alias_without_creating_duplicate():
    architecture = _system_map_only_rover(planning_id="requirement_payload_capacity")
    preview = preview_requirement_change(architecture, "Make it carry 40 pounds.", current_revision=1)
    result = apply_system_patch_transaction(
        architecture,
        preview["system_patch"],
        preview["impact_analysis"],
        current_revision=1,
    )
    assert result["ok"] is True
    requirements = result["architecture"]["planning_contract"]["requirements"]
    assert len(requirements) == 1
    assert requirements[0]["id"] == "requirement_payload_capacity"
    assert requirements[0]["payload_lb"] == 40
    assert requirements[0]["minimum_payload_lb"] == 40


def test_apply_endpoint_accepts_system_map_requirement_without_planning_contract():
    from main import app

    app.config.update(TESTING=True)
    client = app.test_client()
    architecture = _system_map_only_rover()
    request_text = "Increase payload from 20 pounds to 40 pounds while keeping the two-hour runtime."
    preview_response = client.post("/api/system/change/preview", json={
        "architecture": architecture,
        "design_revision": 1,
        "user_request": request_text,
    })
    assert preview_response.status_code == 200
    preview = preview_response.get_json()
    assert preview["ok"] is True

    apply_response = client.post("/api/system/patch/apply", json={
        "architecture": architecture,
        "design_revision": 1,
        "impact_analysis": preview["impact_analysis"],
        "system_patch": preview["system_patch"],
        "user_request": request_text,
    })
    assert apply_response.status_code == 200
    applied = apply_response.get_json()
    assert applied["ok"] is True
    assert applied["design_revision_after"] == 2
    payload_node = next(
        item for item in applied["architecture"]["system_map"]["nodes"]
        if item["id"] == "req_payload"
    )
    assert payload_node["specifications"]["payload_lb"] == 40
