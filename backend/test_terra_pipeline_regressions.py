"""Targeted regressions for the GPT-5.6 Terra production-path fixes."""

from __future__ import annotations

import inspect

from architecture import service
from architecture.electronic_engine import run_electronic_engine
from architecture.electronic_model import normalize_electronic_architecture
from architecture.electronic_rules import validate_electronic_architecture


def _rule_ids(issues):
    return {str(issue.get("rule_id") or issue.get("id") or "") for issue in issues}


def test_short_interface_references_resolve_and_dshot_satisfies_motor_control():
    architecture = {
        "components": [
            {
                "id": "flight_controller",
                "label": "F405 flight controller",
                "type": "Controller",
                "voltage": "5V",
                "interfaces": [
                    {
                        "id": "flight_controller_control_motor_outputs",
                        "name": "motor outputs",
                        "interface_kind": "control",
                        "direction": "output",
                    }
                ],
            },
            {
                "id": "esc",
                "label": "4-in-1 ESC",
                "type": "Driver",
                "voltage": "5V control",
                "interfaces": [
                    {
                        "id": "esc_control_signal_inputs",
                        "name": "signal inputs",
                        "interface_kind": "control",
                        "direction": "input",
                    }
                ],
            },
        ],
        "connections": [
            {
                "id": "fc_to_esc",
                "from": "flight_controller",
                "to": "esc",
                "from_interface_id": "motor_outputs",
                "to_interface_id": "signal_inputs",
                "from_pin": "M1-M4",
                "to_pin": "S1-S4",
                "interface": "DShot motor control",
                "wire_kind": "signal",
                "kind": "control",
            }
        ],
    }

    normalized = normalize_electronic_architecture(architecture)
    connection = normalized["connections"][0]
    component_interfaces = {
        component["id"]: {item["id"] for item in component["typed_interfaces"]}
        for component in normalized["components"]
    }

    assert connection["source_interface_id"] in component_interfaces["flight_controller"]
    assert connection["target_interface_id"] in component_interfaces["esc"]

    issues = validate_electronic_architecture(normalized)
    rule_ids = _rule_ids(issues)
    assert "GRAPH.INVALID_INTERFACE_ENDPOINT" not in rule_ids
    assert "PWM.MISSING_CONTROL" not in rule_ids


def test_per_interface_voltage_ranges_accept_4s_into_3_to_6s_chain():
    raw = {
        "components": [
            {
                "id": "battery",
                "label": "4S LiPo",
                "type": "Power Source",
                "layer": "power",
                "voltage": "14.8V nominal; 16.8V maximum",
                "interfaces": ["XT60 output"],
                "pins": ["XT60 +", "XT60 -"],
            },
            {
                "id": "esc",
                "label": "3-6S ESC",
                "type": "Driver",
                "layer": "actuator",
                "voltage": "3-6S VBAT; 12.6-25.2V input",
                "interfaces": ["VBAT input", "FC harness"],
                "pins": ["VBAT+", "GND", "FC VBAT", "FC GND"],
            },
            {
                "id": "fc",
                "label": "F405 flight controller",
                "type": "Controller",
                "layer": "compute",
                "voltage": "Raw 3-6S VBAT input; regulated 5V output",
                "interfaces": ["VBAT input", "5V receiver supply"],
                "pins": ["VBAT", "GND", "5V"],
            },
        ],
        "connections": [
            {
                "id": "battery_to_esc",
                "from": "battery",
                "to": "esc",
                "from_interface_id": "xt60_output",
                "to_interface_id": "vbat_input",
                "from_pin": "XT60 +",
                "to_pin": "VBAT+",
                "label": "VBAT positive",
                "wire_kind": "power",
                "kind": "resource",
            },
            {
                "id": "esc_to_fc",
                "from": "esc",
                "to": "fc",
                "from_interface_id": "fc_harness_vbat",
                "to_interface_id": "vbat_input",
                "from_pin": "FC VBAT",
                "to_pin": "VBAT",
                "label": "VBAT to FC",
                "wire_kind": "power",
                "kind": "resource",
            },
        ],
        "materials": [],
        "workflow_steps": [],
        "validation_requirements": [],
    }

    normalized = service.normalize_architecture_response({
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": raw,
    })
    result = run_electronic_engine(normalized["architecture"])
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in _rule_ids(result["issues"])


def test_external_self_powered_transmitter_is_not_put_on_drone_power_graph():
    architecture = {
        "components": [
            {
                "id": "transmitter",
                "label": "Pilot Radio Transmitter",
                "type": "Communication",
                "category": "External Interface",
                "selected_status": "external",
                "voltage": "Internal battery powered",
                "interfaces": ["2.4GHz ExpressLRS air link"],
            },
            {
                "id": "receiver",
                "label": "ELRS Receiver",
                "type": "Communication",
                "voltage": "5V input",
                "interfaces": ["2.4GHz ExpressLRS air link"],
            },
        ],
        "connections": [
            {
                "id": "radio_link",
                "from": "transmitter",
                "to": "receiver",
                "interface": "2.4GHz ExpressLRS wireless air link",
                "wire_kind": "data",
                "kind": "data",
            }
        ],
    }

    result = run_electronic_engine(architecture)
    transmitter = next(c for c in result["architecture"]["components"] if c["id"] == "transmitter")
    assert transmitter.get("self_powered") is True
    transmitter_power_rules = {
        issue["rule_id"]
        for issue in result["issues"]
        if issue.get("subject_id") == "transmitter"
    }
    assert "POWER.MISSING_POSITIVE" not in transmitter_power_rules
    assert "POWER.MISSING_RETURN" not in transmitter_power_rules


