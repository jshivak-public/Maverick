from __future__ import annotations

from architecture import service
from architecture.electronic_rules import validate_power_paths
from architecture.validate import build_electronic_validation_report
from architecture.capabilities import infer_capabilities


def _material(material_id: str, name: str, category: str, **extra):
    return {
        "id": material_id,
        "name": name,
        "category": category,
        "quantity": 1,
        "required": True,
        "exact_part": name,
        "why": extra.pop("why", "Required by the architecture."),
        "notes": extra.pop("notes", ""),
        **extra,
    }


def _component(component_id: str, label: str, component_type: str, voltage: str = ""):
    return {
        "id": component_id,
        "label": label,
        "type": component_type,
        "layer": "power" if "power" in component_type.lower() or "regulator" in component_type.lower() else "compute",
        "role": label,
        "part_id": "",
        "voltage": voltage,
        "interfaces": ["VIN", "GND"],
        "pins": ["VIN", "GND"],
    }


def test_required_operating_source_material_is_promoted_into_live_graph():
    raw = {
        "mode": "architecture",
        "message": "draft",
        "questions": [],
        "architecture": {
            "materials": [
                _material(
                    "mat_battery",
                    "24 V 30 Ah LiFePO4 battery pack",
                    "Power Source",
                    notes="25.6 V nominal, BAT+ and BAT-",
                    requirement_ids=["operating_energy"],
                ),
                _material("mat_jetson", "Jetson Orin Nano", "Computer", requirement_ids=["compute"]),
            ],
            "components": [
                _component("jetson", "Jetson Orin Nano", "Computer", "19 V input"),
            ],
            "connections": [],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }

    normalized = service.normalize_architecture_response(raw)
    architecture = normalized["architecture"]
    sources = [item for item in architecture["components"] if service.component_kind(item) == "power_source"]

    assert len(sources) == 1
    source = sources[0]
    assert source["part_id"] == "mat_battery"
    assert source["pins"] == ["BAT+", "BAT-"]
    assert "provides_power" in set(infer_capabilities(source))
    assert source.get("recovered_from_required_material") is True


def test_required_active_material_binds_existing_component_instead_of_duplicating_it():
    raw = {
        "mode": "architecture",
        "message": "draft",
        "questions": [],
        "architecture": {
            "materials": [
                _material("mat_wifi", "Intel AX210 Wi-Fi 6 module", "Communication", requirement_ids=["network"]),
            ],
            "components": [
                {
                    "id": "wifi_module",
                    "label": "Intel AX210 Wi-Fi 6 module",
                    "type": "Communication",
                    "layer": "communication",
                    "role": "Wireless networking",
                    "part_id": "",
                    "voltage": "3.3 V",
                    "interfaces": ["PCIe", "3.3V", "GND"],
                    "pins": ["PCIe", "3.3V", "GND"],
                }
            ],
            "connections": [],
            "workflow_steps": [],
            "validation_requirements": [],
        },
    }

    normalized = service.normalize_architecture_response(raw)["architecture"]
    assert [item["id"] for item in normalized["components"]] == ["wifi_module"]
    assert normalized["components"][0]["part_id"] == "mat_wifi"
    assert normalized["components"][0]["requirement_ids"] == ["network"]


def test_no_source_is_one_root_cause_not_two_findings_per_load():
    architecture = {
        "components": [
            {
                "id": f"load_{index}",
                "label": f"Load {index}",
                "type": "Sensor",
                "live": True,
                "capabilities": ["sensor", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
            }
            for index in range(3)
        ],
        "connections": [],
    }

    issues = validate_power_paths(architecture)
    assert [item["rule_id"] for item in issues] == ["POWER.NO_SOURCE"]
    assert issues[0]["suppressed_derivative_count"] == 6
    assert issues[0]["related_issue_count"] == 7
    assert issues[0]["root_cause_id"] == "power_operating_source_missing"


def test_component_integration_findings_are_presented_as_one_root_cause():
    issues = [
        {
            "id": "GRAPH.ISOLATED_LIVE_COMPONENT",
            "rule_id": "GRAPH.ISOLATED_LIVE_COMPONENT",
            "severity": "structural_blocker",
            "category": "graph_topology",
            "subject_type": "component",
            "subject_id": "wifi_module",
            "message": "Wi-Fi module is isolated.",
            "blocking": True,
        },
        {
            "id": "POWER.MISSING_POSITIVE",
            "rule_id": "POWER.MISSING_POSITIVE",
            "severity": "structural_blocker",
            "category": "power_path",
            "subject_type": "component",
            "subject_id": "wifi_module",
            "message": "Wi-Fi module has no positive supply.",
            "blocking": True,
            "evidence": [{"available_source_ids": ["battery"]}],
        },
        {
            "id": "POWER.MISSING_RETURN",
            "rule_id": "POWER.MISSING_RETURN",
            "severity": "structural_blocker",
            "category": "power_path",
            "subject_type": "component",
            "subject_id": "wifi_module",
            "message": "Wi-Fi module has no return.",
            "blocking": True,
            "evidence": [{"available_source_ids": ["battery"]}],
        },
    ]

    report = build_electronic_validation_report(issues)
    assert report["issue_counts"]["structural_blockers"] == 3
    assert report["root_cause_counts"]["structural_blockers"] == 1
    assert len(report["root_cause_groups"]) == 1
    assert report["root_cause_groups"][0]["issue_count"] == 3
    assert {item["root_cause_id"] for item in report["issues"]} == {
        report["root_cause_groups"][0]["id"]
    }


def test_user_message_reports_root_causes_and_affected_findings():
    result = {
        "mode": "architecture",
        "message": "All blockers fixed.",
        "architecture": {
            "components": [],
            "connections": [],
            "materials": [],
            "workflow_steps": [],
            "validation_requirements": [],
            "structural_blockers": [
                {"rule_id": "A", "severity": "structural_blocker", "message": "a"},
                {"rule_id": "B", "severity": "structural_blocker", "message": "b"},
                {"rule_id": "C", "severity": "structural_blocker", "message": "c"},
            ],
            "verification_items": [],
            "root_cause_counts": {"structural_blockers": 1},
            "root_cause_groups": [{"id": "root_one", "severity": "structural_blocker"}],
        },
    }

    # Isolate the copy-writing behavior from the display compiler.
    original = service.finalize_architecture_display_contract
    service.finalize_architecture_display_contract = lambda architecture, *_args, **_kwargs: architecture
    try:
        ready = service.force_ready_for_first_prompt(
            result,
            internal_issues=result["architecture"]["structural_blockers"],
            messages=[{"role": "user", "content": "fix the blockers"}],
        )
    finally:
        service.finalize_architecture_display_contract = original

    assert ready["message"] == (
        "1 structural root cause remains after validation, affecting 3 validator findings; "
        "the design is not buildable yet."
    )

from architecture.peripheral_defaults import repair_unambiguous_peripheral_harnesses
from architecture.electronic_rules import (
    validate_interface_compatibility_contracts,
    validate_driver_paths,
    validate_passive_contact_paths,
)


def test_host_attached_module_gets_canonical_bus_and_actual_regulated_power_bundle():
    architecture = {
        "components": [
            {
                "id": "compute",
                "label": "Companion computer",
                "type": "Computer",
                "role": "High-level compute with an M.2 Key E host socket",
                "pins": ["M.2 Key E", "19V", "GND"],
                "interfaces": ["M.2 Key E", "19V", "GND"],
                "voltage": "19 V",
            },
            {
                "id": "network_module",
                "label": "Wireless network module",
                "type": "Communication",
                "role": "Host-attached PCIe M.2 Key E networking",
                "pins": ["M.2 Key E", "3.3V", "GND"],
                "interfaces": ["PCIe", "3.3V", "GND"],
                "voltage": "3.3 V",
                "required": True,
            },
            {
                "id": "logic_regulator",
                "label": "3.3 V regulator",
                "type": "Regulator",
                "role": "Regulated 3.3 V output",
                "pins": ["VIN+", "VIN-", "3.3V_OUT", "GND"],
                "interfaces": ["3.3 V regulated output"],
                "voltage": "3.3 V regulated output",
            },
            {
                "id": "source",
                "label": "Operating battery",
                "type": "Power Source",
                "role": "24 V operating source",
                "pins": ["BAT+", "BAT-"],
                "interfaces": ["24 V output"],
                "voltage": "24 V",
            },
        ],
        "connections": [
            {
                "id": "source_to_regulator",
                "from": "source", "to": "logic_regulator",
                "source_component_id": "source", "target_component_id": "logic_regulator",
                "from_pin": "BAT+", "to_pin": "VIN+",
                "label": "24V supply", "wire_kind": "power", "kind": "resource",
                "classification": "positive_power",
            },
            {
                "id": "source_return_to_regulator",
                "from": "source", "to": "logic_regulator",
                "source_component_id": "source", "target_component_id": "logic_regulator",
                "from_pin": "BAT-", "to_pin": "VIN-",
                "label": "GND return", "wire_kind": "power", "kind": "resource",
                "classification": "ground",
            },
        ],
    }

    repaired = repair_unambiguous_peripheral_harnesses(architecture)
    edges = repaired["connections"]
    assert any(
        edge.get("protocol") == "pcie"
        and {edge.get("from"), edge.get("to")} == {"compute", "network_module"}
        for edge in edges
    )
    assert any(
        edge.get("from") == "logic_regulator"
        and edge.get("to") == "network_module"
        and "3.3V" in str(edge.get("label") or "")
        for edge in edges
    )
    assert any(
        edge.get("to") == "network_module"
        and "GND" in str(edge.get("label") or "").upper()
        for edge in edges
    )


def test_unique_compute_owner_can_hold_provisional_standard_bus_without_claiming_compatibility():
    architecture = {
        "components": [
            {
                "id": "compute",
                "label": "Companion computer",
                "type": "Computer",
                "role": "High-level compute",
                "pins": ["19V", "GND"],
            },
            {
                "id": "module",
                "label": "PCIe accelerator module",
                "type": "Communication",
                "role": "Required PCIe host-attached module",
                "pins": ["PCIe", "3V3", "GND"],
                "required": True,
            },
        ],
        "connections": [],
    }
    repaired = repair_unambiguous_peripheral_harnesses(architecture)
    edge = next(edge for edge in repaired["connections"] if edge.get("protocol") == "pcie")
    assert edge["compatibility_status"] == "uncertain"
    assert edge["from"] == "compute"
    assert edge["to"] == "module"
    assert repaired["components"][1]["host_component_id"] == "compute"


def test_dry_contact_is_normalized_as_passive_control_not_powered_sensor():
    architecture = {
        "components": [
            {
                "id": "controller",
                "label": "Safety controller",
                "type": "Controller",
                "role": "Reads safety inputs",
                "pins": ["GPIO_SAFETY", "GND"],
            },
            {
                "id": "bumper",
                "label": "Collision bumper switch",
                "type": "Sensor",
                "role": "Normally closed dry contact",
                "pins": ["NC", "COM"],
                "capabilities": ["consumes_power", "requires_positive_supply", "requires_return"],
                "required": True,
            },
        ],
        "connections": [
            {
                "id": "bumper_nc",
                "from": "controller", "to": "bumper",
                "source_component_id": "controller", "target_component_id": "bumper",
                "from_pin": "GPIO_SAFETY", "to_pin": "NC",
                "label": "BUMPER_NC", "wire_kind": "data", "kind": "control",
                "classification": "control", "compatibility_status": "incompatible",
            }
        ],
    }
    repaired = repair_unambiguous_peripheral_harnesses(architecture)
    bumper = next(item for item in repaired["components"] if item["id"] == "bumper")
    edge = repaired["connections"][0]
    assert {"dry_contact", "passive"} <= set(bumper["capabilities"])
    assert "consumes_power" not in bumper["capabilities"]
    assert bumper["power_requirements"]["requires_positive_supply"] is False
    assert edge["protocol"] == "dry_contact"
    assert edge["compatibility_status"] == "unverified"
    assert edge["target_interface_id"].startswith("bumper_")


def test_driver_actuator_transport_mismatch_is_one_atomic_root_cause():
    architecture = {
        "components": [
            {
                "id": "motor_driver",
                "label": "Dual H-bridge brushed motor driver",
                "type": "Driver",
                "capabilities": ["driver"],
                "pins": ["M1+", "M1-", "M2+", "M2-"],
            },
            {
                "id": "left_actuator",
                "label": "Serial smart servo actuator",
                "type": "Actuator",
                "capabilities": ["actuator"],
                "role": "DYNAMIXEL TTL half-duplex smart servo",
                "pins": ["TTL_BUS", "12V", "GND"],
            },
        ],
        "connections": [
            {
                "id": "left_output",
                "from": "motor_driver", "to": "left_actuator",
                "source_component_id": "motor_driver", "target_component_id": "left_actuator",
                "label": "M1 output", "wire_kind": "power", "kind": "resource",
                "classification": "positive_power", "compatibility_status": "incompatible",
                "reason": "Serial actuator cannot be driven by a brushed H-bridge output.",
            }
        ],
    }
    issues = validate_interface_compatibility_contracts(architecture) + validate_driver_paths(architecture)
    report = build_electronic_validation_report(issues)
    assert any(item["rule_id"] == "ACTUATOR.DRIVER_PROTOCOL_MISMATCH" for item in report["issues"])
    assert report["root_cause_counts"]["structural_blockers"] == 1
    group = report["root_cause_groups"][0]
    assert "ACTUATOR.DRIVER_PROTOCOL_MISMATCH" in group["rule_ids"]
    assert all(item["root_cause_id"] == group["id"] for item in report["issues"])


def test_generic_incompatible_endpoint_is_a_typed_hard_blocker():
    architecture = {
        "components": [
            {"id": "source", "label": "Source", "type": "Controller", "pins": ["OUT"]},
            {"id": "sink", "label": "Sink", "type": "Communication", "pins": ["IN"]},
        ],
        "connections": [
            {
                "id": "bad_link",
                "from": "source", "to": "sink",
                "source_component_id": "source", "target_component_id": "sink",
                "label": "Bad link", "wire_kind": "data", "kind": "data",
                "classification": "data", "compatibility_status": "incompatible",
                "reason": "Endpoint constraint dimensions do not overlap.",
            }
        ],
    }
    issues = validate_interface_compatibility_contracts(architecture)
    assert len(issues) == 1
    assert issues[0]["rule_id"] == "INTERFACE.INCOMPATIBLE_ENDPOINTS"
    assert issues[0]["severity"] == "structural_blocker"


def test_incomplete_dry_contact_reports_one_contact_contract_not_power_errors():
    architecture = {
        "components": [
            {
                "id": "controller", "label": "Controller", "type": "Controller",
                "pins": ["GPIO", "GND"], "capabilities": ["controller"],
            },
            {
                "id": "switch", "label": "Mechanical limit switch", "type": "Sensor",
                "pins": ["NC", "COM"], "capabilities": ["dry_contact", "passive"],
                "required": True,
            },
        ],
        "connections": [
            {
                "id": "switch_nc", "from": "switch", "to": "controller",
                "source_component_id": "switch", "target_component_id": "controller",
                "from_pin": "NC", "to_pin": "GPIO", "label": "NC contact sense",
                "wire_kind": "data", "kind": "control", "classification": "control",
                "protocol": "dry_contact", "compatibility_status": "unverified",
            }
        ],
    }
    issues = validate_passive_contact_paths(architecture)
    assert [item["rule_id"] for item in issues] == ["CONTACT.MISSING_REFERENCE"]
    assert issues[0]["required_fields"] == ["common_reference_or_documented_safety_loop"]
    assert issues[0]["root_cause_family"] == "passive_contact_contract"
