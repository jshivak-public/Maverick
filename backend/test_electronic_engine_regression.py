from __future__ import annotations

from copy import deepcopy
import random

import pytest

from architecture.electronic_engine import run_electronic_engine
from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
from architecture_test_fixtures.motifs import compile_archetype
from architecture_test_fixtures.mutations import compile_mutation
from test_architecture_validation import (
    drone_architecture,
    iphone_speaker_architecture,
    weather_station_architecture,
)


PUBLIC_BUCKETS = (
    "structural_blockers",
    "verification_items",
    "build_time_tests",
    "advisories",
    "informational",
)


def _spec_with(**criteria):
    return next(
        spec for spec in ARCHETYPE_SPECS
        if all(getattr(spec, key) == value for key, value in criteria.items())
    )


def _issue_ids(result, bucket="structural_blockers"):
    return {issue["id"] for issue in result[bucket]}


def _rename_and_reorder(architecture, seed):
    graph = deepcopy(architecture)
    rng = random.Random(seed)

    components = list(graph.get("components") or [])
    component_ids = [str(component["id"]) for component in components]
    shuffled_ids = component_ids[:]
    rng.shuffle(shuffled_ids)
    component_map = {
        old: f"unit_{index + 1}_{shuffled_ids[index]}"
        for index, old in enumerate(component_ids)
    }

    interface_map = {}
    for component_index, component in enumerate(components):
        old_component_id = str(component["id"])
        component["id"] = component_map[old_component_id]
        component["label"] = component["name"] = f"Renamed unit {component_index + 1}"
        for interface_index, interface in enumerate(component.get("typed_interfaces") or []):
            old_interface_id = str(interface["id"])
            new_interface_id = f"port_{component_index + 1}_{interface_index + 1}"
            interface_map[old_interface_id] = new_interface_id
            interface["id"] = new_interface_id
            interface["component_id"] = component["id"]

    connections = list(graph.get("connections") or [])
    connection_map = {
        str(connection["id"]): f"edge_{index + 1}"
        for index, connection in enumerate(connections)
    }
    net_values = {
        str(value)
        for connection in connections
        for value in (connection.get("net_id"), connection.get("bus_id"))
        if value not in (None, "")
    }
    net_map = {value: f"network_{index + 1}" for index, value in enumerate(sorted(net_values))}

    for connection in connections:
        old_connection_id = str(connection["id"])
        connection["id"] = connection_map[old_connection_id]
        for key in ("from", "source_component_id"):
            if str(connection.get(key) or "") in component_map:
                connection[key] = component_map[str(connection[key])]
        for key in ("to", "target_component_id"):
            if str(connection.get(key) or "") in component_map:
                connection[key] = component_map[str(connection[key])]
        for key in ("from_interface_id", "source_interface_id"):
            if str(connection.get(key) or "") in interface_map:
                connection[key] = interface_map[str(connection[key])]
        for key in ("to_interface_id", "target_interface_id"):
            if str(connection.get(key) or "") in interface_map:
                connection[key] = interface_map[str(connection[key])]
        for key in ("net_id", "bus_id", "target_net_id"):
            if str(connection.get(key) or "") in net_map:
                connection[key] = net_map[str(connection[key])]

    for component in components:
        for interface in component.get("typed_interfaces") or []:
            for key in ("net_id", "bus_id"):
                if str(interface.get(key) or "") in net_map:
                    interface[key] = net_map[str(interface[key])]

    for net in graph.get("nets") or []:
        if str(net.get("id") or "") in net_map:
            net["id"] = net_map[str(net["id"])]
        if str(net.get("bus_id") or "") in net_map:
            net["bus_id"] = net_map[str(net["bus_id"])]
        for key, mapping in (
            ("member_connection_ids", connection_map),
            ("connection_ids", connection_map),
            ("component_ids", component_map),
            ("interface_ids", interface_map),
        ):
            net[key] = [mapping.get(str(value), value) for value in net.get(key) or []]

    for step in graph.get("workflow_steps") or []:
        step["component_ids"] = [
            component_map.get(str(value), value) for value in step.get("component_ids") or []
        ]
    for test in graph.get("build_time_tests") or []:
        if str(test.get("subject_id") or "") in component_map:
            test["subject_id"] = component_map[str(test["subject_id"])]

    rng.shuffle(components)
    rng.shuffle(connections)
    rng.shuffle(graph.get("materials") or [])
    rng.shuffle(graph.get("nets") or [])
    graph["components"] = components
    graph["connections"] = connections
    return graph


