from copy import deepcopy

from schematic_auditor import (
    _audit,
    _execute_operation,
    _validate_operation,
)


def state_with_wireless_ground():
    return {
        "schematicRevision": 1,
        "architectureSourceRevision": 4,
        "schematicParts": [
            {"id": "tx", "type": "Communication", "pins": [{"number": "1", "label": "Antenna"}]},
            {"id": "rx", "type": "Communication", "pins": [{"number": "1", "label": "Antenna"}]},
        ],
        "traces": [{
            "id": "wireless",
            "points": [{"pinId": "tx-pin-1"}, {"pinId": "rx-pin-1"}],
            "netId": "GND:1",
            "netClass": "GND",
            "wirelessLink": True,
            "label": "Wireless 2.4 GHz RF",
        }],
    }


def test_audit_classifies_wireless_ground_and_proposes_restricted_operation():
    result = _audit(state_with_wireless_ground(), 1, 4, {})
    issue = next(item for item in result["issues"] if item["code"] == "SCHEMATIC.WIRELESS_CLASSIFIED_AS_GROUND")
    assert issue["category"] == "automatically_repairable"
    assert issue["proposed_operations"][0]["operation"] == "update_net_class"


def test_operation_schema_rejects_missing_fields():
    errors = _validate_operation({"operation": "update_net_class"})
    assert errors
    assert any("Missing required" in error for error in errors)


def test_revision_mismatch_is_rejected_without_mutation():
    state = state_with_wireless_ground()
    audit = _audit(state, 1, 4, {})
    operation = audit["operations"][0]
    operation = {**operation, "expected_schematic_revision": 99}
    result = _execute_operation(state, operation, 1, 4, {})
    assert not result["committed"]
    assert state["traces"][0]["netClass"] == "GND"


def test_wireless_ground_repair_commits_and_preserves_input_snapshot():
    state = state_with_wireless_ground()
    before = deepcopy(state)
    operation = _audit(state, 1, 4, {})["operations"][0]
    result = _execute_operation(state, operation, 1, 4, {})
    assert result["committed"]
    assert result["schematic_state"]["traces"][0]["netClass"] == "RF"
    assert result["schematic_state"]["traces"][0]["nonConductiveRelationship"] is True
    assert state == before


def test_route_integrity_repair_removes_intermediate_geometry_and_issue():
    state = {
        "schematicRevision": 2,
        "architectureSourceRevision": 4,
        "schematicParts": [
            {"id": "a", "type": "connector", "pins": [{"number": "1", "label": "SIG"}]},
            {"id": "b", "type": "connector", "pins": [{"number": "1", "label": "SIG"}]},
        ],
        "traces": [{
            "id": "trace1",
            "points": [{"pinId": "a-pin-1"}, {"x": 100, "y": 300}, {"pinId": "b-pin-1"}],
            "netId": "SIGNAL:1",
            "netClass": "SIGNAL",
        }],
        "renderedRouteIssues": [{
            "code": "SCHEMATIC.ROUTE_END_NOT_SNAPPED",
            "severity": "structural_blockers",
            "subjectId": "SIGNAL:1",
            "focus": {"kind": "net", "netId": "SIGNAL:1"},
            "message": "The route endpoint is not snapped.",
        }],
    }
    operation = _audit(state, 2, 4, {})["operations"][0]
    result = _execute_operation(state, operation, 2, 4, {})
    assert result["committed"]
    assert len(result["schematic_state"]["traces"][0]["points"]) == 2
    assert result["schematic_state"]["renderedRouteIssues"] == []


def test_evidence_required_operation_is_rejected_without_evidence():
    state = state_with_wireless_ground()
    operation = {
        "operation_id": "lookup_op",
        "operation": "update_net_label",
        "reason": "Datasheet-dependent label",
        "rule_ids": ["SCHEMATIC.SUPPORT_VALUE_VERIFY"],
        "evidence_ids": [],
        "expected_schematic_revision": 1,
        "architecture_source_revision": 4,
        "confidence": 1,
        "approval_required": False,
        "expected_result": {"label": "verified"},
        "issue_category": "repairable_after_lookup",
        "net_id": "GND:1",
        "label": "verified",
    }
    result = _execute_operation(state, operation, 1, 4, {})
    assert not result["committed"]
    assert "Evidence-required" in result["reason"]