def test_unconnected_usb_configuration_interface_is_optional():
    architecture = {
        "components": [
            {
                "id": "controller",
                "label": "Flight controller",
                "type": "Controller",
                "voltage": "5V",
                "interfaces": ["USB configuration"],
            }
        ],
        "connections": [],
    }
    result = run_electronic_engine(architecture)
    controller = result["architecture"]["components"][0]
    usb = next(item for item in controller["typed_interfaces"] if item.get("protocol") == "usb")
    assert usb["optional"] is True
    assert usb["required_for_operation"] is False
    assert not (_rule_ids(result["issues"]) & {"USB.MISSING_DPLUS", "USB.MISSING_DMINUS", "USB.MISSING_GND", "USB.MISSING_VBUS"})


def test_bom_quantity_tracks_packages_and_physical_units_separately():
    parsed = service.parse_material_quantity_semantics(
        "2 sets (4 CW and 4 CCW propellers)",
        "5-inch propeller set; includes spares",
    )
    assert parsed == {
        "purchase_quantity": 2,
        "quantity_unit": "set",
        "units_per_package": 4,
        "total_unit_quantity": 8,
    }


def test_architecture_generation_uses_one_call_per_candidate_and_only_one_conditional_retry():
    orchestration_source = inspect.getsource(service.ask_llm_for_architecture)
    candidate_source = inspect.getsource(service.generate_architecture_candidate_text)
    # Generation is centralized so the normal path is one model call.  The
    # orchestration may invoke that helper once more only after the deterministic
    # quality gate rejects the first candidate.
    assert orchestration_source.count("generate_architecture_candidate_text(") == 2
    assert orchestration_source.count("call_llm_json(") == 0
    assert candidate_source.count("call_llm_json(") == 1
    assert service.ARCHITECTURE_QUALITY_RETRY_MAX_ATTEMPTS <= 1


def test_required_esc_capacitor_must_exist_in_live_graph():
    material = {
        "id": "esc_capacitor",
        "name": "low-ESR ESC input capacitor",
        "category": "Passive",
        "quantity": 1,
        "required": True,
        "exact_part": "1000uF 35V low-ESR capacitor",
        "why": "Reduces voltage spikes at the ESC battery input.",
        "notes": "Solder directly across ESC VBAT+ and GND; observe polarity.",
    }
    missing = run_electronic_engine({"materials": [material], "components": [], "connections": []})
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING" in _rule_ids(missing["issues"])

    represented = run_electronic_engine({
        "materials": [material],
        "components": [
            {
                "id": "esc_capacitor_component",
                "label": "ESC input capacitor",
                "type": "Passive",
                "part_id": "esc_capacitor",
                "across_nets": ["vbat", "gnd"],
                "interfaces": ["positive terminal", "negative terminal"],
            }
        ],
        "connections": [],
    })
    represented_rules = _rule_ids(represented["issues"])
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING" not in represented_rules
    assert "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED" not in represented_rules


def _production_issue_codes(issues):
    return {
        str(issue.get("rule_id") or issue.get("id") or "")
        for issue in issues
        if isinstance(issue, dict)
    }


