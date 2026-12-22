from __future__ import annotations

import json

import pytest
from flask import Flask

from architecture.service import normalize_architecture_response
import virtual_prototype_generation as generation


@pytest.fixture(autouse=True)
def isolate_legacy_single_reviewer_tests(monkeypatch):
    # The canonical parallel audit pipeline has dedicated contract tests. These endpoint tests
    # retain their original call-count assertions by disabling specialist auditors and release
    # reviews unless an individual test explicitly opts into the legacy review-cycle alias.
    monkeypatch.setenv("VIRTUAL_PROTOTYPE_SPECIALIST_AUDITOR_COUNT", "0")
    monkeypatch.setenv("VIRTUAL_PROTOTYPE_MAX_REVIEW_CYCLES", "0")
    monkeypatch.setenv("VIRTUAL_PROTOTYPE_MAX_REPAIR_CYCLES", "1")


def physical_architecture() -> dict:
    return {
        "title": "Stationary sensor unit",
        "summary": "Enclosed embedded sensor.",
        "components": [
            {"id": "enclosure", "label": "Enclosure", "type": "Mechanical Structure", "layer": "mechanical"},
            {"id": "controller", "label": "Controller board", "type": "Controller", "layer": "compute"},
        ],
        "materials": [],
        "connections": [],
        "system_map": {"nodes": [], "relationships": []},
    }


