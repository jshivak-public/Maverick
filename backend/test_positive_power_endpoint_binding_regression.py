from __future__ import annotations

from architecture.electronic_engine import run_electronic_engine


def _interface(
    interface_id: str,
    component_id: str,
    pin: str,
    *,
    kind: str,
    direction: str,
    voltage_domain,
    role: str,
) -> dict:
    return {
        "id": interface_id,
        "component_id": component_id,
        "name": pin,
        "pin": pin,
        "interface_kind": kind,
        "kind": kind,
        "direction": direction,
        "interface_role": role,
        "voltage_domain": voltage_domain,
        "signal_roles": ["GROUND"] if kind == "ground" else ["POSITIVE"],
        "current_role": "return" if kind == "ground" else ("source" if direction == "output" else "sink"),
        "verification_status": "verified",
    }


def _architecture() -> dict:
    return {
        "title": "Endpoint binding regression",
        "materials": [],
        "components": [
            {
                "id": "battery",
                "label": "25.6 V battery",
                "type": "Battery pack",
                "voltage": "25.6 V nominal",
                "capabilities": ["provides_power"],
                "typed_interfaces": [
                    _interface(
                        "battery_positive", "battery", "BAT+",
                        kind="power_source", direction="output",
                        voltage_domain={"nominal_v": 25.6}, role="load_output",
                    ),
                    _interface(
                        "battery_negative", "battery", "BAT-",
                        kind="ground", direction="output",
                        voltage_domain=0.0, role="ground_reference",
                    ),
                ],
            },
            {
                "id": "logic_12v",
                "label": "12 V logic regulator",
                "type": "DC-DC converter",
                "voltage": "18-36 V input, 12 V output",
                "capabilities": [
                    "power_conversion", "provides_power", "consumes_power",
                    "requires_positive_supply", "requires_return",
                ],
                "power_requirements": {
                    "requires_positive_supply": True,
                    "requires_return": True,
                    "input_voltage_min_v": 18.0,
                    "input_voltage_max_v": 36.0,
                    "output_voltage_v": 12.0,
                },
                "typed_interfaces": [
                    _interface(
                        "logic_vin", "logic_12v", "VIN+",
                        kind="power_input", direction="input",
                        voltage_domain={"min_v": 18.0, "max_v": 36.0}, role="source_input",
                    ),
                    _interface(
                        "logic_vin_return", "logic_12v", "VIN-",
                        kind="ground", direction="input",
                        voltage_domain=0.0, role="ground_reference",
                    ),
                    _interface(
                        "logic_vout", "logic_12v", "VOUT+",
                        kind="power_source", direction="output",
                        voltage_domain={"nominal_v": 12.0}, role="regulated_output",
                    ),
                    _interface(
                        "logic_vout_return", "logic_12v", "VOUT-",
                        kind="ground", direction="output",
                        voltage_domain=0.0, role="ground_reference",
                    ),
                ],
            },
        ],
        "connections": [
            {
                "id": "c10",
                "from": "battery",
                "to": "logic_12v",
                "source_component_id": "battery",
                "target_component_id": "logic_12v",
                # Both endpoint ids are deliberately wrong: BAT- -> VOUT+.
                "source_interface_id": "battery_negative",
                "from_interface_id": "battery_negative",
                "target_interface_id": "logic_vout",
                "to_interface_id": "logic_vout",
                "source_pin": "BAT-",
                "from_pin": "BAT-",
                "target_pin": "VOUT+",
                "to_pin": "VOUT+",
                "classification": "positive_power",
                "connection_kind": "positive_power",
                "wire_kind": "power",
                "power_conductors": ["positive"],
            },
            {
                "id": "c10_return",
                "from": "battery",
                "to": "logic_12v",
                "source_component_id": "battery",
                "target_component_id": "logic_12v",
                "source_interface_id": "battery_negative",
                "from_interface_id": "battery_negative",
                "target_interface_id": "logic_vin_return",
                "to_interface_id": "logic_vin_return",
                "source_pin": "BAT-",
                "from_pin": "BAT-",
                "target_pin": "VIN-",
                "to_pin": "VIN-",
                "classification": "ground",
                "connection_kind": "ground",
                "wire_kind": "power",
                "power_conductors": ["return"],
            },
        ],
        "workflow_steps": [],
    }