def test_missing_battery_return_is_not_physically_allocated_from_architecture_intent():
    state = {
        "schematicRevision": 1,
        "architectureSourceRevision": 7,
        "generatedFromArchitecture": True,
        "schematicParts": [
            {
                "id": "battery",
                "label": "Flight Battery",
                "type": "Power Source",
                "architectureNodeId": "battery_node",
                "pins": [
                    {"number": "1", "label": "BAT+"},
                    {"number": "2", "label": "BAT-"},
                ],
            },
            {
                "id": "esc",
                "label": "ESC",
                "type": "Driver",
                "architectureNodeId": "esc_node",
                "pins": [
                    {"number": "1", "label": "VBAT"},
                    {"number": "2", "label": "GND"},
                ],
            },
        ],
        "traces": [
            {
                "id": "battery_positive",
                "points": [{"pinId": "battery-pin-1"}, {"pinId": "esc-pin-1"}],
                "netId": "VBAT:1",
                "netClass": "VBAT",
                "sourceArchitectureEdgeId": "battery_power",
                "sourceConductorIndex": 0,
            }
        ],
        "sourceGraph": {
            "nodes": [
                {"id": "battery_node"},
                {"id": "esc_node"},
            ],
            "edges": [
                {
                    "id": "battery_power",
                    "from": "battery_node",
                    "to": "esc_node",
                    "from_pin": "BAT+",
                    "to_pin": "VBAT",
                    "label": "VBAT",
                    "netId": "VBAT:1",
                    "conductorIndex": 0,
                },
                {
                    "id": "battery_return",
                    "from": "battery_node",
                    "to": "esc_node",
                    "from_pin": "BAT-",
                    "to_pin": "GND",
                    "label": "GND",
                    "netId": "GND:1",
                    "conductorIndex": 0,
                },
            ],
        },
    }

    audit = _audit(state, 1, 7, state["sourceGraph"])
    issue = next(item for item in audit["issues"] if item["code"] == "SCHEMATIC.SOURCE_CONNECTION_MISSING")
    assert issue["proposed_operations"] == []
    assert not any(operation.get("operation") == "connect_schematic_pins" for operation in audit["operations"])


def test_removing_floating_power_symbol_reveals_hidden_source_trace():
    state = {
        "schematicRevision": 1,
        "architectureSourceRevision": 2,
        "schematicParts": [
            {"id": "a", "type": "Power Source", "pins": [{"number": "1", "label": "BAT+"}]},
            {"id": "b", "type": "Driver", "pins": [{"number": "1", "label": "VBAT"}]},
            {
                "id": "marker",
                "type": "vcc",
                "visualOnly": True,
                "netId": "VBAT:1",
                "netClass": "VBAT",
                "pins": [{"number": "1", "label": "VBAT"}],
            },
        ],
        "traces": [
            {
                "id": "rail",
                "points": [{"pinId": "a-pin-1"}, {"pinId": "b-pin-1"}],
                "netId": "VBAT:1",
                "netClass": "VBAT",
                "sourceArchitectureEdgeId": "edge_power",
                "renderAsNetLabel": True,
                "visualLabelEndpointCount": 2,
            },
            {
                "id": "marker_stub",
                "points": [{"pinId": "a-pin-1"}, {"pinId": "marker-pin-1"}],
                "netId": "VBAT:2",
                "netClass": "VBAT",
                "sourceArchitectureEdgeId": "edge_power",
                "visualOnly": True,
                "netLabelTrace": True,
                "directNetLabelStub": True,
            },
        ],
    }
    audit = _audit(state, 1, 2, {})
    operation = next(
        operation
        for issue in audit["issues"]
        for operation in issue.get("proposed_operations", [])
        if operation.get("operation") == "remove_unused_power_symbol"
    )
    result = _execute_operation(state, operation, 1, 2, {})
    assert result["committed"]
    assert all(part.get("id") != "marker" for part in result["schematic_state"]["schematicParts"])
    rail = next(trace for trace in result["schematic_state"]["traces"] if trace.get("id") == "rail")
    assert rail["renderAsNetLabel"] is False
    assert rail["visualLabelEndpointCount"] == 0


