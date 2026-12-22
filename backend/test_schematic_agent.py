import json
from main import app


def state():
    return {
        "schematicRevision": 2,
        "architectureSourceRevision": 5,
        "schematicParts": [
            {"id": "a", "type": "blank_ic", "pins": [{"number": "1", "label": "TX", "electricalType": "output", "protocol": "UART"}]},
            {"id": "b", "type": "blank_ic", "pins": [{"number": "1", "label": "RX", "electricalType": "input", "protocol": "UART"}]},
        ],
        "traces": [],
    }


def program():
    return {
        "schema_version": "1.0",
        "command_type": "patch",
        "request_id": "p1",
        "base_schematic_revision": 2,
        "base_architecture_revision": 5,
        "intent_summary": "connect uart",
        "affected_part_ids": ["a", "b"],
        "affected_net_ids": ["uart_tx"],
        "operations": [{
            "operation_id": "op1",
            "op": "connect_net",
            "atomic_group_id": "g1",
            "reason": "wire uart",
            "expected_schematic_revision": 2,
            "architecture_source_revision": 5,
            "evidence_ids": [],
            "approval_required": True,
            "preconditions": [],
            "expected_result": {},
            "net": {"id": "uart_tx", "label": "TX", "net_class": "UART"},
            "endpoints": [{"pin_id": "a-pin-1"}, {"pin_id": "b-pin-1"}],
        }],
    }


def test_preview_apply_and_history_production_path():
    client = app.test_client()
    payload = {
        "workspace_id": "ws-agent-test",
        "schematic_state": state(),
        "schematic_revision": 2,
        "architecture_source_revision": 5,
        "patch_program": program(),
        "source_graph": {},
    }
    preview_response = client.post("/api/schematic/agent/preview", json=payload)
    assert preview_response.status_code == 200
    preview = preview_response.get_json()
    assert preview["status"] == "preview_ready"
    assert state()["traces"] == []
    apply_response = client.post("/api/schematic/agent/apply", json={**payload, "preview_fingerprint": preview["preview_fingerprint"], "user_approved": True})
    assert apply_response.status_code == 200
    applied = apply_response.get_json()
    assert applied["schematic_revision_after"] == 3
    history = client.get("/api/schematic/agent/history/ws-agent-test").get_json()["history"]
    assert history[-1]["patch_id"] == "p1"


def test_stale_apply_is_rejected():
    client = app.test_client()
    bad = program()
    bad["base_schematic_revision"] = 1
    response = client.post("/api/schematic/agent/preview", json={
        "schematic_state": state(),
        "schematic_revision": 2,
        "architecture_source_revision": 5,
        "patch_program": bad,
    })
    assert response.status_code == 409
    assert response.get_json()["status"] == "stale_revision"


def _final_stream_packet(response):
    packets = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
    return next(packet["data"] for packet in packets if packet.get("type") == "final")


def test_plan_stream_handles_undo_without_architecture_generation(monkeypatch):
    def fail_llm(**_kwargs):
        raise AssertionError("Undo must not call the model or architecture generator")

    monkeypatch.setattr("schematic_agent.call_llm_json", fail_llm)
    client = app.test_client()
    response = client.post("/api/schematic/agent/plan/stream", json={
        "workspace_id": "ws-undo",
        "user_request": "Undo the last design change",
        "schematic_state": state(),
        "schematic_revision": 2,
        "architecture_source_revision": 5,
        "recent_patch_history": [{"patch_id": "prior", "intent_summary": "Prior change"}],
    })
    assert response.status_code == 200
    final = _final_stream_packet(response)
    assert final["patch_program"]["command_type"] == "undo_last_change"


def test_plan_stream_clarifies_unspecified_controller_without_model(monkeypatch):
    monkeypatch.setattr("schematic_agent.call_llm_json", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("should not call model")))
    client = app.test_client()
    response = client.post("/api/schematic/agent/plan/stream", json={
        "workspace_id": "ws-mcu",
        "user_request": "Replace the MCU but preserve the rest of the design",
        "schematic_state": state(),
        "schematic_revision": 2,
        "architecture_source_revision": 5,
    })
    final = _final_stream_packet(response)
    assert final["patch_program"]["command_type"] == "clarification_required"
    assert "Which exact MCU" in final["patch_program"]["question"]