def test_positive_power_edge_rebinds_ground_and_output_endpoints_before_voltage_validation():
    result = run_electronic_engine(_architecture())
    c10 = next(edge for edge in result["architecture"]["connections"] if edge.get("id") == "c10")

    assert c10.get("source_interface_id") == "battery_positive"
    assert c10.get("target_interface_id") == "logic_vin"
    assert c10.get("source_pin") == "BAT+"
    assert c10.get("target_pin") == "VIN+"
    assert not any(
        issue.get("rule_id") == "POWER.VOLTAGE_INCOMPATIBLE"
        and issue.get("subject_id") == "c10"
        for issue in result.get("issues") or []
    )
    repaired_fields = {
        (item.get("rule"), item.get("field"))
        for item in result.get("repair_log") or []
    }
    assert ("REPAIR.POSITIVE_POWER_ENDPOINT_BINDING", "source_endpoint") in repaired_fields
    assert ("REPAIR.POSITIVE_POWER_ENDPOINT_BINDING", "target_endpoint") in repaired_fields


def test_unresolved_zero_volt_positive_binding_is_confirmation_not_structural_blocker():
    architecture = _architecture()
    # Remove the unique positive alternatives so no deterministic rebind is possible.
    architecture["components"][0]["typed_interfaces"] = [
        architecture["components"][0]["typed_interfaces"][1]
    ]
    architecture["components"][1]["typed_interfaces"] = [
        architecture["components"][1]["typed_interfaces"][2],
        architecture["components"][1]["typed_interfaces"][3],
    ]
    result = run_electronic_engine(architecture)
    matching = [
        issue for issue in result.get("issues") or []
        if issue.get("subject_id") == "c10"
    ]
    assert any(issue.get("rule_id") == "POWER.POSITIVE_ENDPOINT_BOUND_TO_REFERENCE" for issue in matching)
    assert not any(issue.get("severity") == "structural_blocker" for issue in matching)