@pytest.mark.parametrize("spec", ARCHETYPE_SPECS, ids=lambda spec: spec.slug)
def test_all_75_canonical_architectures_have_zero_structural_blockers(spec):
    result = run_electronic_engine(compile_archetype(spec))

    assert result["structural_blockers"] == []
    assert result["status"] in {
        "needs_verification", "ready_for_build_checks", "buildable_draft"
    }
    assert result["architecture"]["design_status"] == result["status"]
    assert result["architecture"]["nets"]

    owners = {
        interface["id"]: component["id"]
        for component in result["architecture"]["components"]
        for interface in component.get("typed_interfaces") or []
    }
    for connection in result["architecture"]["connections"]:
        assert owners.get(connection["source_interface_id"]) == connection["source_component_id"]
        if not connection.get("target_net_id"):
            assert owners.get(connection["target_interface_id"]) == connection["target_component_id"]


@pytest.mark.parametrize("spec", ARCHETYPE_SPECS, ids=lambda spec: spec.slug)
def test_all_75_single_fault_mutations_emit_expected_rule_and_bucket(spec):
    case = compile_mutation(spec)
    result = run_electronic_engine(case.architecture)

    matches = [
        issue for issue in result[case.expectation.bucket]
        if issue["id"] == case.expectation.rule_id
    ]
    assert matches, (
        case.id,
        case.expectation,
        [(bucket, [issue["id"] for issue in result[bucket]]) for bucket in PUBLIC_BUCKETS],
    )
    assert all(issue["rule_id"] == case.expectation.rule_id for issue in matches)
    assert result["status"] == "needs_structural_fix"


@pytest.mark.parametrize("spec", ARCHETYPE_SPECS, ids=lambda spec: spec.slug)
def test_all_75_canonicals_are_rename_reorder_and_id_invariant(spec):
    transformed = _rename_and_reorder(compile_archetype(spec), seed=7919)
    result = run_electronic_engine(transformed)

    assert result["structural_blockers"] == []


def test_engine_envelope_and_repair_provenance_contract():
    result = run_electronic_engine(weather_station_architecture())

    assert set(("architecture", "issues", "status", "design_status", *PUBLIC_BUCKETS)) <= set(result)
    assert result["status"] == result["design_status"]
    assert result["informational_items"] == result["informational"]
    assert result["pipeline"] == [
        "normalize", "deterministic_repair", "normalize_after_repair", "validate", "design_gate"
    ]
    assert any(record["rule"] == "REPAIR.SPLIT_COMBINED_POWER_RETURN" for record in result["repair_log"])
    for record in result["repair_log"]:
        assert {
            "original_value", "repaired_value", "rule", "confidence", "changed_buildability"
        } <= set(record)
    repair_ids = {record["id"] for record in result["repair_log"]}
    assert all(
        provenance_id in repair_ids
        for connection in result["architecture"]["connections"]
        for provenance_id in connection.get("repair_provenance") or []
    )


def test_sparse_legacy_edge_without_id_is_normalized_and_split_safely():
    raw = {
        "components": [
            {"id": "source", "label": "5V regulated source", "type": "Power Source", "voltage": "5V", "interfaces": ["Power"], "pins": ["5V", "GND"]},
            {"id": "load", "label": "5V display load", "type": "Display", "voltage": "5V", "interfaces": ["Power"], "pins": ["VCC", "GND"]},
        ],
        "connections": [
            {"from": "source", "to": "load", "label": "5V power pair", "interface": "Power", "wire_kind": "power", "from_pin": "5V/GND", "to_pin": "VCC/GND"},
        ],
    }
    result = run_electronic_engine(raw)

    assert result["structural_blockers"] == []
    classifications = {edge["classification"] for edge in result["architecture"]["connections"]}
    assert {"positive_power", "ground"} <= classifications
    assert any(record["rule"] == "REPAIR.SPLIT_COMBINED_POWER_RETURN" for record in result["repair_log"])


