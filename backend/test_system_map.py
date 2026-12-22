from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from architecture.electronic_engine import run_electronic_engine
from auditor import audit_architecture
from architecture.model_contract import model_contract_cache_key
from architecture.service import normalize_architecture_response, salvage_architecture_schema
from architecture.system_map import (
    SYSTEM_MAP_DOMAINS,
    normalize_or_derive_system_map,
    normalize_system_map,
    validate_system_map,
)
from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
from architecture_test_fixtures.motifs import compile_archetype


FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "system_map_delivery_rover.json"


def load_rover_fixture():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_valid_multidisciplinary_map_normalization_preserves_traceability_and_specs():
    fixture = load_rover_fixture()
    architecture = fixture["architecture"]
    raw = {
        "version": 1,
        "nodes": [
            {
                "id": "REQ Payload",
                "domain": "requirement",
                "kind": "performance requirement",
                "label": "Carry 20-pound payload",
                "summary": "Carry the requested load.",
                "specifications": {"minimum_payload_lb": 20},
                "requirement_ids": ["req_payload"],
                "source": "user",
            },
            {
                "id": "Battery Proxy",
                "domain": "electronics",
                "kind": "power source",
                "label": "Main battery",
                "related_component_ids": ["main_battery"],
            },
        ],
        "relationships": [
            {
                "id": "runtime battery",
                "from": "REQ Payload",
                "to": "Battery Proxy",
                "type": "selects",
                "label": "Requirement selects battery",
                "requirement_ids": ["req_payload"],
            }
        ],
    }
    normalized, diagnostics = normalize_system_map(
        raw,
        architecture=architecture,
        valid_requirement_ids={"req_payload"},
    )

    assert diagnostics["dropped_nodes"] == []
    assert [node["domain"] for node in normalized["nodes"]] == ["requirements", "electrical"]
    assert normalized["nodes"][0]["specifications"]["minimum_payload_lb"] == 20
    assert normalized["nodes"][1]["related_component_ids"] == ["main_battery"]
    assert normalized["relationships"][0]["from"] == "req_payload"
    assert normalized["relationships"][0]["to"] == "battery_proxy"


def test_first_class_multidomain_relationship_types_are_not_collapsed_to_dependencies():
    relationship_types = [
        "electrical_signal", "communication", "power", "return_path",
        "mechanical_mount", "thermal_interface", "airflow", "containment",
        "spatial_constraint", "safety_dependency", "software_dependency",
    ]
    raw = {
        "version": 1,
        "nodes": [
            {"id": "source", "domain": "electrical", "kind": "component", "label": "Source"},
            {"id": "target", "domain": "mechanical", "kind": "component", "label": "Target"},
        ],
        "relationships": [
            {
                "id": f"relation_{index}",
                "from": "source",
                "to": "target",
                "type": relationship_type,
                "label": relationship_type,
            }
            for index, relationship_type in enumerate(relationship_types)
        ],
    }

    normalized, diagnostics = normalize_system_map(raw)
    assert diagnostics["dropped_relationships"] == []
    assert [item["type"] for item in normalized["relationships"]] == relationship_types


def test_legacy_multidomain_relationship_names_migrate_without_losing_meaning():
    raw = {
        "version": 1,
        "nodes": [
            {"id": "compute", "domain": "electrical", "kind": "component", "label": "Compute"},
            {"id": "cooler", "domain": "mechanical", "kind": "component", "label": "Cooler"},
        ],
        "relationships": [
            {"id": "legacy_heat", "from": "compute", "to": "cooler", "type": "thermal_path"},
            {"id": "legacy_mount", "from": "cooler", "to": "compute", "type": "mechanical"},
            {"id": "legacy_ground", "from": "compute", "to": "cooler", "type": "ground"},
        ],
    }

    normalized, diagnostics = normalize_system_map(raw)
    assert diagnostics["dropped_relationships"] == []
    assert [item["type"] for item in normalized["relationships"]] == [
        "thermal_interface", "mechanical_mount", "return_path",
    ]


def test_missing_system_map_is_backward_compatible_and_derives_from_canonical_architecture():
    fixture = load_rover_fixture()
    system_map, diagnostics = normalize_or_derive_system_map(
        fixture["architecture"],
        planning_contract=fixture["planning_contract"],
    )

    assert diagnostics["fallback_used"] is True
    assert system_map["version"] == 1
    assert system_map["nodes"]
    assert {node["domain"] for node in system_map["nodes"]} == set(SYSTEM_MAP_DOMAINS)