def test_shared_patch_exception_is_rejected_without_backend_crash(monkeypatch):
    import schematic_auditor as auditor_module

    state = {
        "schematicRevision": 1,
        "architectureSourceRevision": 2,
        "schematicParts": [
            {"id": "a", "pins": [{"number": "1", "label": "OUT"}]},
            {"id": "b", "pins": [{"number": "1", "label": "IN"}]},
        ],
        "traces": [],
    }
    operation = {
        "operation_id": "connect_a_b",
        "operation": "connect_schematic_pins",
        "reason": "Restore a missing connection.",
        "rule_ids": ["SCHEMATIC.SOURCE_CONNECTION_MISSING"],
        "evidence_ids": [],
        "expected_schematic_revision": 1,
        "architecture_source_revision": 2,
        "confidence": 1,
        "approval_required": False,
        "expected_result": {"connection_restored": True},
        "issue_category": "automatically_repairable",
        "from_pin_id": "a-pin-1",
        "to_pin_id": "b-pin-1",
        "net_id": "SIGNAL:1",
        "net_class": "SIGNAL",
        "label": "Signal",
    }

    def fail_patch(*args, **kwargs):
        raise ValueError("synthetic patch failure")

    monkeypatch.setattr(auditor_module, "apply_shared_schematic_patch", fail_patch)
    result = _execute_operation(state, operation, 1, 2, {}, user_approved=True)
    assert result["committed"] is False
    assert result["status"] == "rejected"
    assert result["error_code"] == "schematic_patch_rejected"
    assert "synthetic patch failure" in result["reason"]
    assert result["schematic_revision_after"] == 1


def test_malformed_optional_patch_field_is_rejected_without_exception():
    state = {
        "schematicRevision": 1,
        "architectureSourceRevision": 2,
        "schematicParts": [
            {"id": "a", "pins": [{"number": "1", "label": "OUT"}]},
            {"id": "b", "pins": [{"number": "1", "label": "IN"}]},
        ],
        "traces": [],
    }
    operation = {
        "operation_id": "connect_bad_index",
        "operation": "connect_schematic_pins",
        "reason": "Restore a missing connection.",
        "rule_ids": ["SCHEMATIC.SOURCE_CONNECTION_MISSING"],
        "evidence_ids": [],
        "expected_schematic_revision": 1,
        "architecture_source_revision": 2,
        "confidence": 1,
        "approval_required": False,
        "expected_result": {"connection_restored": True},
        "issue_category": "automatically_repairable",
        "from_pin_id": "a-pin-1",
        "to_pin_id": "b-pin-1",
        "net_id": "SIGNAL:1",
        "net_class": "SIGNAL",
        "label": "Signal",
        "source_conductor_index": "not-a-number",
    }
    result = _execute_operation(state, operation, 1, 2, {}, user_approved=True)
    assert result["committed"] is False
    assert result["status"] == "rejected"
    assert result["schematic_revision_after"] == 1


def test_return_issue_with_multiple_controller_ground_pads_does_not_allocate_from_labels():
    state = {
        "schematicRevision": 1,
        "architectureSourceRevision": 3,
        "generatedFromArchitecture": True,
        "schematicParts": [
            {
                "id": "fc",
                "label": "F405 flight controller",
                "type": "Controller",
                "generatedFromArchitecture": True,
                "architectureNodeId": "fc_node",
                "pins": [
                    {"number": "1", "label": "5V"},
                    {"number": "2", "label": "GND1"},
                    {"number": "3", "label": "GND2"},
                ],
            },
            {
                "id": "rx",
                "label": "ELRS receiver",
                "type": "Receiver",
                "generatedFromArchitecture": True,
                "architectureNodeId": "rx_node",
                "pins": [
                    {"number": "1", "label": "5V"},
                    {"number": "2", "label": "GND"},
                ],
            },
        ],
        "traces": [
            {
                "id": "rx_power",
                "points": [{"pinId": "fc-pin-1"}, {"pinId": "rx-pin-1"}],
                "netId": "5V_RX",
                "netClass": "POWER",
                "sourceArchitectureEdgeId": "fc_rx_power",
            }
        ],
        "sourceGraph": {
            "nodes": [{"id": "fc_node"}, {"id": "rx_node"}],
            "edges": [
                {"id": "fc_rx_power", "from": "fc_node", "to": "rx_node", "from_pin": "5V", "to_pin": "5V", "label": "5V_RX"},
                {"id": "c_fc_rx_gnd", "from": "fc_node", "to": "rx_node", "from_pin": "GND", "to_pin": "GND", "label": "GND", "netId": "GND"},
            ],
        },
    }
    audit = _audit(state, 1, 3, state["sourceGraph"])
    rx_issue = next(item for item in audit["issues"] if item["code"] == "SCHEMATIC.RETURN_UNCONNECTED" and item.get("subjectLabel") == "ELRS receiver")
    assert rx_issue["proposed_operations"] == []
    assert not any(operation.get("operation") == "connect_schematic_pins" for operation in audit["operations"])