def test_production_path_resolves_terminal_hints_vbat_ground_and_optional_usb():
    result = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "materials": [
                {
                    "id": "battery",
                    "name": "4S LiPo",
                    "category": "Power Source",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "4S 1500mAh LiPo",
                    "why": "Power",
                    "notes": "14.8V nominal, 16.8V maximum",
                },
                {
                    "id": "esc",
                    "name": "3-6S ESC",
                    "category": "Driver",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "55A 3-6S 4-in-1 ESC",
                    "why": "Motor drive",
                    "notes": "3-6S VBAT",
                },
                {
                    "id": "fc_material",
                    "name": "F405 FC",
                    "category": "Controller",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "F405 Flight Controller",
                    "why": "Control",
                    "notes": "3-6S VBAT input; regulated 5V output",
                },
                {
                    "id": "receiver_material",
                    "name": "5V receiver",
                    "category": "Communication",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "ELRS Receiver",
                    "why": "Radio",
                    "notes": "5V",
                },
                {
                    "id": "bulk_capacitor",
                    "name": "low-ESR capacitor",
                    "category": "Passive",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "1000uF 35V capacitor",
                    "why": "Suppresses VBAT spikes",
                    "notes": "35V rating; solder across VBAT and GND",
                },
                {
                    "id": "propellers",
                    "name": "5-inch propellers",
                    "category": "Mechanical Load",
                    "quantity": 2,
                    "required": True,
                    "exact_part": "5-inch Propeller Set",
                    "why": "Thrust",
                    "notes": "Two complete sets",
                },
            ],
            "components": [
                {
                    "id": "battery",
                    "label": "4S LiPo",
                    "type": "Power Source",
                    "part_id": "battery",
                    "voltage": "14.8V nominal, 16.8V maximum",
                    "interfaces": ["XT60 output"],
                    "pins": ["XT60 +", "XT60 -"],
                },
                {
                    "id": "esc",
                    "label": "4-in-1 ESC",
                    "type": "Driver",
                    "part_id": "esc",
                    "voltage": "3-6S VBAT input",
                    "interfaces": ["VBAT/GND pads", "FC harness"],
                    "pins": ["VBAT", "GND", "FC harness VBAT", "FC harness GND"],
                },
                {
                    "id": "fc",
                    "label": "F405 Flight Controller",
                    "type": "Controller",
                    "part_id": "fc_material",
                    "voltage": "3-6S VBAT input; regulated 5V receiver output",
                    "interfaces": ["ESC harness", "UART2", "USB-C"],
                    "pins": ["BAT+", "GND", "5V", "R2", "T2"],
                },
                {
                    "id": "receiver",
                    "label": "ELRS Receiver",
                    "type": "Communication",
                    "part_id": "receiver_material",
                    "voltage": "5V",
                    "interfaces": ["CRSF UART"],
                    "pins": ["5V", "GND", "TX", "RX"],
                },
                {
                    "id": "capacitor",
                    "label": "ESC capacitor",
                    "type": "Passive",
                    "part_id": "bulk_capacitor",
                    "voltage": "35V rating",
                    "interfaces": ["Positive terminal", "Negative terminal"],
                    "pins": ["+", "-"],
                },
                {
                    "id": "propeller",
                    "label": "5-inch Propeller",
                    "type": "Mechanical Load",
                    "part_id": "propellers",
                    "quantity": 4,
                    "interfaces": ["5mm hub"],
                    "pins": ["Hub"],
                },
            ],
            "connections": [
                {
                    "id": "battery_to_esc",
                    "from": "battery",
                    "to": "esc",
                    "from_interface_id": "XT60 +",
                    "to_interface_id": "VBAT",
                    "from_pin": "XT60 +",
                    "to_pin": "VBAT",
                    "wire_kind": "power",
                    "kind": "resource",
                    "label": "VBAT",
                },
                {
                    "id": "esc_to_fc_vbat",
                    "from": "esc",
                    "to": "fc",
                    "from_interface_id": "FC harness",
                    "to_interface_id": "BAT+",
                    "from_pin": "FC harness VBAT",
                    "to_pin": "BAT+",
                    "wire_kind": "power",
                    "kind": "resource",
                    "label": "VBAT",
                },
                {
                    "id": "fc_to_receiver_ground",
                    "from": "fc",
                    "to": "receiver",
                    "from_interface_id": "GND",
                    "to_interface_id": "GND",
                    "from_pin": "GND",
                    "to_pin": "GND",
                    "wire_kind": "power",
                    "kind": "resource",
                    "label": "GND_COMMON",
                },
                {
                    "id": "cap_positive",
                    "from": "esc",
                    "to": "capacitor",
                    "from_interface_id": "VBAT",
                    "to_interface_id": "+",
                    "from_pin": "VBAT",
                    "to_pin": "+",
                    "wire_kind": "power",
                    "kind": "resource",
                    "label": "VBAT",
                },
                {
                    "id": "cap_ground",
                    "from": "esc",
                    "to": "capacitor",
                    "from_interface_id": "GND",
                    "to_interface_id": "-",
                    "from_pin": "GND",
                    "to_pin": "-",
                    "wire_kind": "power",
                    "kind": "resource",
                    "label": "GND",
                },
            ],
            "workflow_steps": [
                {
                    "order": 1,
                    "title": "Wire",
                    "goal": "Wire",
                    "description": "Wire components",
                    "component_ids": ["battery", "esc", "fc", "receiver", "capacitor"],
                    "material_ids": ["battery", "esc", "fc_material", "receiver_material", "bulk_capacitor"],
                    "connections_to_make": ["battery_to_esc", "esc_to_fc_vbat", "fc_to_receiver_ground", "cap_positive", "cap_ground"],
                    "test": "Check polarity",
                }
            ],
            "validation_requirements": [
                {
                    "id": "physical",
                    "requirement": "Check physical wiring",
                    "status": "missing",
                    "reason": "Build-time check",
                }
            ],
        },
    }

    normalized = service.normalize_architecture_response(result)
    connections = {item["id"]: item for item in normalized["architecture"]["connections"]}
    assert connections["fc_to_receiver_ground"]["source_interface_id"].endswith("_gnd")
    assert connections["fc_to_receiver_ground"]["target_interface_id"].endswith("_gnd")
    assert connections["esc_to_fc_vbat"]["source_interface_id"].endswith("_vbat")

    issues = service.collect_architecture_issues(result, [{"role": "user", "content": "build me a drone"}])
    codes = _production_issue_codes(issues)
    assert "GRAPH.INVALID_INTERFACE_ENDPOINT" not in codes
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in codes
    assert not (codes & {"USB.MISSING_DPLUS", "USB.MISSING_DMINUS", "USB.MISSING_GND", "USB.MISSING_VBUS"})
    assert not any(isinstance(issue, str) and "Quantity mismatch" in issue for issue in issues)


def test_numeric_quantity_plus_complete_set_context_covers_aggregate_component():
    parsed = service.parse_material_quantity_semantics(
        2,
        "Gemfan propeller set; Two complete sets",
    )
    assert parsed["purchase_quantity"] == 2
    assert parsed["quantity_unit"] == "set"


