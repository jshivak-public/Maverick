from schematic_validation import validate_schematic_state


def _state():
    return {
        "generatedFromArchitecture": True,
        "schematicParts": [
            {
                "id": "arch_source",
                "architectureNodeId": "source",
                "label": "Source",
                "pins": [{"number": "1", "label": "+"}, {"number": "2", "label": "-"}],
            },
            {
                "id": "arch_load",
                "architectureNodeId": "load",
                "label": "Load",
                "pins": [{"number": "1", "label": "VIN"}, {"number": "2", "label": "GND"}],
            },
        ],
        "traces": [
            {
                "points": [{"pinId": "arch_source-pin-1"}, {"pinId": "arch_load-pin-1"}],
                "sourceArchitectureEdgeId": "power",
                "sourceConductorIndex": 0,
                "fromArchitectureNodeId": "source",
                "toArchitectureNodeId": "load",
                "netId": "VBAT:1",
            },
            {
                "points": [{"pinId": "arch_source-pin-2"}, {"pinId": "arch_load-pin-2"}],
                "sourceArchitectureEdgeId": "return",
                "sourceConductorIndex": 0,
                "fromArchitectureNodeId": "source",
                "toArchitectureNodeId": "load",
                "netId": "GND:1",
            },
        ],
        "sourceGraph": {
            "nodes": [{"id": "source"}, {"id": "load"}],
            "edges": [
                {"id": "power", "conductorIndex": 0, "from": "source", "to": "load"},
                {"id": "return", "conductorIndex": 0, "from": "source", "to": "load"},
            ],
        },
    }


def test_complete_conversion_passes_structurally():
    result = validate_schematic_state(_state())
    assert result["status"] == "structurally_complete"
    assert result["counts"]["structural_blockers"] == 0
    assert result["stats"]["mapped_source_connection_count"] == 2


def test_missing_trace_is_a_structural_blocker():
    state = _state()
    state["traces"] = state["traces"][:1]
    result = validate_schematic_state(state)
    assert result["status"] == "needs_structural_fix"
    assert any(issue["code"] == "SCHEMATIC.SOURCE_CONNECTION_MISSING" for issue in result["issues"])


def test_missing_pin_endpoint_is_a_structural_blocker():
    state = _state()
    state["traces"][0]["points"][1]["pinId"] = "missing-pin"
    result = validate_schematic_state(state)
    assert any(issue["code"] == "SCHEMATIC.TRACE_ENDPOINT_MISSING" for issue in result["issues"])


def test_same_pin_cannot_belong_to_distinct_nets():
    state = _state()
    state["traces"][1]["points"][0]["pinId"] = "arch_source-pin-1"
    result = validate_schematic_state(state)
    assert any(issue["code"] == "SCHEMATIC.PIN_NET_CONFLICT" for issue in result["issues"])


def test_conversion_issues_are_preserved_without_architecture_specific_rules():
    state = _state()
    state["conversionIssues"] = [{
        "code": "CONVERSION.AMBIGUOUS_CONDUCTOR_BUNDLE",
        "severity": "verification",
        "subjectId": "edge-x",
        "message": "Review aggregate conductor mapping.",
    }]
    result = validate_schematic_state(state)
    assert result["counts"]["verification"] == 1
    assert result["counts"]["structural_blockers"] == 0