def test_unsafe_preview_is_returned_for_inspection_instead_of_transport_failure():
    client = app.test_client()
    unsafe = program()
    unsafe["operations"] = [{
        "operation_id": "remove_b",
        "op": "remove_part",
        "atomic_group_id": "remove_b",
        "reason": "Remove a required endpoint",
        "expected_schematic_revision": 2,
        "architecture_source_revision": 5,
        "evidence_ids": [],
        "approval_required": True,
        "preconditions": [],
        "expected_result": {},
        "part_id": "b",
        "remove_dependent_traces": True,
    }]
    unsafe["affected_part_ids"] = ["b"]
    unsafe["affected_net_ids"] = ["uart_tx"]
    response = client.post("/api/schematic/agent/preview", json={
        "schematic_state": {**state(), "traces": [{"id": "existing", "points": [{"pinId": "a-pin-1"}, {"pinId": "b-pin-1"}], "netId": "uart_tx", "netClass": "UART"}]},
        "schematic_revision": 2,
        "architecture_source_revision": 5,
        "patch_program": unsafe,
    })
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["status"] in {"preview_ready", "unsafe_preview"}
    assert "preview_state" in payload


def test_fix_blockers_refreshes_schematic_auditor_and_returns_shared_patch(monkeypatch):
    monkeypatch.setattr("schematic_agent.call_llm_json", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("fix blockers should use auditor")))
    schematic = {
        "schematicRevision": 1,
        "architectureSourceRevision": 7,
        "generatedFromArchitecture": True,
        "schematicParts": [
            {"id": "battery", "label": "Flight Battery", "type": "Power Source", "architectureNodeId": "battery_node", "pins": [{"number": "1", "label": "BAT+"}, {"number": "2", "label": "BAT-"}]},
            {"id": "load", "label": "ESC", "type": "Driver", "architectureNodeId": "load_node", "pins": [{"number": "1", "label": "VBAT"}, {"number": "2", "label": "GND"}]},
        ],
        "traces": [{"id": "positive", "points": [{"pinId": "battery-pin-1"}, {"pinId": "load-pin-1"}], "netId": "VBAT:1", "netClass": "VBAT", "sourceArchitectureEdgeId": "positive", "sourceConductorIndex": 0}],
    }
    graph = {
        "nodes": [{"id": "battery_node"}, {"id": "load_node"}],
        "edges": [
            {"id": "positive", "from": "battery_node", "to": "load_node", "from_pin": "BAT+", "to_pin": "VBAT", "label": "VBAT", "netId": "VBAT:1", "conductorIndex": 0},
            {"id": "return", "from": "battery_node", "to": "load_node", "from_pin": "BAT-", "to_pin": "GND", "label": "GND", "netId": "GND:1", "conductorIndex": 0},
        ],
    }
    client = app.test_client()
    response = client.post("/api/schematic/agent/plan/stream", json={
        "request_id": "fix-1",
        "workspace_id": "ws-fix",
        "user_request": "Fix the blockers in this schematic",
        "schematic_state": schematic,
        "schematic_revision": 1,
        "architecture_source_revision": 7,
        "source_graph": graph,
    })
    final = _final_stream_packet(response)
    patch = final["patch_program"]
    assert patch["command_type"] == "patch"
    assert patch["operations"][0]["op"] == "connect_net"
    assert patch["operations"][0]["source_architecture_edge_id"] == "return"