def test_brushless_motor_driver_path_does_not_request_discrete_flyback():
    architecture = {
        "components": [
            {"id": "esc", "label": "4-in-1 ESC motor driver", "type": "Driver"},
            {"id": "motor", "label": "Brushless three-phase motor", "type": "Actuator"},
            {"id": "prop", "label": "5-inch propeller", "type": "Mechanical Load"},
        ],
        "connections": [
            {
                "id": "esc_to_motor",
                "from": "esc",
                "to": "motor",
                "from_pin": "M1 A/B/C",
                "to_pin": "Phase A/B/C",
                "wire_kind": "power",
                "kind": "resource",
                "description": "ESC three-phase motor drive",
            },
            {
                "id": "motor_to_prop",
                "from": "motor",
                "to": "prop",
                "wire_kind": "mechanical",
                "kind": "mechanical",
                "description": "Motor shaft drives propeller",
            },
        ],
    }
    result = run_electronic_engine(architecture)
    flyback_subjects = {
        issue.get("subject_id")
        for issue in result["issues"]
        if issue.get("rule_id") == "SAFETY.FLYBACK_UNCONFIRMED"
    }
    assert "motor" not in flyback_subjects
    assert "prop" not in flyback_subjects


def test_mechanical_enclosure_connector_openings_do_not_create_electrical_obligations():
    result = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "materials": [
                {
                    "id": "enclosure",
                    "name": "Speaker enclosure",
                    "category": "Mechanical Structure",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "ABS project enclosure",
                    "why": "Houses electronics",
                    "notes": "Cut a USB-C access opening and speaker cutout.",
                }
            ],
            "components": [
                {
                    "id": "speaker_enclosure",
                    "label": "Speaker enclosure",
                    "type": "Mechanical Structure",
                    "part_id": "enclosure",
                    "voltage": "Not powered",
                    "interfaces": ["Speaker cutout", "Board mounts", "USB-C opening"],
                    "pins": ["Mechanical mounting"],
                }
            ],
            "connections": [],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }

    normalized = service.normalize_architecture_response(result)
    engine = run_electronic_engine(normalized["architecture"])
    enclosure = next(c for c in engine["architecture"]["components"] if c["id"] == "speaker_enclosure")
    assert enclosure["mechanical_only"] is True
    assert enclosure["live"] is False
    assert "consumes_power" not in enclosure["capabilities"]
    assert all(interface.get("kind") == "mechanical" for interface in enclosure["typed_interfaces"])
    codes = _rule_ids(engine["issues"])
    assert "GRAPH.ISOLATED_LIVE_COMPONENT" not in codes
    assert "POWER.MISSING_POSITIVE" not in codes
    assert "POWER.MISSING_RETURN" not in codes
    assert not any(code.startswith("USB.MISSING_") for code in codes)


def test_fuse_note_that_mentions_battery_holder_does_not_turn_fuse_into_support():
    result = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "materials": [
                {
                    "id": "inline_fuse",
                    "name": "2 A inline fuse",
                    "category": "Power Distribution",
                    "quantity": 1,
                    "required": True,
                    "exact_part": "Littelfuse 2 A slow-blow fuse",
                    "why": "Battery fault protection",
                    "notes": "Install in the positive lead close to the battery holder.",
                }
            ],
            "components": [
                {
                    "id": "battery",
                    "label": "Battery",
                    "type": "Power Source",
                    "voltage": "3.7V",
                    "interfaces": ["Positive terminal", "Negative terminal"],
                },
                {
                    "id": "battery_fuse",
                    "label": "Battery fuse",
                    "type": "Passive",
                    "part_id": "inline_fuse",
                    "interfaces": ["Fuse terminal A", "Fuse terminal B"],
                    "pins": ["A", "B"],
                },
                {
                    "id": "charger",
                    "label": "Battery charger",
                    "type": "Regulator",
                    "interfaces": ["BAT", "GND"],
                },
            ],
            "connections": [
                {
                    "id": "battery_to_fuse",
                    "from": "battery",
                    "to": "battery_fuse",
                    "from_pin": "Positive terminal",
                    "to_pin": "A",
                    "wire_kind": "power",
                    "kind": "resource",
                },
                {
                    "id": "fuse_to_charger",
                    "from": "battery_fuse",
                    "to": "charger",
                    "from_pin": "B",
                    "to_pin": "BAT",
                    "wire_kind": "power",
                    "kind": "resource",
                },
            ],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }

    normalized = service.normalize_architecture_response(result)
    engine = run_electronic_engine(normalized["architecture"])
    fuse = next(c for c in engine["architecture"]["components"] if c["id"] == "battery_fuse")
    assert fuse["normalized_category"] == "power_distribution"
    assert "assembly_support" not in fuse["capabilities"]
    fuse_edges = [
        edge for edge in engine["architecture"]["connections"]
        if "battery_fuse" in {edge.get("from"), edge.get("to")}
    ]
    assert len(fuse_edges) == 2
    assert not any(
        item.get("id") == "SOURCE.HOLDER_WITHOUT_BATTERY"
        and item.get("subject_id") == "battery_fuse"
        for item in engine.get("issues", [])
    )