@pytest.mark.parametrize(
    "factory",
    [weather_station_architecture, iphone_speaker_architecture, drone_architecture],
    ids=["weather_station", "iphone_speaker", "drone"],
)
def test_existing_production_shaped_valid_architectures_have_no_false_blockers(factory):
    result = run_electronic_engine(factory())
    assert result["structural_blockers"] == []


def test_power_only_usb_does_not_invoke_usb_data_invariants():
    result = run_electronic_engine(weather_station_architecture())
    assert not (_issue_ids(result) & {
        "USB.MISSING_DPLUS", "USB.MISSING_DMINUS", "USB.MISSING_VBUS", "USB.MISSING_GND"
    })


def test_microsd_missing_sck_is_a_structural_blocker():
    spec = _spec_with(slug="spi_microsd_sensor_logger")
    result = run_electronic_engine(compile_mutation(spec).architecture)
    assert "SPI.MISSING_SCK" in _issue_ids(result)


def test_blade_fuse_does_not_trigger_motion_or_mechanical_rules():
    spec = next(spec for spec in ARCHETYPE_SPECS if "blade_fuse" in spec.features)
    result = run_electronic_engine(compile_archetype(spec))
    fuse_issues = [
        issue for issue in result["issues"]
        if "fuse" in issue.get("subject_id", "")
    ]
    assert not any(
        "motion" in issue["message"].lower() or "mechanical" in issue["message"].lower()
        for issue in fuse_issues
    )


def test_battery_holder_is_not_an_energy_source():
    spec = next(spec for spec in ARCHETYPE_SPECS if spec.mutation == "holder_without_battery")
    result = run_electronic_engine(compile_mutation(spec).architecture)
    assert {"SOURCE.HOLDER_WITHOUT_BATTERY", "POWER.NO_SOURCE"} <= _issue_ids(result)
    source = next(component for component in result["architecture"]["components"] if component["id"] == "source")
    assert "provides_power" not in source["capabilities"]


def test_dry_contact_requires_no_positive_supply():
    spec = next(spec for spec in ARCHETYPE_SPECS if "dry_contact" in spec.features)
    result = run_electronic_engine(compile_archetype(spec))
    endpoint = next(component for component in result["architecture"]["components"] if component["id"] == "endpoint")
    assert {"dry_contact", "passive"} <= set(endpoint["capabilities"])
    assert not {"consumes_power", "requires_positive_supply"} & set(endpoint["capabilities"])
    assert not any(
        issue["id"] == "POWER.MISSING_POSITIVE" and issue["subject_id"] == "endpoint"
        for issue in result["issues"]
    )


@pytest.mark.parametrize(
    ("mutation", "rule_id"),
    [
        ("series_capacity", "POWER.SERIES_CAPACITY"),
        ("parallel_overload", "POWER.PARALLEL_LOAD_EXCEEDED"),
    ],
)
def test_series_and_parallel_current_math_remain_distinct(mutation, rule_id):
    spec = next(spec for spec in ARCHETYPE_SPECS if spec.mutation == mutation)
    result = run_electronic_engine(compile_mutation(spec).architecture)
    assert rule_id in _issue_ids(result)


@pytest.mark.parametrize(
    ("mutation", "rule_id"),
    [
        ("driver_missing_power", "DRIVER.MISSING_POWER"),
        ("driver_missing_control", "DRIVER.MISSING_CONTROL"),
        ("driver_missing_output", "DRIVER.MISSING_OUTPUT"),
    ],
)
def test_driver_power_control_and_output_invariants(mutation, rule_id):
    spec = next(spec for spec in ARCHETYPE_SPECS if spec.mutation == mutation)
    result = run_electronic_engine(compile_mutation(spec).architecture)
    assert rule_id in _issue_ids(result)