def test_malformed_nodes_missing_endpoints_and_duplicate_ids_are_removed_safely():
    raw = {
        "nodes": [
            "bad",
            {"id": "same", "domain": "requirements", "kind": "requirement", "label": "A"},
            {"id": "same", "domain": "software", "kind": "module", "label": "Duplicate"},
            {"id": "ok", "domain": "firmware", "kind": "module", "label": "Valid module"},
        ],
        "relationships": [
            {"id": "missing", "from": "same", "to": "does_not_exist", "type": "requires", "label": "Invalid"},
            {"id": "valid", "from": "same", "to": "ok", "type": "implements", "label": "Valid"},
            {"id": "valid-copy", "from": "same", "to": "ok", "type": "implements", "label": "Valid"},
        ],
    }
    normalized, diagnostics = normalize_system_map(raw)

    assert len(normalized["nodes"]) == 2
    assert diagnostics["duplicate_node_ids"] == ["same"]
    assert len(normalized["relationships"]) == 1
    assert diagnostics["dropped_relationships"][0]["reason"] == "Missing normalized endpoint."


def test_duplicate_electrical_proxy_nodes_merge_to_one_canonical_reference():
    architecture = {"components": [{"id": "controller"}]}
    raw = {
        "nodes": [
            {"id": "controller_a", "domain": "electrical", "kind": "controller", "label": "Controller", "related_component_ids": ["controller"]},
            {"id": "controller_b", "domain": "electronics", "kind": "controller", "label": "Same controller", "related_component_ids": ["controller"]},
            {"id": "software", "domain": "software", "kind": "module", "label": "Control software"},
        ],
        "relationships": [
            {"id": "control", "from": "software", "to": "controller_b", "type": "controls", "label": "Runs on"}
        ],
    }
    normalized, diagnostics = normalize_system_map(raw, architecture=architecture)

    electrical = [node for node in normalized["nodes"] if node["domain"] == "electrical"]
    assert len(electrical) == 1
    assert normalized["relationships"][0]["to"] == "controller_a"
    assert any("Merged duplicate electrical proxy" in note for note in diagnostics["notes"])


def test_invalid_requirement_and_component_references_are_diagnostics_not_electronic_blockers():
    raw = {
        "nodes": [
            {
                "id": "sw",
                "domain": "software",
                "kind": "module",
                "label": "Safety software",
                "related_component_ids": ["missing_controller"],
                "requirement_ids": ["missing_requirement"],
                "verification_status": "specification_only",
                "unresolved_questions": ["Needs hardware-in-the-loop testing."],
            }
        ],
        "relationships": [],
    }
    normalized, diagnostics = normalize_system_map(
        raw,
        architecture={"components": [{"id": "real_controller"}]},
        valid_requirement_ids={"real_requirement"},
    )
    validation = validate_system_map(
        normalized,
        architecture={"components": [{"id": "real_controller"}]},
        planning_contract={"requirements": [{"id": "real_requirement"}]},
    )

    assert diagnostics["invalid_electrical_references"]
    assert diagnostics["invalid_requirement_references"]
    assert all(issue["severity"] in {"verification", "advisory", "informational"} for issue in validation["issues"])
    assert "structural_blockers" not in validation


def test_system_map_has_no_effect_on_electronic_validation_results():
    baseline_architecture = compile_archetype(ARCHETYPE_SPECS[0])
    with_map = deepcopy(baseline_architecture)
    first_component_id = str(with_map["components"][0]["id"])
    with_map["system_map"] = {
        "version": 1,
        "nodes": [
            {"id": "req", "domain": "requirements", "kind": "requirement", "label": "Keep working"},
            {"id": "proxy", "domain": "electrical", "kind": "component", "label": "Canonical proxy", "related_component_ids": [first_component_id]},
            {"id": "sw", "domain": "software", "kind": "module", "label": "Logical module"},
        ],
        "relationships": [
            {"id": "rel", "from": "req", "to": "proxy", "type": "constrains", "label": "Requirement trace"},
            {"id": "rel2", "from": "sw", "to": "proxy", "type": "controls", "label": "Logical dependency"},
        ],
    }

    baseline = run_electronic_engine(baseline_architecture)
    mapped = run_electronic_engine(with_map)

    assert mapped["status"] == baseline["status"]
    for bucket in ("structural_blockers", "verification_items", "build_time_tests", "advisories", "informational"):
        assert [issue["id"] for issue in mapped[bucket]] == [issue["id"] for issue in baseline[bucket]]