def test_audio_plus_minus_terminals_and_btl_speaker_outputs_do_not_collapse():
    result = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {
                    "id": "receiver",
                    "label": "Bluetooth receiver",
                    "type": "Communication",
                    "interfaces": ["L audio", "R audio", "GND"],
                    "pins": ["L", "R", "GND"],
                },
                {
                    "id": "amp",
                    "label": "PAM8302A mono amplifier",
                    "type": "Driver",
                    "voltage": "2.5-5.5V",
                    "interfaces": ["VIN", "GND", "A+ input", "A- input", "SPK+", "SPK-"],
                    "pins": ["VIN", "GND", "A+", "A-", "SPK+", "SPK-"],
                },
                {
                    "id": "speaker",
                    "label": "4 Ohm speaker",
                    "type": "Actuator",
                    "interfaces": ["Positive terminal", "Negative terminal"],
                    "pins": ["+", "-"],
                },
            ],
            "connections": [
                {
                    "id": "audio_reference",
                    "from": "receiver",
                    "to": "amp",
                    "label": "AUDIO_GND_REFERENCE",
                    "interface": "Analog audio reference",
                    "from_pin": "GND",
                    "to_pin": "A-",
                    "wire_kind": "signal",
                    "kind": "signal",
                    "compatibility_status": "uncertain",
                },
                {
                    "id": "speaker_positive",
                    "from": "amp",
                    "to": "speaker",
                    "label": "SPEAKER_POS",
                    "interface": "Bridge-tied speaker output",
                    "from_pin": "SPK+",
                    "to_pin": "+",
                    "wire_kind": "power",
                    "kind": "resource",
                },
                {
                    "id": "speaker_negative",
                    "from": "amp",
                    "to": "speaker",
                    "label": "SPEAKER_NEG",
                    "interface": "Bridge-tied speaker output",
                    "from_pin": "SPK-",
                    "to_pin": "-",
                    "wire_kind": "power",
                    "kind": "resource",
                },
            ],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }

    normalized = service.normalize_architecture_response(result)
    connections = {item["id"]: item for item in normalized["architecture"]["connections"]}
    assert connections["audio_reference"]["to_interface"] == "A- input"
    assert connections["audio_reference"]["compatibility_status"] in {"uncertain", "unverified"}
    assert connections["speaker_positive"]["from_interface"] == "SPK+"
    assert connections["speaker_negative"]["from_interface"] == "SPK-"
    assert connections["speaker_positive"]["kind"] == "signal"
    assert connections["speaker_negative"]["kind"] == "signal"
    assert connections["speaker_positive"]["compatibility_status"] in {"compatible", "uncertain", "unverified"}
    assert connections["speaker_negative"]["compatibility_status"] in {"compatible", "uncertain", "unverified"}


def test_multidomain_usb_charger_uses_battery_terminal_domain_without_splitting_positive_edge():
    result = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {
                    "id": "battery",
                    "label": "Single-cell LiPo battery",
                    "type": "Power Source",
                    "voltage": "3.0-4.2V",
                    "interfaces": ["BAT+", "BAT-"],
                    "pins": ["JST-PH positive", "JST-PH negative"],
                },
                {
                    "id": "charger",
                    "label": "USB-C charger and load-sharing module",
                    "type": "Regulator",
                    "voltage": "USB-C input 5V; battery/load 3.0-4.2V",
                    "interfaces": ["USB-C 5V input", "BAT+ / BAT-", "LOAD+ / LOAD-"],
                    "pins": ["USB-C", "BAT+", "BAT-", "LOAD+", "LOAD-"],
                },
                {
                    "id": "boost",
                    "label": "5V boost converter",
                    "type": "Regulator",
                    "voltage": "VIN 3.0-4.2V; VOUT 5V",
                    "interfaces": ["VIN", "GND", "5V output"],
                    "pins": ["VIN", "GND", "5V"],
                },
            ],
            "connections": [
                {
                    "id": "battery_positive",
                    "from": "battery",
                    "to": "charger",
                    "from_pin": "JST-PH positive",
                    "to_pin": "BAT+",
                    "label": "BAT_POS",
                    "wire_kind": "power",
                    "kind": "resource",
                },
                {
                    "id": "battery_ground",
                    "from": "battery",
                    "to": "charger",
                    "from_pin": "JST-PH negative",
                    "to_pin": "BAT-",
                    "label": "BAT_GND",
                    "wire_kind": "power",
                    "kind": "resource",
                },
                {
                    "id": "load_positive",
                    "from": "charger",
                    "to": "boost",
                    "from_pin": "LOAD+",
                    "to_pin": "VIN",
                    "label": "LOAD_POS",
                    "wire_kind": "power",
                    "kind": "resource",
                },
                {
                    "id": "load_ground",
                    "from": "charger",
                    "to": "boost",
                    "from_pin": "LOAD-",
                    "to_pin": "GND",
                    "label": "LOAD_GND",
                    "wire_kind": "power",
                    "kind": "resource",
                },
            ],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }

    normalized = service.normalize_architecture_response(result)
    engine = run_electronic_engine(normalized["architecture"])
    connection_ids = {item["id"] for item in engine["architecture"]["connections"]}
    assert "battery_positive" in connection_ids
    assert "battery_positive_positive" not in connection_ids
    assert "battery_positive_return" not in connection_ids
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in _rule_ids(engine["issues"])

    battery_positive = next(
        item for item in engine["architecture"]["connections"]
        if item["id"] == "battery_positive"
    )
    charger = next(
        item for item in engine["architecture"]["components"]
        if item["id"] == "charger"
    )
    target = next(
        item for item in charger["typed_interfaces"]
        if item["id"] == battery_positive["target_interface_id"]
    )
    assert target["voltage_domain"]["min_v"] == 3.0
    assert target["voltage_domain"]["max_v"] == 4.2