def test_optional_and_support_items_do_not_block_or_join_live_graph():
    graph = compile_archetype(ARCHETYPE_SPECS[0])
    graph["components"].extend([
        {
            "id": "optional_addon", "label": "Optional accessory", "type": "Sensor",
            "optional": True, "required": False, "capabilities": ["sensor", "optional_addon"],
            "interfaces": [], "typed_interfaces": [],
        },
        {
            "id": "protoboard", "label": "Assembly protoboard", "type": "Assembly Support",
            "support_only": True, "active": False, "capabilities": ["assembly_support"],
            "interfaces": ["Mechanical"], "pins": [],
        },
        {
            "id": "multimeter", "label": "Digital multimeter", "type": "Tool",
            "tool": True, "active": False, "capabilities": ["bench_tool"],
            "interfaces": ["Power"], "pins": ["probe"],
        },
    ])
    graph["connections"].append({
        "id": "tool_probe", "from": "multimeter", "to": "controller",
        "label": "Temporary measurement probe", "interface": "Power", "wire_kind": "power",
        "from_pin": "probe", "to_pin": "VCC", "description": "Build-time tool only",
    })

    result = run_electronic_engine(graph)
    assert result["structural_blockers"] == []
    assert not any(
        "multimeter" in {edge["source_component_id"], edge["target_component_id"]}
        for edge in result["architecture"]["connections"]
    )
    assert "LIVE_GRAPH.SUPPORT_COMPONENT" in _issue_ids(result, "informational")


def test_physical_workflow_action_remains_pending_until_evidence_is_recorded():
    graph = {
        "components": [],
        "connections": [],
        "workflow_steps": [{
            "id": "rail_test", "title": "Measure the 5V rail", "description": "Measure voltage before use",
            "status": "passed", "evidence": [],
        }],
    }
    pending = run_electronic_engine(graph)
    assert pending["status"] == "ready_for_build_checks"
    assert "BUILD_TEST.PENDING" in _issue_ids(pending, "build_time_tests")

    graph["workflow_steps"][0]["measurement_value"] = "5.01 V"
    recorded = run_electronic_engine(graph)
    assert recorded["build_time_tests"] == []
    assert recorded["status"] == "buildable_draft"


def _explicit_converter_graph(load_voltage="5V"):
    return {
        "components": [
            {
                "id": "source", "label": "Source", "type": "Power Source", "voltage": "48V misleading component text",
                "continuous_rating_a": 2.0,
                "typed_interfaces": [
                    {"id": "source_out", "name": "positive output", "kind": "resource", "direction": "output", "provided_properties": {"voltage": "12V"}},
                    {"id": "source_gnd", "name": "ground", "kind": "ground", "direction": "passive", "voltage_domain": 12.0},
                ],
            },
            {
                "id": "converter", "label": "Converter", "type": "Regulator", "voltage": "24V input, 9V output",
                "continuous_rating_a": 1.0,
                "typed_interfaces": [
                    {"id": "converter_vin", "name": "VIN", "kind": "resource", "direction": "input", "required_properties": {"voltage": "12V"}},
                    {"id": "converter_gnd", "name": "ground", "kind": "ground", "direction": "passive", "voltage_domain": 0.0},
                    {"id": "converter_vout", "name": "VOUT", "kind": "resource", "direction": "output", "provided_properties": {"voltage": "5V"}},
                ],
            },
            {
                "id": "load", "label": "Display load", "type": "Display", "voltage": "3.3V misleading component text",
                "current_requirements": {"continuous_a": 0.1},
                "typed_interfaces": [
                    {"id": "load_in", "name": "power input", "kind": "resource", "direction": "input", "required_properties": {"voltage": load_voltage}},
                    {"id": "load_gnd", "name": "ground", "kind": "ground", "direction": "passive", "voltage_domain": 0.0},
                ],
            },
        ],
        "connections": [
            {"id": "source_to_vin", "from": "source", "to": "converter", "classification": "positive_power", "wire_kind": "power", "from_interface_id": "source_out", "to_interface_id": "converter_vin"},
            {"id": "source_ground", "from": "source", "to": "converter", "classification": "ground", "wire_kind": "power", "label": "12V supply ground return", "from_interface_id": "source_gnd", "to_interface_id": "converter_gnd"},
            {"id": "vout_to_load", "from": "converter", "to": "load", "classification": "positive_power", "wire_kind": "power", "from_interface_id": "converter_vout", "to_interface_id": "load_in"},
            {"id": "load_ground", "from": "converter", "to": "load", "classification": "ground", "wire_kind": "power", "from_interface_id": "converter_gnd", "to_interface_id": "load_gnd"},
        ],
    }