def test_delivery_rover_golden_path_contains_quantitative_four_lane_traceability():
    fixture = load_rover_fixture()
    system_map, diagnostics = normalize_or_derive_system_map(
        fixture["architecture"],
        planning_contract=fixture["planning_contract"],
    )
    nodes = system_map["nodes"]
    relationships = system_map["relationships"]
    by_id = {node["id"]: node for node in nodes}
    domain_pairs = {(by_id[rel["from"]]["domain"], by_id[rel["to"]]["domain"]) for rel in relationships}
    labels = "\n".join(rel["label"].lower() for rel in relationships)

    assert diagnostics["node_count"] <= 24
    assert diagnostics["relationship_count"] <= 36
    assert {node["domain"] for node in nodes} == set(SYSTEM_MAP_DOMAINS)
    assert any(node["specifications"].get("minimum_payload_lb") == 20 for node in nodes)
    assert any(node["specifications"].get("minimum_runtime_hours") == 2 for node in nodes)
    assert any(node["specifications"].get("maximum_cost_usd") == 1000 for node in nodes)
    assert any(node["domain"] == "mechanical" and "chassis" in node["label"].lower() for node in nodes)
    assert all(
        component_id in {component["id"] for component in fixture["architecture"]["components"]}
        for node in nodes if node["domain"] == "electrical"
        for component_id in node["related_component_ids"]
    )
    assert any(node["domain"] == "software" and "safety" in node["label"].lower() for node in nodes)
    assert ("requirements", "mechanical") in domain_pairs
    assert ("requirements", "electrical") in domain_pairs
    assert ("requirements", "software") in domain_pairs
    assert "e-stop removes drive power" in labels
    assert "e-stop forces a safe software state" in labels
    assert "runtime drives battery capacity" in labels
    assert "motor selection drives driver current requirement" in labels
    assert "wheel diameter configures odometry" in labels


def test_partial_model_map_is_augmented_only_for_missing_domains():
    fixture = load_rover_fixture()
    partial = {
        "version": 1,
        "nodes": [
            {"id": "req_payload", "domain": "requirements", "kind": "performance_requirement", "label": "Carry 20 pounds", "requirement_ids": ["req_payload"]},
            {"id": "battery_display", "domain": "electrical", "kind": "power_source", "label": "Selected battery", "related_component_ids": ["main_battery"]},
        ],
        "relationships": [],
    }
    system_map, diagnostics = normalize_or_derive_system_map(
        fixture["architecture"],
        raw_map=partial,
        planning_contract=fixture["planning_contract"],
    )

    assert diagnostics["fallback_used"] is False
    assert set(diagnostics["augmented_domains"]) == {"mechanical", "software"}
    assert {node["domain"] for node in system_map["nodes"]} == set(SYSTEM_MAP_DOMAINS)
    assert sum("main_battery" in node["related_component_ids"] for node in system_map["nodes"]) == 1


def test_schema_salvage_preserves_optional_system_map_unchanged():
    system_map = {
        "version": 1,
        "nodes": [{"id": "req", "domain": "requirements", "kind": "requirement", "label": "A requirement"}],
        "relationships": [],
    }
    parsed = {
        "mode": "architecture",
        "message": "ok",
        "questions": [],
        "architecture": {
            "materials": [],
            "components": [],
            "connections": [],
            "workflow_steps": ["Build it"],
            "validation_requirements": [],
            "system_map": deepcopy(system_map),
        },
    }

    salvaged = salvage_architecture_schema(parsed)
    assert salvaged["architecture"]["system_map"] == system_map



def test_production_normalization_path_attaches_map_without_creating_electronic_blockers():
    fixture = load_rover_fixture()
    architecture = {
        **deepcopy(fixture["architecture"]),
        "difficulty": "Intermediate",
        "estimated_build_time": "2 days",
        "assumptions": [],
        "materials": [],
        "workflow_steps": [],
        "safety_notes": [],
        "next_steps": [],
        "validation_requirements": [],
        "planning_contract": deepcopy(fixture["planning_contract"]),
    }
    result = normalize_architecture_response({
        "mode": "architecture",
        "message": "Delivery rover draft.",
        "questions": [],
        "architecture": architecture,
    })
    normalized = result["architecture"]

    assert {node["domain"] for node in normalized["system_map"]["nodes"]} == set(SYSTEM_MAP_DOMAINS)
    assert normalized["system_map_validation"]["valid"] is True
    assert normalized.get("structural_blockers", []) == []
    assert not any(
        str(issue.get("id") or "").startswith("SYSTEM_MAP.")
        for issue in normalized.get("structural_blockers", [])
        if isinstance(issue, dict)
    )