def test_live_charger_powerpath_is_not_hidden_as_temporary_support():
    from architecture.graph_cleanup import component_display_kind

    charger = {
        "id": "charger",
        "label": "USB-C charger and load-sharing module",
        "type": "Regulator",
        "role": "Charges a one-cell LiPo and supplies the protected LOAD rail",
        "description": "Onboard BQ24074 power-path controller",
        "interfaces": ["USB-C 5V input", "BAT+ / BAT-", "LOAD+ / LOAD-"],
        "pins": ["USB-C", "BAT+", "BAT-", "LOAD+", "LOAD-"],
    }
    external_charger = {
        "id": "balance_charger",
        "label": "External LiPo balance charger",
        "type": "Tool",
        "selected_status": "external",
        "interfaces": ["Battery charge lead"],
    }

    assert component_display_kind(charger) == "regulator"
    assert component_display_kind(external_charger) in {"external_interface", "external_power_source"}


def test_temporary_xt60_pigtail_bypass_preserves_positive_and_return_edges():
    raw = {
        "materials": [],
        "components": [
            {
                "id": "battery",
                "label": "4S LiPo battery",
                "type": "Power Source",
                "voltage": "14.8V nominal, 16.8V maximum",
                "interfaces": ["XT60 female"],
                "pins": ["XT60 +", "XT60 -"],
            },
            {
                "id": "pigtail",
                "label": "XT60 battery pigtail",
                "type": "Support",
                "interfaces": ["XT60 male", "VBAT solder lead", "GND solder lead"],
                "pins": ["XT60 +", "XT60 -", "red VBAT", "black GND"],
            },
            {
                "id": "esc",
                "label": "4-in-1 ESC",
                "type": "Driver",
                "voltage": "3-6S LiPo",
                "interfaces": ["VBAT", "GND"],
                "pins": ["VBAT+", "GND"],
            },
        ],
        "connections": [
            {
                "id": "battery_positive",
                "from": "battery",
                "to": "pigtail",
                "from_pin": "XT60 +",
                "to_pin": "XT60 +",
                "label": "VBAT_RAW",
                "wire_kind": "power",
                "kind": "resource",
            },
            {
                "id": "battery_return",
                "from": "battery",
                "to": "pigtail",
                "from_pin": "XT60 -",
                "to_pin": "XT60 -",
                "label": "GND_RAW",
                "wire_kind": "power",
                "kind": "resource",
            },
            {
                "id": "pigtail_positive",
                "from": "pigtail",
                "to": "esc",
                "from_pin": "red VBAT",
                "to_pin": "VBAT+",
                "label": "VBAT_RAW",
                "wire_kind": "power",
                "kind": "resource",
            },
            {
                "id": "pigtail_return",
                "from": "pigtail",
                "to": "esc",
                "from_pin": "black GND",
                "to_pin": "GND",
                "label": "GND_RAW",
                "wire_kind": "power",
                "kind": "resource",
            },
        ],
        "workflow_steps": [],
        "validation_requirements": [],
    }

    normalized = service.normalize_architecture_response({
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": raw,
    })["architecture"]
    cleaned = service.preprocess_architecture_for_validation(normalized)

    direct = [
        edge for edge in cleaned["connections"]
        if edge.get("from") == "battery" and edge.get("to") == "esc"
    ]
    assert len(direct) == 2
    assert {edge.get("polarity") for edge in direct} == {"positive", "return"}

    engine = run_electronic_engine(cleaned)
    rule_ids = _rule_ids(engine["issues"])
    assert "POWER.MISSING_POSITIVE" not in rule_ids
    assert "POWER.MISSING_RETURN" not in rule_ids


def test_esc_three_phase_output_uses_raw_battery_domain_not_bec_domain():
    architecture = {
        "components": [
            {
                "id": "esc",
                "label": "55A 4-in-1 ESC",
                "type": "Driver",
                "voltage": "3-6S LiPo; 5V BEC output",
                "interfaces": ["VBAT", "GND", "5V BEC", "M1-M4 three-phase outputs"],
                "pins": ["VBAT+", "GND", "5V", "A/B/C M1-M4"],
            },
            {
                "id": "motors",
                "label": "4S brushless motors",
                "type": "Actuator",
                "voltage": "4S-compatible via ESC three-phase drive",
                "interfaces": ["three phase input"],
                "pins": ["phase A", "phase B", "phase C"],
                "quantity": 4,
            },
        ],
        "connections": [
            {
                "id": "esc_to_motors",
                "from": "esc",
                "to": "motors",
                "from_pin": "A/B/C M1-M4",
                "to_pin": "phase A/B/C x4",
                "label": "MOTOR_3PHASE_M1_M4",
                "interface": "four three-phase outputs",
                "wire_kind": "power",
                "kind": "resource",
            }
        ],
        "materials": [],
        "workflow_steps": [],
        "validation_requirements": [],
    }

    normalized_response = service.normalize_architecture_response({
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": architecture,
    })
    normalized = normalize_electronic_architecture(normalized_response["architecture"])
    esc = next(item for item in normalized["components"] if item["id"] == "esc")
    phase_interface = next(
        item for item in esc["typed_interfaces"]
        if "three-phase outputs" in item.get("name", "")
    )
    domain = phase_interface["voltage_domain"]
    assert domain["min_v"] == 9.0
    assert round(domain["max_v"], 1) == 25.2

    issues = validate_electronic_architecture(normalized)
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in _rule_ids(issues)