def test_interface_voltage_precedes_component_text_and_separates_converter_sides():
    result = run_electronic_engine(_explicit_converter_graph())
    components = {component["id"]: component for component in result["architecture"]["components"]}
    converter_interfaces = {item["id"]: item for item in components["converter"]["typed_interfaces"]}

    assert converter_interfaces["converter_vin"]["voltage_domain"] == "12V"
    assert converter_interfaces["converter_vout"]["voltage_domain"] == "5V"
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in _issue_ids(result)
    assert not any(
        issue["id"] == "POWER.VOLTAGE_INCOMPATIBLE" and issue["subject_id"] in {"source_ground", "load_ground"}
        for issue in result["issues"]
    )


def test_converter_output_mismatch_isolated_from_valid_input_side():
    result = run_electronic_engine(_explicit_converter_graph(load_voltage="3.3V"))
    mismatches = [issue for issue in result["structural_blockers"] if issue["id"] == "POWER.VOLTAGE_INCOMPATIBLE"]
    assert [issue["subject_id"] for issue in mismatches] == ["vout_to_load"]


def test_converter_legacy_voltage_text_assigns_vin_and_vout_separately():
    result = run_electronic_engine({
        "components": [{
            "id": "converter", "label": "12V to 5V converter", "type": "Regulator",
            "voltage": "12V input, 5V output",
            "typed_interfaces": [
                {"id": "vin", "name": "VIN", "kind": "resource", "direction": "input"},
                {"id": "vout", "name": "VOUT", "kind": "resource", "direction": "output"},
            ],
        }],
        "connections": [],
    })
    interfaces = {
        interface["id"]: interface
        for interface in result["architecture"]["components"][0]["typed_interfaces"]
    }
    assert interfaces["vin"]["voltage_domain"] == 12.0
    assert interfaces["vout"]["voltage_domain"] == 5.0


@pytest.mark.parametrize(("target_logic", "expect_mismatch"), [("3.3V", False), ("5V", True)])
def test_interface_logic_voltage_precedes_component_supply_or_component_logic(target_logic, expect_mismatch):
    graph = {
        "components": [
            {
                "id": "controller", "label": "Controller", "type": "Controller", "self_powered": True,
                "voltage": "5V supply", "logic_voltage_v": 1.8,
                "typed_interfaces": [{"id": "control_out", "name": "control output", "kind": "control", "direction": "output", "logic_level": "3.3V"}],
            },
            {
                "id": "endpoint", "label": "Endpoint", "type": "Display", "self_powered": True,
                "voltage": "12V supply", "logic_voltage_v": 5.0,
                "typed_interfaces": [{"id": "control_in", "name": "control input", "kind": "control", "direction": "input", "required_properties": {"logic_level": target_logic}}],
            },
        ],
        "connections": [{
            "id": "logic_link", "from": "controller", "to": "endpoint", "classification": "control",
            "wire_kind": "data", "from_interface_id": "control_out", "to_interface_id": "control_in",
        }],
    }
    result = run_electronic_engine(graph)
    assert ("LOGIC.VOLTAGE_INCOMPATIBLE" in _issue_ids(result)) is expect_mismatch