def ina219_planner_state():
    return {
        "schematicRevision": 4,
        "architectureSourceRevision": 7,
        "schematicParts": [
            {
                "id": "battery",
                "label": "12V Battery",
                "type": "Power Source",
                "pins": [
                    {"number": "1", "label": "BAT+", "electricalType": "power_output", "voltageDomain": "12V"},
                    {"number": "2", "label": "BAT-", "electricalType": "ground", "voltageDomain": "GND"},
                ],
            },
            {
                "id": "fuse",
                "label": "3A Fuse",
                "type": "Protection",
                "pins": [
                    {"number": "1", "label": "IN", "electricalType": "power_input", "voltageDomain": "12V"},
                    {"number": "2", "label": "OUT", "electricalType": "power_output", "voltageDomain": "12V"},
                ],
            },
            {
                "id": "driver",
                "label": "L298N Motor Driver",
                "type": "Motor Driver",
                "pins": [
                    {"number": "1", "label": "12V", "aliases": ["VS", "VMOTOR"], "electricalType": "power_input", "voltageDomain": "12V"},
                    {"number": "2", "label": "5V", "electricalType": "power_input", "voltageDomain": "5V"},
                    {"number": "3", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
                ],
            },
            {
                "id": "arduino",
                "label": "Arduino Nano",
                "type": "Controller",
                "reference": "U1",
                "pins": [
                    {"number": "1", "label": "5V", "electricalType": "power_input", "voltageDomain": "5V"},
                    {"number": "2", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
                    {"number": "3", "label": "A4/SDA", "aliases": ["A4", "SDA"], "electricalType": "bidirectional", "protocol": "I2C"},
                    {"number": "4", "label": "A5/SCL", "aliases": ["A5", "SCL"], "electricalType": "bidirectional", "protocol": "I2C"},
                ],
            },
            {
                "id": "sensor",
                "label": "BME280",
                "type": "Sensor",
                "pins": [
                    {"number": "1", "label": "VIN", "electricalType": "power_input", "voltageDomain": "5V"},
                    {"number": "2", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
                    {"number": "3", "label": "SDA", "electricalType": "bidirectional", "protocol": "I2C"},
                    {"number": "4", "label": "SCL", "electricalType": "bidirectional", "protocol": "I2C"},
                ],
            },
        ],
        "traces": [
            {"id": "battery_fuse", "points": [{"pinId": "battery-pin-1"}, {"pinId": "fuse-pin-1"}], "netId": "12v_raw", "netClass": "12V", "label": "12V raw"},
            {"id": "fuse_driver", "points": [{"pinId": "fuse-pin-2"}, {"pinId": "driver-pin-1"}], "netId": "12v_protected", "netClass": "12V", "label": "12V protected motor supply", "manual": True},
            {"id": "five_volt", "points": [{"pinId": "arduino-pin-1"}, {"pinId": "sensor-pin-1"}], "netId": "5v", "netClass": "5V", "label": "5V regulated"},
            {"id": "ground_a", "points": [{"pinId": "battery-pin-2"}, {"pinId": "driver-pin-3"}], "netId": "gnd", "netClass": "GND", "label": "GND"},
            {"id": "ground_b", "points": [{"pinId": "battery-pin-2"}, {"pinId": "arduino-pin-2"}], "netId": "gnd", "netClass": "GND", "label": "GND"},
            {"id": "sda", "points": [{"pinId": "arduino-pin-3"}, {"pinId": "sensor-pin-3"}], "netId": "i2c_sda", "netClass": "I2C", "label": "SDA"},
            {"id": "scl", "points": [{"pinId": "arduino-pin-4"}, {"pinId": "sensor-pin-4"}], "netId": "i2c_scl", "netClass": "I2C", "label": "SCL"},
        ],
    }


def test_ina219_has_no_hardcoded_deterministic_pin_authority():
    from schematic_agent import _deterministic_ina219_patch

    payload = {
        "schematic_state": ina219_planner_state(),
        "schematic_revision": 4,
        "architecture_source_revision": 7,
    }
    assert _deterministic_ina219_patch(
        "Add an INA219 high-side current monitor before the motor driver.", payload
    ) is None


def test_planner_context_does_not_inject_hardcoded_ina219_definition():
    from schematic_patch import canonical_schematic_for_planner

    canonical = canonical_schematic_for_planner(ina219_planner_state())
    libraries = {item["library_key"]: item for item in canonical["available_component_library"]}
    assert "ina219" not in libraries
    assert canonical["available_library_keys"] == []


def test_model_inline_ina219_definition_is_not_physical_pin_authority():
    from schematic_patch import _part_definition_from_operation
    import pytest

    with pytest.raises(ValueError, match="no verified physical-terminal authority"):
        _part_definition_from_operation(ina219_planner_state(), {
            "library_key": "ina219",
            "definition": {
                "partNumber": "INA219",
                "pins": [{"number": "5", "label": "SCL"}, {"number": "6", "label": "SDA"}],
            },
        })


def test_empty_schematic_fix_request_regenerates_from_architecture_without_model(monkeypatch):
    monkeypatch.setattr("schematic_agent.call_llm_json", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("empty schematic recovery must not call the patch planner")))
    client = app.test_client()
    response = client.post("/api/schematic/agent/plan/stream", json={
        "request_id": "recover-empty",
        "workspace_id": "ws-empty-recovery",
        "user_request": "fix it and output something",
        "schematic_state": {"schematicRevision": 1, "schematicParts": [], "traces": []},
        "schematic_revision": 1,
        "architecture_source_revision": 7,
        "architecture": {
            "components": [
                {"id": "flight_controller", "type": "Controller", "pins": ["5V", "GND"]},
                {"id": "camera", "type": "Sensor", "pins": ["5V", "GND", "VIDEO"]},
            ],
            "connections": [
                {"id": "camera_power", "from": "flight_controller", "to": "camera", "from_pin": "5V", "to_pin": "5V"},
            ],
        },
    })
    assert response.status_code == 200
    final = _final_stream_packet(response)
    program = final["patch_program"]
    assert program["command_type"] == "regenerate_from_architecture"
    assert "regenerate" in program["message"].lower()
    assert program["base_architecture_revision"] == 7