def test_material_display_categories_respect_specific_identity_and_category():
    architecture = {
        "materials": [
            {
                "id": "fc",
                "name": "SpeedyBee F405 V4 Flight Controller",
                "category": "Controller",
                "notes": "Includes a regulated 5V output",
            },
            {
                "id": "esc",
                "name": "SpeedyBee 55A 4-in-1 ESC",
                "category": "Driver",
                "notes": "Includes power distribution and a 5V BEC",
            },
            {
                "id": "lead",
                "name": "XT60 battery pigtail",
                "category": "Power Source",
            },
            {
                "id": "straps",
                "name": "Battery straps and anti-slip pad",
                "category": "Power Source",
            },
        ]
    }

    service.normalize_material_display_categories(architecture)
    categories = {item["id"]: item["category"] for item in architecture["materials"]}
    assert categories["fc"] == "Controller"
    assert categories["esc"] == "Driver"
    assert categories["lead"] == "Support"
    assert categories["straps"] == "Support"


def test_material_category_schema_handles_controller_driver_and_power_connector_phrases():
    assert service.normalize_material_category_schema(
        "Controller module",
        {"name": "SpeedyBee F405 V4 Flight Controller"},
    ) == "Controller"
    assert service.normalize_material_category_schema(
        "Motor driver and power distribution",
        {"name": "SpeedyBee BL32 55A 4-in-1 ESC"},
    ) == "Driver"
    assert service.normalize_material_category_schema(
        "Power connector",
        {"name": "XT60 battery pigtail"},
    ) == "Connector"


def test_quantity_semantics_parse_parenthetical_total_for_propeller_sets():
    parsed = service.parse_material_quantity_semantics(
        "2 sets (8 propellers)",
        "HQProp S5 5x4x3 tri-blade propeller set",
    )
    assert parsed["purchase_quantity"] == 2
    assert parsed["quantity_unit"] == "set"
    assert parsed["total_unit_quantity"] == 8
    assert parsed["units_per_package"] == 4


def test_public_issue_dedupe_collapses_duplicate_architecture_information_messages():
    message = "Use XT60 battery pigtail only during bring-up/testing; omitted from live operating graph."
    issues = [
        service.structured_service_issue(message, category="service_validation", index=0),
        service.structured_service_issue(message, category="display_graph", index=0),
    ]
    deduped = service.deduplicate_public_issues(issues)
    assert len(deduped) == 1


def test_explicit_indexed_motor_edges_do_not_expand_into_cross_product():
    result = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {
                    "id": "esc_stack",
                    "label": "35A 4-in-1 ESC",
                    "type": "Driver",
                    "voltage": "3-6S VBAT; 5V BEC output",
                    "interfaces": ["VBAT input", "motor outputs M1-M4", "5V BEC"],
                },
                *[
                    {
                        "id": f"motor_{index}",
                        "label": f"Motor {index}",
                        "type": "Actuator",
                        "voltage": "3S via ESC three-phase output",
                        "interfaces": ["Three motor phases"],
                    }
                    for index in range(1, 5)
                ],
            ],
            "connections": [
                {
                    "id": f"c{14 + index}",
                    "from": "esc_stack",
                    "to": f"motor_{index}",
                    "label": f"M{index}_3PHASE",
                    "interface": f"Motor {index} phase output",
                    "wire_kind": "power",
                    "kind": "resource",
                    "from_pin": f"M{index} A/B/C",
                    "to_pin": "A/B/C",
                }
                for index in range(1, 5)
            ],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }

    normalized = service.normalize_architecture_response(result)
    motor_edges = [
        connection
        for connection in normalized["architecture"]["connections"]
        if connection.get("from") == "esc_stack"
        and str(connection.get("to") or "").startswith("motor_")
    ]

    assert len(motor_edges) == 4
    assert {connection["to"] for connection in motor_edges} == {
        "motor_1", "motor_2", "motor_3", "motor_4"
    }
    assert not any("_esc_stack_motor_" in connection["id"] for connection in motor_edges)