def candidate() -> dict:
    return {
        "version": 1,
        "units": "mm",
        "assembly": {"id": "root_assembly", "name": "Stationary sensor unit"},
        "parts": [
            {
                "id": "prototype_enclosure",
                "source_node_ids": [],
                "source_component_ids": ["enclosure"],
                "source_material_ids": [],
                "name": "Enclosure",
                "category": "enclosure",
                "primitive": "rounded_box",
                "parent_id": "root_assembly",
                "transform": {"position": {"x": 0, "y": 0, "z": 30}, "rotation": {"x": 0, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
                "dimensions": {"x": 180, "y": 120, "z": 60},
                "estimated_mass_kg": 0.5,
                "placement_mode": "model_estimated",
                "confidence": 0.8,
                "selectable": True,
                "visible": True,
                "assumptions": ["Confirm enclosure dimensions."],
                "verification_status": "unverified",
            },
            {
                "id": "prototype_controller",
                "source_node_ids": [],
                "source_component_ids": ["controller"],
                "source_material_ids": [],
                "name": "Controller board",
                "category": "controller",
                "primitive": "board",
                "parent_id": "prototype_enclosure",
                "transform_space": "local",
                "transform": {"position": {"x": 0, "y": 0, "z": 8}, "rotation": {"x": 0, "y": 0, "z": 0}, "scale": {"x": 1, "y": 1, "z": 1}},
                "dimensions": {"x": 70, "y": 50, "z": 8},
                "estimated_mass_kg": 0.08,
                "placement_mode": "model_estimated",
                "confidence": 0.75,
                "selectable": True,
                "visible": True,
                "metadata": {"visual_profile": "development_board"},
                "assumptions": ["Confirm controller mounting-hole pattern."],
                "verification_status": "unverified",
            },
        ],
        "functional_regions": [],
        "assumptions": [],
        "verification_items": [],
    }


def packets(response) -> list[dict]:
    return [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]


def test_architecture_normalization_discards_unsolicited_virtual_prototype():
    raw = {
        "mode": "architecture",
        "message": "Generated architecture",
        "architecture": {
            **physical_architecture(),
            "workflow_steps": [],
            "virtual_prototype": candidate(),
        },
    }
    normalized = normalize_architecture_response(raw)
    architecture = normalized["architecture"]
    assert "virtual_prototype" not in architecture
    assert "virtual_prototype_validation" not in architecture


def test_explicit_virtual_prototype_stream_generates_separate_artifact(monkeypatch):
    monkeypatch.setattr(generation, "call_llm_json", lambda **_: json.dumps(candidate()))
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    client = app.test_client()
    response = client.post("/api/virtual-prototype/generate/stream", json={
        "architecture": physical_architecture(),
        "user_request": "Create a compact physical assembly.",
    })
    assert response.status_code == 200
    result = packets(response)
    assert any(packet.get("type") == "progress" for packet in result)
    final = next(packet["data"] for packet in result if packet.get("type") == "final")
    assert final["can_commit"] is True
    assert final["virtual_prototype"]["parts"]
    assert any(part.get("source_component_ids") == ["enclosure"] for part in final["virtual_prototype"]["parts"])


def test_explicit_virtual_prototype_generation_keeps_existing_artifact_on_failure(monkeypatch):
    def fail(**_):
        raise RuntimeError("controlled model failure")
    monkeypatch.setattr(generation, "call_llm_json", fail)
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    client = app.test_client()
    existing = candidate()
    response = client.post("/api/virtual-prototype/generate/stream", json={
        "architecture": physical_architecture(),
        "existing_virtual_prototype": existing,
        "user_request": "Move the controller.",
    })
    final = next(packet["data"] for packet in packets(response) if packet.get("type") == "final")
    assert final["can_commit"] is False
    assert final["virtual_prototype"] is None
    assert final["status"] == "failed"


def test_fresh_rover_generation_is_model_authored_even_when_fast_mode_is_requested(monkeypatch):
    from pathlib import Path
    from architecture.virtual_prototype import derive_virtual_prototype

    monkeypatch.setenv("VIRTUAL_PROTOTYPE_GENERATION_MODE", "deterministic_first")
    architecture = json.loads(Path(__file__).with_name("fixtures").joinpath("rover_138_architecture.json").read_text(encoding="utf-8"))
    authored = derive_virtual_prototype(architecture)
    calls = []

    def fake_model(**kwargs):
        purpose = str(kwargs.get("purpose") or "")
        calls.append(purpose)
        if purpose == "virtual_prototype_constraint_planning":
            return json.dumps({"coordinate_contract": {"up_axis": "z"}, "instance_ledger": []})
        if purpose == "virtual_prototype_viewport":
            return json.dumps(authored)
        if purpose.startswith("virtual_prototype_independent_review_"):
            return json.dumps({
                "verdict": "pass",
                "summary": "Model-authored rover is physically coherent.",
                "blocking_issues": [],
                "repair_instructions": [],
                "remaining_advisories": [],
            })
        raise AssertionError(f"unexpected purpose {purpose}")

    monkeypatch.setattr(generation, "call_llm_json", fake_model)
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    response = app.test_client().post("/api/virtual-prototype/generate/stream", json={
        "architecture": architecture,
        "user_request": "Create the indoor rover prototype.",
    })
    assert response.status_code == 200
    final = next(packet["data"] for packet in packets(response) if packet.get("type") == "final")
    assert final["can_commit"] is True
    assert final["diagnostics"]["generation_mode"] == "ai_generated_reviewed"
    assert final["diagnostics"]["model_authored_only"] is True
    assert final["diagnostics"]["backend_geometry_generation"] is False
    assert final["diagnostics"]["model_calls"] == 2
    assert calls[:2] == ["virtual_prototype_constraint_planning", "virtual_prototype_viewport"]

def test_default_virtual_prototype_generation_uses_planner_and_fresh_reviewer(monkeypatch):
    calls = []

    def fake_model(**kwargs):
        calls.append(kwargs.get("purpose"))
        if kwargs.get("purpose") == "virtual_prototype_constraint_planning":
            return json.dumps({"coordinate_contract": {"up_axis": "z"}, "instance_ledger": []})
        if kwargs.get("purpose") == "virtual_prototype_viewport":
            return json.dumps(candidate())
        if str(kwargs.get("purpose") or "").startswith("virtual_prototype_independent_review_"):
            return json.dumps({
                "verdict": "pass",
                "summary": "Candidate is physically coherent.",
                "blocking_issues": [],
                "repair_instructions": [],
                "remaining_advisories": [],
            })
        raise AssertionError(f"unexpected purpose {kwargs.get('purpose')}")

    monkeypatch.delenv("VIRTUAL_PROTOTYPE_GENERATION_MODE", raising=False)
    monkeypatch.setenv("VIRTUAL_PROTOTYPE_MAX_REVIEW_CYCLES", "1")
    monkeypatch.setattr(generation, "call_llm_json", fake_model)
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    response = app.test_client().post("/api/virtual-prototype/generate/stream", json={
        "architecture": physical_architecture(),
        "user_request": "Create and independently review the physical assembly.",
    })
    final = next(packet["data"] for packet in packets(response) if packet.get("type") == "final")
    assert final["can_commit"] is True
    assert final["diagnostics"]["generation_mode"] == "ai_generated_reviewed"
    assert final["diagnostics"]["backend_geometry_generation"] is False
    assert final["diagnostics"]["independent_review_cycles"] == 1
    assert final["diagnostics"]["model_calls"] == 3
    assert calls == [
        "virtual_prototype_constraint_planning",
        "virtual_prototype_viewport",
        "virtual_prototype_independent_review_1",
    ]


def test_fresh_generation_fails_honestly_when_the_generation_model_is_unavailable(monkeypatch):
    def unavailable(**kwargs):
        raise RuntimeError("provider unavailable")

    monkeypatch.delenv("VIRTUAL_PROTOTYPE_GENERATION_MODE", raising=False)
    monkeypatch.setattr(generation, "call_llm_json", unavailable)
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    response = app.test_client().post("/api/virtual-prototype/generate/stream", json={
        "architecture": physical_architecture(),
        "user_request": "Create a physical assembly.",
    })
    final = next(packet["data"] for packet in packets(response) if packet.get("type") == "final")
    assert final["can_commit"] is False
    assert final["virtual_prototype"] is None
    assert final["status"] == "failed"

def test_review_blocked_but_structurally_valid_partial_artifact_is_committable(monkeypatch):
    calls = []

    def fake_model(**kwargs):
        purpose = str(kwargs.get("purpose") or "")
        calls.append(purpose)
        if purpose == "virtual_prototype_constraint_planning":
            return json.dumps({"coordinate_contract": {"up_axis": "z"}, "instance_ledger": []})
        if purpose == "virtual_prototype_viewport":
            return json.dumps(candidate())
        if purpose.startswith("virtual_prototype_independent_review_"):
            return json.dumps({
                "verdict": "architecture_change_required",
                "summary": "Battery retention hardware is missing from the canonical architecture.",
                "blocking_issues": [{
                    "code": "ARCH.BATTERY_RESTRAINT_MISSING",
                    "part_ids": ["prototype_enclosure"],
                    "message": "Add canonical battery restraint hardware before release.",
                }],
                "repair_instructions": [],
                "remaining_advisories": [],
            })
        raise AssertionError(f"unexpected purpose {purpose}")

    monkeypatch.delenv("VIRTUAL_PROTOTYPE_GENERATION_MODE", raising=False)
    monkeypatch.setenv("VIRTUAL_PROTOTYPE_MAX_REVIEW_CYCLES", "1")
    monkeypatch.setattr(generation, "call_llm_json", fake_model)
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    response = app.test_client().post("/api/virtual-prototype/generate/stream", json={
        "architecture": physical_architecture(),
        "user_request": "Create a reviewed partial physical assembly.",
    })
    final = next(packet["data"] for packet in packets(response) if packet.get("type") == "final")
    assert final["status"] == "partial"
    assert final["can_commit"] is True
    assert final["virtual_prototype"]["parts"]
    assert final["diagnostics"]["commit_policy"] == "structurally_valid_partial_allowed"
    assert final["blockers"][0]["code"] == "ARCH.BATTERY_RESTRAINT_MISSING"


def test_reviewed_physical_blocker_is_not_replaced_by_backend_geometry(monkeypatch):
    def fake_model(**kwargs):
        purpose = str(kwargs.get("purpose") or "")
        if purpose == "virtual_prototype_constraint_planning":
            return json.dumps({"coordinate_contract": {"up_axis": "z"}, "instance_ledger": []})
        if purpose == "virtual_prototype_viewport":
            return json.dumps(candidate())
        if purpose.startswith("virtual_prototype_independent_review_"):
            return json.dumps({
                "verdict": "safe_patch",
                "summary": "The candidate still intersects its support plane.",
                "blocking_issues": [{
                    "code": "VP.SUPPORT_PLANE_OVERLAP",
                    "part_ids": ["prototype_enclosure"],
                    "message": "The generated part intersects its declared mounting surface.",
                }],
                "repair_instructions": ["Move the part onto the support face."],
                "remaining_advisories": [],
            })
        raise AssertionError(f"unexpected purpose {purpose}")

    monkeypatch.delenv("VIRTUAL_PROTOTYPE_GENERATION_MODE", raising=False)
    monkeypatch.setenv("VIRTUAL_PROTOTYPE_MAX_REVIEW_CYCLES", "1")
    monkeypatch.setattr(generation, "call_llm_json", fake_model)
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    response = app.test_client().post("/api/virtual-prototype/generate/stream", json={
        "architecture": physical_architecture(),
        "user_request": "Create a reviewed physical assembly.",
    })
    final = next(packet["data"] for packet in packets(response) if packet.get("type") == "final")
    assert final["can_commit"] is False
    assert final["can_preview"] is True
    assert final["status"] == "partial"
    assert final["diagnostics"]["commit_policy"] == "blocked_by_reviewed_physical_geometry"
    assert final["diagnostics"]["backend_geometry_generation"] is False
    assert final["diagnostics"]["physical_review_issues"][0]["code"] == "VP.SUPPORT_PLANE_OVERLAP"

def test_streamed_progress_reports_real_elapsed_time(monkeypatch):
    clock = iter(range(100, 160, 2))
    monkeypatch.setattr(generation.time, "monotonic", lambda: next(clock))

    def fake_model(**kwargs):
        if kwargs.get("purpose") == "virtual_prototype_constraint_planning":
            return json.dumps({"coordinate_contract": {"up_axis": "z"}, "instance_ledger": []})
        if kwargs.get("purpose") == "virtual_prototype_viewport":
            return json.dumps(candidate())
        return json.dumps({
            "verdict": "pass",
            "summary": "Candidate is physically coherent.",
            "blocking_issues": [],
            "repair_instructions": [],
            "remaining_advisories": [],
        })

    monkeypatch.setattr(generation, "call_llm_json", fake_model)
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    response = app.test_client().post("/api/virtual-prototype/generate/stream", json={
        "architecture": physical_architecture(),
        "user_request": "Create a physical assembly.",
    })
    progress_packets = [packet["event"] for packet in packets(response) if packet.get("type") == "progress"]
    assert progress_packets
    assert any(event["elapsed"] > 0 for event in progress_packets)
    assert progress_packets[-1]["elapsed"] >= progress_packets[0]["elapsed"]


def test_rover_compiler_generates_blanket_supports_and_non_overlapping_sensor_datums():
    from architecture.virtual_prototype import derive_virtual_prototype, validate_virtual_prototype

    architecture = {
        "title": "Indoor delivery rover — constrained baseline",
        "summary": "Four-wheel indoor rover with front and side ranging.",
        "components": [
            {"id": "rover_chassis", "label": "Payload chassis and enclosure", "type": "Mechanical Structure", "layer": "mechanical"},
            {"id": "battery", "label": "24 V battery", "type": "Power Source", "layer": "power"},
            {"id": "main_fuse", "label": "Main fuse", "type": "Passive", "layer": "power"},
            {"id": "distribution", "label": "Protected power distribution", "type": "Power Distribution", "layer": "power"},
            {"id": "contactor", "label": "Motor power contactor", "type": "Driver", "layer": "power", "role": "Emergency motor-power isolation"},
            {"id": "logic_buck", "label": "5 V logic regulator", "type": "Regulator", "layer": "power"},
            {"id": "controller", "label": "STM32F405 controller", "type": "Controller", "layer": "compute"},
            {"id": "companion", "label": "Fiducial companion computer", "type": "Computer", "layer": "compute"},
            {"id": "camera", "label": "Fiducial camera", "type": "Sensor", "layer": "sensor"},
            {"id": "imu", "label": "I2C IMU", "type": "Sensor", "layer": "sensor"},
            {"id": "front_left_tof", "label": "Front-left ToF", "type": "Sensor", "layer": "sensor"},
            {"id": "front_right_tof", "label": "Front-right ToF", "type": "Sensor", "layer": "sensor"},
            {"id": "side_left_tof", "label": "Side-left ToF", "type": "Sensor", "layer": "sensor"},
            {"id": "side_right_tof", "label": "Side-right ToF", "type": "Sensor", "layer": "sensor"},
            {"id": "left_driver", "label": "Left dual motor driver", "type": "Driver", "layer": "actuator"},
            {"id": "right_driver", "label": "Right dual motor driver", "type": "Driver", "layer": "actuator"},
            {"id": "left_front_motor", "label": "Left-front encoder gearmotor", "type": "Actuator", "layer": "actuator"},
            {"id": "left_rear_motor", "label": "Left-rear encoder gearmotor", "type": "Actuator", "layer": "actuator"},
            {"id": "right_front_motor", "label": "Right-front encoder gearmotor", "type": "Actuator", "layer": "actuator"},
            {"id": "right_rear_motor", "label": "Right-rear encoder gearmotor", "type": "Actuator", "layer": "actuator"},
            {"id": "wheel", "label": "150 mm rubber wheel", "type": "Mechanical Load", "layer": "mechanical", "quantity": 4},
            {"id": "estop", "label": "Dual-NC emergency stop", "type": "Connector", "layer": "power"},
        ],
        "materials": [],
        "connections": [],
        "system_map": {"nodes": [], "relationships": []},
    }

    prototype = derive_virtual_prototype(architecture)
    validation = validate_virtual_prototype(prototype, architecture=architecture)
    assert validation["errors"] == []

    parts = prototype["parts"]
    profiles = [part.get("metadata", {}).get("visual_profile") for part in parts]
    assert profiles.count("service_deck") == 1
    assert profiles.count("motor_bracket") == 4
    assert profiles.count("wheel_hub") == 4
    assert profiles.count("sensor_rail") == 3
    assert profiles.count("emergency_stop") == 1

    by_component = {
        source_id: part
        for part in parts
        for source_id in part.get("source_component_ids", [])
        if source_id in {"front_left_tof", "front_right_tof", "contactor", "estop"}
    }
    front_left = by_component["front_left_tof"]
    front_right = by_component["front_right_tof"]
    assert front_left["parent_id"] == front_right["parent_id"] == "prototype_derived_front_sensor_rail"
    assert front_left["transform"]["position"]["y"] == -front_right["transform"]["position"]["y"]
    assert front_left["transform"]["position"]["y"] != 0
    assert by_component["contactor"].get("metadata", {}).get("visual_profile") != "emergency_stop"
    assert by_component["estop"].get("metadata", {}).get("service_access") == "externally_accessible"


def test_default_fresh_rover_generation_always_calls_the_model(monkeypatch):
    from pathlib import Path
    from architecture.virtual_prototype import derive_virtual_prototype

    architecture = json.loads(Path(__file__).with_name("fixtures").joinpath("rover_138_architecture.json").read_text(encoding="utf-8"))
    authored = derive_virtual_prototype(architecture)
    calls = []

    def fake_model(**kwargs):
        purpose = str(kwargs.get("purpose") or "")
        calls.append(purpose)
        if purpose == "virtual_prototype_constraint_planning":
            return json.dumps({"coordinate_contract": {"up_axis": "z"}, "instance_ledger": []})
        if purpose == "virtual_prototype_viewport":
            return json.dumps(authored)
        return json.dumps({
            "verdict": "pass",
            "summary": "Candidate is physically coherent.",
            "blocking_issues": [],
            "repair_instructions": [],
            "remaining_advisories": [],
        })

    monkeypatch.delenv("VIRTUAL_PROTOTYPE_GENERATION_MODE", raising=False)
    monkeypatch.setattr(generation, "call_llm_json", fake_model)
    app = Flask(__name__)
    app.register_blueprint(generation.virtual_prototype_generation_bp, url_prefix="/api")
    response = app.test_client().post("/api/virtual-prototype/generate/stream", json={
        "architecture": architecture,
        "user_request": "Create the indoor rover prototype.",
    })
    final = next(packet["data"] for packet in packets(response) if packet.get("type") == "final")
    assert final["can_commit"] is True
    assert final["diagnostics"]["generation_mode"] == "ai_generated_reviewed"
    assert final["diagnostics"]["backend_geometry_generation"] is False
    assert final["diagnostics"]["model_calls"] == 2
    assert calls[:2] == ["virtual_prototype_constraint_planning", "virtual_prototype_viewport"]
    assert final["validation"]["errors"] == []