def _output_only_converter_architecture() -> dict:
    return {
        "title": "Battery-fed converter endpoint regression",
        "materials": [],
        "components": [
            {
                "id": "battery_pack",
                "label": "25.6 V LiFePO4 battery pack",
                "type": "Battery pack",
                "voltage": "25.6 V nominal, 29.2 V fully charged",
                "output_voltage_min_v": 25.6,
                "output_voltage_max_v": 29.2,
                "capabilities": ["provides_power"],
                "typed_interfaces": [
                    _interface(
                        "battery_pack_positive", "battery_pack", "BAT+",
                        kind="power_source", direction="output",
                        voltage_domain={"min_v": 25.6, "max_v": 29.2}, role="load_output",
                    ),
                    _interface(
                        "battery_pack_return", "battery_pack", "BAT-",
                        kind="ground", direction="output",
                        voltage_domain=0.0, role="ground_reference",
                    ),
                ],
            },
            {
                "id": "buck_19v_regulator",
                "label": "19 V Jetson regulator",
                "type": "DC-DC buck regulator",
                "voltage": "19 V regulated output",
                "output_voltage_v": 19.0,
                "capabilities": ["power_conversion", "provides_power", "consumes_power"],
                # The model omitted VIN+ and incorrectly bound the feed to VOUT+.
                "typed_interfaces": [
                    _interface(
                        "buck_19v_output", "buck_19v_regulator", "VOUT+",
                        kind="power_source", direction="output",
                        voltage_domain=19.0, role="regulated_output",
                    ),
                    _interface(
                        "buck_19v_return", "buck_19v_regulator", "VOUT-",
                        kind="ground", direction="output",
                        voltage_domain=0.0, role="ground_reference",
                    ),
                ],
            },
            {
                "id": "buck_5v_regulator",
                "label": "5 V logic regulator",
                "type": "DC-DC buck regulator",
                "voltage": "5 V regulated output",
                "output_voltage_v": 5.0,
                "capabilities": ["power_conversion", "provides_power", "consumes_power"],
                "typed_interfaces": [
                    _interface(
                        "buck_5v_output", "buck_5v_regulator", "VOUT+",
                        kind="power_source", direction="output",
                        voltage_domain=5.0, role="regulated_output",
                    ),
                    _interface(
                        "buck_5v_return", "buck_5v_regulator", "VOUT-",
                        kind="ground", direction="output",
                        voltage_domain=0.0, role="ground_reference",
                    ),
                ],
            },
        ],
        "connections": [
            {
                "id": "c5",
                "from": "battery_pack",
                "to": "buck_19v_regulator",
                "source_component_id": "battery_pack",
                "target_component_id": "buck_19v_regulator",
                "source_interface_id": "battery_pack_positive",
                "target_interface_id": "buck_19v_output",
                "from_interface_id": "battery_pack_positive",
                "to_interface_id": "buck_19v_output",
                "source_pin": "BAT+",
                "target_pin": "VOUT+",
                "from_pin": "BAT+",
                "to_pin": "VOUT+",
                "classification": "positive_power",
                "connection_kind": "positive_power",
                "wire_kind": "power",
                "power_conductors": ["positive"],
            },
            {
                "id": "c9",
                "from": "battery_pack",
                "to": "buck_5v_regulator",
                "source_component_id": "battery_pack",
                "target_component_id": "buck_5v_regulator",
                "source_interface_id": "battery_pack_positive",
                "target_interface_id": "buck_5v_output",
                "from_interface_id": "battery_pack_positive",
                "to_interface_id": "buck_5v_output",
                "source_pin": "BAT+",
                "target_pin": "VOUT+",
                "from_pin": "BAT+",
                "to_pin": "VOUT+",
                "classification": "positive_power",
                "connection_kind": "positive_power",
                "wire_kind": "power",
                "power_conductors": ["positive"],
            },
        ],
        "workflow_steps": [],
    }


def test_battery_feeds_output_only_converters_through_synthesized_vin_not_vout():
    result = run_electronic_engine(_output_only_converter_architecture())
    connections = {edge["id"]: edge for edge in result["architecture"]["connections"]}

    for connection_id in ("c5", "c9"):
        edge = connections[connection_id]
        assert edge["target_pin"] == "VIN+"
        assert edge["target_interface_id"].endswith("_vin_positive")
        assert not any(
            issue.get("rule_id") == "POWER.VOLTAGE_INCOMPATIBLE"
            and issue.get("subject_id") == connection_id
            for issue in result["issues"]
        )

    assert not result["structural_blockers"]
    assert {
        issue.get("rule_id") for issue in result["verification_items"]
    } >= {"POWER.VOLTAGE_UNKNOWN"}
    repair_rules = {item.get("rule") for item in result["repair_log"]}
    assert "REPAIR.SYNTHESIZE_CONVERTER_INPUT" in repair_rules
    assert "REPAIR.CONVERTER_POWER_DIRECTION_BINDING" in repair_rules


def test_converter_output_interface_alone_is_enough_to_recover_missing_vin_side():
    architecture = _output_only_converter_architecture()
    for component in architecture["components"]:
        if component["id"].startswith("buck_"):
            component.pop("output_voltage_v", None)
    result = run_electronic_engine(architecture)
    assert not result["structural_blockers"]
    connections = {edge["id"]: edge for edge in result["architecture"]["connections"]}
    assert connections["c5"]["target_pin"] == "VIN+"
    assert connections["c9"]["target_pin"] == "VIN+"