def test_cache_key_default_version_invalidates_pre_system_map_contracts():
    current = model_contract_cache_key("build a rover", {})
    legacy = model_contract_cache_key("build a rover", {}, planner_version="model_contract_v2")
    assert current != legacy


def test_temperature_fan_map_stays_small_and_does_not_invent_rover_modules():
    architecture = {
        "title": "Temperature-controlled fan",
        "summary": "A sensor-controlled cooling fan.",
        "components": [
            {"id": "enclosure", "label": "Fan enclosure", "type": "Mechanical Structure", "role": "Protects the fan."},
            {"id": "temperature_sensor", "label": "Temperature sensor", "type": "Sensor", "role": "Measures temperature."},
            {"id": "controller", "label": "Fan controller", "type": "Controller", "role": "Controls fan speed."},
            {"id": "fan", "label": "Cooling fan", "type": "Actuator", "role": "Moves air."},
        ],
        "connections": [],
    }
    plan = {"requirements": [{"id": "req_temperature", "description": "Control fan speed from measured temperature.", "required": True}]}
    system_map, _ = normalize_or_derive_system_map(architecture, planning_contract=plan)
    text = " ".join(node["label"].lower() for node in system_map["nodes"])

    assert len(system_map["nodes"]) < 12
    assert "navigation" not in text
    assert "odometry" not in text
    assert "obstacle" not in text
    assert any(
        next(node for node in system_map["nodes"] if node["id"] == relationship["from"])["domain"]
        != next(node for node in system_map["nodes"] if node["id"] == relationship["to"])["domain"]
        for relationship in system_map["relationships"]
    )


def test_passive_guitar_volume_pedal_has_no_unnecessary_software_lane():
    architecture = {
        "title": "Passive guitar volume pedal",
        "summary": "A passive potentiometer-based audio attenuator.",
        "components": [
            {"id": "pedal_enclosure", "label": "Pedal enclosure and treadle", "type": "Mechanical Structure", "role": "Moves the potentiometer mechanically."},
            {"id": "audio_pot", "label": "Audio taper potentiometer", "type": "Passive", "role": "Attenuates the guitar signal."},
            {"id": "input_jack", "label": "Input jack", "type": "Connector", "role": "Accepts guitar input."},
            {"id": "output_jack", "label": "Output jack", "type": "Connector", "role": "Sends attenuated output."},
        ],
        "connections": [],
    }
    plan = {"requirements": [{"id": "req_passive", "description": "Adjust guitar volume without powered electronics.", "required": True}]}
    system_map, _ = normalize_or_derive_system_map(architecture, planning_contract=plan)

    assert "software" not in {node["domain"] for node in system_map["nodes"]}
    assert not any("controller" in node["label"].lower() for node in system_map["nodes"])
    node_by_id = {node["id"]: node for node in system_map["nodes"]}
    assert any(
        {node_by_id[relationship["from"]]["domain"], node_by_id[relationship["to"]]["domain"]}
        == {"mechanical", "electrical"}
        for relationship in system_map["relationships"]
    )


def test_architecture_auditor_refreshes_stale_electrical_proxy_metadata():
    fixture = load_rover_fixture()
    architecture = deepcopy(fixture["architecture"])
    architecture["planning_contract"] = deepcopy(fixture["planning_contract"])
    architecture["system_map"] = {
        "version": 1,
        "nodes": [
            {
                "id": "battery_proxy",
                "domain": "electrical",
                "kind": "power_source",
                "label": "Old battery label",
                "summary": "Stale description",
                "related_component_ids": ["main_battery"],
            },
            {
                "id": "req_runtime",
                "domain": "requirements",
                "kind": "performance_requirement",
                "label": "Two-hour runtime",
                "requirement_ids": ["req_runtime"],
            },
        ],
        "relationships": [
            {
                "id": "runtime_to_battery",
                "from": "req_runtime",
                "to": "battery_proxy",
                "type": "selects",
                "label": "Runtime selects battery",
            }
        ],
    }

    audited = audit_architecture(architecture, design_revision=1)["architecture"]
    proxy = next(
        node for node in audited["system_map"]["nodes"]
        if "main_battery" in node.get("related_component_ids", [])
    )

    assert proxy["label"] == "Main battery pack"
    assert "two-hour runtime" in proxy["summary"].lower()
    assert audited["system_map_validation"]["valid"] is True