def test_esc_phase_uses_raw_battery_domain_and_capacitor_max_is_rating():
    result = {
        "mode": "architecture",
        "message": "test",
        "questions": [],
        "architecture": {
            "materials": [],
            "components": [
                {
                    "id": "esc_stack",
                    "label": "35A 4-in-1 ESC",
                    "type": "Driver",
                    "voltage": "3-6S VBAT; 5V BEC output",
                    "interfaces": ["VBAT input", "motor outputs M1-M4", "5V BEC"],
                },
                {
                    "id": "motor_1",
                    "label": "Motor 1",
                    "type": "Actuator",
                    "voltage": "3S via ESC three-phase output",
                    "interfaces": ["Three motor phases"],
                },
                {
                    "id": "bulk_cap",
                    "label": "470uF 35V ESC Capacitor",
                    "type": "Passive",
                    "voltage": "35V maximum",
                    "interfaces": ["VBAT+ terminal", "GND terminal"],
                },
            ],
            "connections": [
                {
                    "id": "motor_phase",
                    "from": "esc_stack",
                    "to": "motor_1",
                    "label": "M1_3PHASE",
                    "interface": "Motor 1 phase output",
                    "wire_kind": "power",
                    "kind": "resource",
                    "from_pin": "M1 A/B/C",
                    "to_pin": "A/B/C",
                },
                {
                    "id": "cap_positive",
                    "from": "esc_stack",
                    "to": "bulk_cap",
                    "label": "VBAT_POS",
                    "interface": "Capacitor positive terminal",
                    "wire_kind": "power",
                    "kind": "resource",
                    "from_pin": "VBAT+",
                    "to_pin": "+",
                },
            ],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }

    issues = service.collect_architecture_issues(
        result,
        [{"role": "user", "content": "build me a drone"}],
    )
    voltage_blockers = [
        issue
        for issue in issues
        if isinstance(issue, dict)
        and (issue.get("rule_id") or issue.get("id")) == "POWER.VOLTAGE_INCOMPATIBLE"
    ]
    assert voltage_blockers == []


def _production_architecture(raw_architecture):
    from chatbot_backend import apply_design_gate, normalize_architecture_response

    envelope = {
        "mode": "architecture",
        "message": "variance regression",
        "questions": [],
        "architecture": raw_architecture,
    }
    return apply_design_gate(normalize_architecture_response(envelope), [])["architecture"]


def test_low_confidence_string_interfaces_do_not_invent_voltage_conflict():
    from copy import deepcopy
    from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
    from architecture_test_fixtures.motifs import compile_archetype

    spec = next(item for item in ARCHETYPE_SPECS if item.slug == "quadcopter")
    architecture = deepcopy(compile_archetype(spec))
    for component in architecture["components"]:
        typed = component.pop("typed_interfaces", [])
        component["interfaces"] = [item.get("name") for item in typed]

    result = _production_architecture(architecture)
    assert "POWER.VOLTAGE_INCOMPATIBLE" not in _rule_ids(result["structural_blockers"])
    assert "POWER.VOLTAGE_CONFLICT_UNCERTAIN" not in _rule_ids(result["verification_items"])


def test_explicit_voltage_contradiction_remains_structural():
    architecture = {
        "components": [
            {
                "id": "source",
                "label": "5V source",
                "type": "Power Source",
                "capabilities": ["provides_power"],
                "typed_interfaces": [{
                    "id": "source_5v",
                    "name": "5V output",
                    "interface_kind": "power_source",
                    "direction": "output",
                    "voltage_domain": 5.0,
                    "confidence": 1.0,
                    "source_of_truth": "explicit",
                }],
            },
            {
                "id": "load",
                "label": "12V-only load",
                "type": "Actuator",
                "capabilities": ["consumes_power", "requires_positive_supply"],
                "typed_interfaces": [{
                    "id": "load_12v",
                    "name": "12V input",
                    "interface_kind": "power_input",
                    "direction": "input",
                    "voltage_domain": 12.0,
                    "confidence": 1.0,
                    "source_of_truth": "explicit",
                }],
            },
        ],
        "connections": [{
            "id": "source_to_load",
            "from": "source",
            "to": "load",
            "from_interface_id": "source_5v",
            "to_interface_id": "load_12v",
            "classification": "positive_power",
            "wire_kind": "power",
        }],
    }
    result = run_electronic_engine(architecture)
    assert "POWER.VOLTAGE_INCOMPATIBLE" in _rule_ids(result["structural_blockers"])


def test_low_confidence_mechanical_endpoint_mismatch_is_verification_only():
    architecture = {
        "components": [
            {
                "id": "esc",
                "label": "ESC",
                "type": "Driver",
                "interfaces": ["motor output"],
            },
            {
                "id": "motor",
                "label": "Brushless motor",
                "type": "Actuator",
                "interfaces": ["shaft output"],
            },
        ],
        "connections": [{
            "id": "esc_to_motor",
            "from": "esc",
            "to": "motor",
            "from_interface_id": "motor_output",
            "to_interface_id": "shaft_output",
            "label": "three-phase motor power",
            "wire_kind": "power",
            "classification": "positive_power",
        }],
    }
    result = run_electronic_engine(architecture)
    assert "MECHANICAL.ELECTRICAL_MISMATCH" not in _rule_ids(result["structural_blockers"])
    assert "MECHANICAL.INTERFACE_CLASSIFICATION_UNCERTAIN" in _rule_ids(result["verification_items"])


def test_pin_only_shared_spi_devices_use_distinct_cs_nets():
    from copy import deepcopy
    from architecture_test_fixtures.catalog import ARCHETYPE_SPECS
    from architecture_test_fixtures.motifs import compile_archetype

    spec = next(
        item for item in ARCHETYPE_SPECS
        if item.slug == "shared_spi_display_and_storage_system"
    )
    architecture = deepcopy(compile_archetype(spec))
    for connection in architecture["connections"]:
        for key in (
            "source_interface_id", "target_interface_id",
            "from_interface_id", "to_interface_id",
        ):
            connection.pop(key, None)

    result = _production_architecture(architecture)
    assert "SPI.DUPLICATE_CS" not in _rule_ids(result["structural_blockers"])