def test_inferred_usb_protocol_is_removed_from_power_and_ground_resources():
    graph = {
        "components": [
            {"id": "source", "label": "USB wall supply", "type": "Power Source", "voltage": "5V", "interfaces": ["USB power"], "pins": ["5V", "GND"]},
            {"id": "load", "label": "Powered module", "type": "Display", "voltage": "5V", "interfaces": ["USB power"], "pins": ["VCC", "GND"]},
        ],
        "connections": [{
            "id": "usb_power_pair", "from": "source", "to": "load", "label": "USB 5V/GND power",
            "interface": "USB power", "kind": "resource", "wire_kind": "power", "from_pin": "5V/GND", "to_pin": "VCC/GND",
        }],
    }
    result = run_electronic_engine(graph)
    assert all(edge["protocol"] == "" for edge in result["architecture"]["connections"])
    assert all(
        interface["protocol"] == ""
        for component in result["architecture"]["components"]
        for interface in component["typed_interfaces"]
        if interface["interface_kind"] in {"power_source", "power_input", "ground"}
    )
    assert not _issue_ids(result) & {"USB.MISSING_DPLUS", "USB.MISSING_DMINUS", "USB.MISSING_VBUS", "USB.MISSING_GND"}


def test_passive_analog_audio_chain_does_not_require_generic_control():
    result = run_electronic_engine(iphone_speaker_architecture())
    assert not _issue_ids(result) & {"DRIVER.MISSING_CONTROL", "PWM.MISSING_CONTROL", "ANALOG.MISSING_SIGNAL"}
    speaker = next(component for component in result["architecture"]["components"] if component["id"] == "speaker_pair")
    assert "passive" in speaker["capabilities"]


def test_mislabeled_speaker_enclosure_normalizes_to_mechanical_only():
    result = run_electronic_engine({
        "components": [
            {
                "id": "speaker_driver", "label": "Raw 8 ohm speaker driver", "type": "Driver",
                "role": "Passive speaker load.", "interfaces": ["Speaker terminals"],
            },
            {
                "id": "speaker_box", "label": "Speaker box", "type": "Actuator",
                "role": "Mechanical enclosure only; holds the speaker and amplifier.",
                "interfaces": ["Mechanical"],
            },
        ],
        "connections": [{
            "id": "speaker_to_box", "from": "speaker_driver", "to": "speaker_box",
            "kind": "resource", "classification": "positive_power", "wire_kind": "power",
            "label": "Power to box", "from_pin": "speaker", "to_pin": "box",
        }],
    })
    enclosure = next(
        component for component in result["architecture"]["components"]
        if component["id"] == "speaker_box"
    )
    assert enclosure["normalized_category"] == "mechanical_structure"
    assert enclosure["mechanical_only"] is True
    assert not {"consumes_power", "requires_positive_supply", "requires_return"} & set(enclosure["capabilities"])
    edge = next(
        connection for connection in result["architecture"]["connections"]
        if connection["id"] == "speaker_to_box"
    )
    assert edge["classification"] == "mechanical"
    assert edge["wire_kind"] == "mechanical"
    owners = {
        interface["id"]: interface.get("interface_kind")
        for component in result["architecture"]["components"]
        for interface in component.get("typed_interfaces") or []
    }
    assert owners[edge["source_interface_id"]] == "mechanical"
    assert owners[edge["target_interface_id"]] == "mechanical"


def test_unresolved_bom_choice_is_verification_when_generic_topology_is_safe():
    result = run_electronic_engine({
        "materials": [{
            "id": "controller_choice", "name": "Controller module", "required": True,
            "selected_status": "uncertain", "alternatives": ["Controller A", "Controller B"],
            "safe_generic_graph": True,
        }],
        "components": [], "connections": [],
    })
    assert "BOM.UNRESOLVED_CHOICE" in _issue_ids(result, "verification_items")
    assert result["structural_blockers"] == []
    assert result["status"] == "needs_verification"


def test_unresolved_bom_choice_blocks_only_explicitly_incompatible_topologies():
    result = run_electronic_engine({
        "materials": [{
            "id": "driver_choice", "name": "Mutually exclusive driver", "required": True,
            "selected_status": "uncertain", "alternatives": ["Low-side MOSFET", "H-bridge"],
            "alternatives_require_different_topologies": True, "safe_generic_graph": False,
        }],
        "components": [], "connections": [],
    })
    assert "BOM.UNRESOLVED_CHOICE" in _issue_ids(result)
    assert result["status"] == "needs_structural_fix"