def test_explicit_vcc_and_ground_pins_must_be_connected():
    state = {
        "schematicParts": [
            {
                "id": "controller",
                "type": "Controller",
                "label": "Controller",
                "pins": [
                    {"number": "1", "label": "VCC", "electrical_type": "power_in"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                    {"number": "3", "label": "IO", "electrical_type": "bidirectional"},
                ],
            }
        ],
        "traces": [],
    }
    result = validate_schematic_state(state)
    codes = {issue["code"] for issue in result["issues"]}
    assert "SCHEMATIC.POWER_INPUT_UNCONNECTED" in codes
    assert "SCHEMATIC.RETURN_UNCONNECTED" in codes
    assert result["status"] == "needs_structural_fix"


def test_explicit_physical_terminal_alias_inherits_connectivity_without_duplicate_trace():
    state = _state()
    load = state["schematicParts"][1]
    load["label"] = "Eachine LCD5802D ground monitor"
    load["pins"].append({
        "number": "POWER",
        "label": "POWER",
        "electrical_type": "power_in",
        "physical_terminal_id": "barrel-center",
        "equivalent_pin_ids": ["arch_load-pin-1"],
    })
    load["pins"][0]["physical_terminal_id"] = "barrel-center"
    result = validate_schematic_state(state)
    assert not any(
        issue["code"] == "SCHEMATIC.POWER_INPUT_UNCONNECTED"
        and issue.get("subjectId") == "arch_load-pin-POWER"
        for issue in result["issues"]
    )
    assert len(state["traces"]) == 2


def test_positive_and_negative_must_not_share_one_pin():
    state = {
        "schematicParts": [
            {
                "id": "battery_contacts",
                "type": "connector",
                "label": "Battery contacts",
                "pins": [{"number": "1", "label": "cell positive and negative"}],
            }
        ],
        "traces": [],
    }
    result = validate_schematic_state(state)
    assert any(
        issue["code"] == "SCHEMATIC.COMBINED_POWER_RETURN_PIN"
        for issue in result["issues"]
    )


def test_disconnected_pin_groups_cannot_reuse_one_net_id():
    state = {
        "schematicParts": [
            {
                "id": part_id,
                "type": "connector",
                "label": part_id,
                "pins": [{"number": "1", "label": "SIG"}],
            }
            for part_id in ("a", "b", "c", "d")
        ],
        "traces": [
            {
                "points": [{"pinId": "a-pin-1"}, {"pinId": "b-pin-1"}],
                "netId": "SIGNAL:1",
            },
            {
                "points": [{"pinId": "c-pin-1"}, {"pinId": "d-pin-1"}],
                "netId": "SIGNAL:1",
            },
        ],
    }
    result = validate_schematic_state(state)
    assert any(issue["code"] == "SCHEMATIC.NET_DISCONNECTED" for issue in result["issues"])


def test_repeated_physical_devices_must_have_separate_symbols():
    state = {
        "schematicParts": [
            {
                "id": "motor_group",
                "architectureNodeId": "motors",
                "architectureQuantity": 4,
                "type": "Actuator",
                "label": "Motors",
                "pins": [{"number": "1", "label": "Phase A/B/C"}],
            }
        ],
        "traces": [],
    }
    result = validate_schematic_state(state)
    assert any(
        issue["code"] == "SCHEMATIC.REPEATED_COMPONENT_NOT_EXPANDED"
        for issue in result["issues"]
    )



def test_compact_bt_supply_and_return_pins_are_recognized_when_connected():
    state = {
        "schematicParts": [
            {
                "id": "battery",
                "type": "Power Source",
                "label": "Battery",
                "pins": [
                    {"number": "1", "label": "BT2.0 +"},
                    {"number": "2", "label": "BT2.0 -"},
                ],
            },
            {
                "id": "module",
                "type": "Controller",
                "label": "Module",
                "pins": [
                    {"number": "1", "label": "BT+", "name": "BT+", "function": "BT+", "electrical_type": "unspecified"},
                    {"number": "2", "label": "GND", "electrical_type": "ground"},
                ],
            },
        ],
        "traces": [
            {"points": [{"pinId": "battery-pin-1"}, {"pinId": "module-pin-1"}], "netId": "VBAT:1", "netClass": "VBAT"},
            {"points": [{"pinId": "battery-pin-2"}, {"pinId": "module-pin-2"}], "netId": "GND:1", "netClass": "GND"},
        ],
    }
    result = validate_schematic_state(state)
    codes = {issue["code"] for issue in result["issues"]}
    assert "SCHEMATIC.POWER_INPUT_UNCONNECTED" not in codes
    assert "SCHEMATIC.RETURN_UNCONNECTED" not in codes
    assert result["counts"]["structural_blockers"] == 0


def test_nonconductive_wireless_relationship_is_not_an_electrical_net():
    state = _state()
    state["traces"].append({
        "points": [{"pinId": "arch_source-pin-1"}, {"pinId": "arch_source-pin-2"}],
        "netId": "RF:1",
        "netClass": "RF",
        "nonConductiveRelationship": True,
    })
    result = validate_schematic_state(state)
    assert not any(issue["code"] == "SCHEMATIC.PIN_NET_CONFLICT" for issue in result["issues"])


def test_visual_power_symbol_without_net_or_stub_is_a_blocker():
    state = _state()
    state["schematicParts"].append({
        "id": "gnd_marker",
        "type": "gnd",
        "visualOnly": True,
        "pins": [{"number": "1", "label": "GND"}],
    })
    result = validate_schematic_state(state)
    assert any(issue["code"] == "SCHEMATIC.POWER_SYMBOL_NET_MISSING" for issue in result["issues"])


def test_visual_power_symbol_bound_by_exact_local_stub_is_valid():
    state = _state()
    state["schematicParts"].append({
        "id": "gnd_marker",
        "type": "gnd",
        "label": "GND",
        "visualOnly": True,
        "netId": "GND:1",
        "netClass": "GND",
        "pins": [{"number": "1", "label": "GND"}],
    })
    state["traces"].append({
        "visualOnly": True,
        "directNetLabelStub": True,
        "netLabelTrace": True,
        "points": [{"pinId": "arch_load-pin-2"}, {"pinId": "gnd_marker-pin-1"}],
        "netId": "GND:1",
        "netClass": "GND",
    })
    result = validate_schematic_state(state)
    assert not any(issue["code"].startswith("SCHEMATIC.POWER_SYMBOL") for issue in result["issues"])



def test_global_net_label_on_each_local_group_bridges_unlabeled_support_pins():
    parts = [
        {"id": "source", "type": "Controller", "label": "Bus source", "pins": [{"number": "1", "label": "GND"}]},
        {"id": "cap_a", "type": "Capacitor", "label": "C1", "pins": [{"number": "1", "label": "A"}, {"number": "2", "label": "B"}]},
        {"id": "load", "type": "Sensor", "label": "Load", "pins": [{"number": "1", "label": "GND"}]},
        {"id": "cap_b", "type": "Capacitor", "label": "C2", "pins": [{"number": "1", "label": "A"}, {"number": "2", "label": "B"}]},
        {"id": "label_a", "type": "net_label", "label": "GND", "visualOnly": True, "pins": [{"number": "1", "label": "GND"}]},
        {"id": "label_b", "type": "net_label", "label": "GND", "visualOnly": True, "pins": [{"number": "1", "label": "GND"}]},
    ]
    traces = [
        {"points": [{"pinId": "source-pin-1"}, {"pinId": "cap_a-pin-2"}], "netId": "GND", "netClass": "GND"},
        {"points": [{"pinId": "load-pin-1"}, {"pinId": "cap_b-pin-2"}], "netId": "GND", "netClass": "GND"},
        {"visualOnly": True, "netLabelTrace": True, "directNetLabelStub": True, "netId": "GND", "netClass": "GND",
         "points": [{"pinId": "source-pin-1"}, {"pinId": "label_a-pin-1"}]},
        {"visualOnly": True, "netLabelTrace": True, "directNetLabelStub": True, "netId": "GND", "netClass": "GND",
         "points": [{"pinId": "load-pin-1"}, {"pinId": "label_b-pin-1"}]},
    ]
    result = validate_schematic_state({"schematicParts": parts, "traces": traces})
    assert not any(issue["code"] == "SCHEMATIC.NET_DISCONNECTED" for issue in result["issues"])

def test_source_positive_without_negative_return_is_a_blocker():
    state = _state()
    state["schematicParts"][0]["type"] = "Power Source"
    state["schematicParts"][0]["label"] = "Battery"
    state["traces"] = [state["traces"][0]]
    state["sourceGraph"]["edges"] = [state["sourceGraph"]["edges"][0]]
    result = validate_schematic_state(state)
    assert any(issue["code"] == "SCHEMATIC.SOURCE_RETURN_UNCONNECTED" for issue in result["issues"])


def test_rendered_route_integrity_issues_are_authoritative_blockers():
    state = _state()
    state["renderedRouteIssues"] = [{
        "code": "SCHEMATIC.ROUTE_END_NOT_SNAPPED",
        "severity": "structural_blockers",
        "subjectId": "VBAT:1",
        "subjectType": "net",
        "message": "Rendered endpoint does not meet the pin anchor.",
        "focus": {"kind": "net", "netId": "VBAT:1"},
    }]
    result = validate_schematic_state(state)
    assert any(issue["code"] == "SCHEMATIC.ROUTE_END_NOT_SNAPPED" for issue in result["issues"])


def test_render_only_route_failure_does_not_invalidate_logical_topology():
    state = _state()
    state["renderedRouteIssues"] = [{
        "code": "SCHEMATIC.ROUTE_END_ANCHOR_MISSING",
        "severity": "structural_blockers",
        "subjectId": "VBAT:1",
        "subjectType": "net",
        "message": "The renderer could not place the final segment.",
        "logicalConnectivityIntact": True,
    }]
    result = validate_schematic_state(state)
    assert result["counts"]["structural_blockers"] == 0
    assert any(
        issue["code"] == "SCHEMATIC.ROUTE_END_ANCHOR_MISSING" and issue["severity"] == "verification"
        for issue in result["issues"]
    )


def test_buck_vin_and_vout_negative_pins_are_valid_ground_returns():
    state = {
        "schematicParts": [
            {
                "id": "battery",
                "type": "Power Source",
                "label": "24 V battery",
                "pins": [
                    {"number": "1", "label": "BAT+"},
                    {"number": "2", "label": "BAT-"},
                ],
            },
            {
                "id": "buck",
                "type": "Regulator",
                "label": "5 V buck",
                "pins": [
                    {"number": "1", "label": "VIN+"},
                    {"number": "2", "label": "VIN-"},
                    {"number": "3", "label": "VOUT+"},
                    {"number": "4", "label": "VOUT-"},
                ],
            },
            {
                "id": "load",
                "type": "Controller",
                "label": "Controller",
                "pins": [
                    {"number": "1", "label": "5V"},
                    {"number": "2", "label": "GND"},
                ],
            },
        ],
        "traces": [
            {"points": [{"pinId": "battery-pin-1"}, {"pinId": "buck-pin-1"}], "netId": "VBAT:1", "netClass": "VBAT"},
            {"points": [{"pinId": "battery-pin-2"}, {"pinId": "buck-pin-2"}], "netId": "GND:1", "netClass": "GND"},
            {"points": [{"pinId": "battery-pin-2"}, {"pinId": "buck-pin-4"}], "netId": "GND:1", "netClass": "GND"},
            {"points": [{"pinId": "buck-pin-3"}, {"pinId": "load-pin-1"}], "netId": "5V:1", "netClass": "5V"},
            {"points": [{"pinId": "buck-pin-4"}, {"pinId": "load-pin-2"}], "netId": "GND:1", "netClass": "GND"},
        ],
    }
    result = validate_schematic_state(state)
    assert not any(issue["code"] == "SCHEMATIC.POWER_RETURN_POLARITY_CONFLICT" for issue in result["issues"])


def test_rendered_semantic_mismatch_is_an_authoritative_blocker():
    state = _state()
    state["renderedSemanticIssues"] = [{
        "code": "SCHEMATIC.LOCAL_SUPPORT_ROUTE_MISSING",
        "severity": "structural_blockers",
        "subjectId": "cap_vbat",
        "subjectType": "connection",
        "message": "The capacitor route was hidden behind a global label.",
        "focus": {"kind": "net", "netId": "VBAT:1"},
    }]
    result = validate_schematic_state(state)
    assert any(issue["code"] == "SCHEMATIC.LOCAL_SUPPORT_ROUTE_MISSING" for issue in result["issues"])
    assert result["counts"]["structural_blockers"] >= 1


def test_passive_switch_common_on_fused_positive_is_not_a_return_conflict():
    state = {
        "schematicParts": [
            {
                "id": "battery",
                "type": "Power Source",
                "label": "24 V battery",
                "pins": [{"number": "1", "label": "BAT+"}, {"number": "2", "label": "BAT-"}],
            },
            {
                "id": "estop",
                "type": "Switch",
                "label": "Emergency-stop NC contact",
                "pins": [{"number": "1", "label": "COM"}, {"number": "2", "label": "NC"}],
            },
            {
                "id": "coil",
                "type": "Load",
                "label": "Contactor coil",
                "pins": [{"number": "1", "label": "COIL+"}, {"number": "2", "label": "COIL-"}],
            },
        ],
        "traces": [
            {"points": [{"pinId": "battery-pin-1"}, {"pinId": "estop-pin-1"}], "netId": "POWER_FUSED", "netClass": "POWER"},
            {"points": [{"pinId": "estop-pin-2"}, {"pinId": "coil-pin-1"}], "netId": "COIL_POWER", "netClass": "POWER"},
            {"points": [{"pinId": "battery-pin-2"}, {"pinId": "coil-pin-2"}], "netId": "GND_COMMON", "netClass": "GND"},
        ],
    }
    result = validate_schematic_state(state)
    assert not any(issue["code"] == "SCHEMATIC.POWER_RETURN_POLARITY_CONFLICT" for issue in result["issues"])


def test_global_net_labels_make_semantic_fanout_electrically_connected():
    parts = [
        {"id": "source", "type": "Controller", "label": "Bus source", "pins": [{"number": "1", "label": "SCL"}]},
        {"id": "load_a", "type": "Sensor", "label": "A", "pins": [{"number": "1", "label": "SCL"}]},
        {"id": "load_b", "type": "Sensor", "label": "B", "pins": [{"number": "1", "label": "SCL"}]},
        {"id": "load_c", "type": "Sensor", "label": "C", "pins": [{"number": "1", "label": "SCL"}]},
    ]
    traces = [
        {"points": [{"pinId": "source-pin-1"}, {"pinId": "load_a-pin-1"}], "netId": "I2C_SCL", "netClass": "I2C"},
        {"points": [{"pinId": "load_b-pin-1"}, {"pinId": "load_c-pin-1"}], "netId": "I2C_SCL", "netClass": "I2C"},
    ]
    for index, part in enumerate(parts):
        marker_id = f"label_{index}"
        traces.append({
            "visualOnly": True,
            "netLabelTrace": True,
            "directNetLabelStub": True,
            "netId": "I2C_SCL",
            "netClass": "I2C",
            "points": [{"pinId": f"{part['id']}-pin-1"}, {"pinId": f"{marker_id}-pin-1"}],
        })
    state = {
        "schematicParts": parts + [
            {
                "id": f"label_{index}",
                "type": "net_label",
                "label": "I2C_SCL",
                "visualOnly": True,
                "pins": [{"number": "1", "label": "I2C_SCL"}],
            }
            for index in range(4)
        ],
        "traces": traces,
    }
    result = validate_schematic_state(state)
    assert not any(issue["code"] == "SCHEMATIC.NET_DISCONNECTED" for issue in result["issues"])
