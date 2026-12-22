from copy import deepcopy

from schematic_patch import apply_patch, patch_program_from_auditor_operation, preview_patch, validate_patch_program


def state():
    return {
        "schematicRevision": 4,
        "architectureSourceRevision": 9,
        "schematicSyncStatus": "synced",
        "schematicParts": [
            {
                "id": "mcu",
                "label": "Controller",
                "reference": "U1",
                "x": 100,
                "y": 80,
                "pins": [
                    {"number": "1", "label": "SDA", "electricalType": "bidirectional", "protocol": "I2C"},
                    {"number": "2", "label": "SCL", "electricalType": "bidirectional", "protocol": "I2C"},
                    {"number": "3", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
                ],
            },
            {
                "id": "sensor",
                "label": "Sensor",
                "x": 340,
                "y": 80,
                "pins": [
                    {"number": "1", "label": "SDA", "electricalType": "bidirectional", "protocol": "I2C"},
                    {"number": "2", "label": "SCL", "electricalType": "bidirectional", "protocol": "I2C"},
                    {"number": "3", "label": "GND", "electricalType": "ground", "voltageDomain": "GND"},
                ],
            },
        ],
        "traces": [
            {"id": "sda", "points": [{"pinId": "mcu-pin-1"}, {"pinId": "sensor-pin-1"}], "netId": "i2c_sda", "netClass": "I2C", "manual": True},
            {"id": "scl", "points": [{"pinId": "mcu-pin-2"}, {"pinId": "sensor-pin-2"}], "netId": "i2c_scl", "netClass": "I2C", "manual": True},
            {"id": "gnd", "points": [{"pinId": "mcu-pin-3"}, {"pinId": "sensor-pin-3"}], "netId": "gnd", "netClass": "GND", "manual": True},
        ],
        "schematicEvidenceRecords": [{"id": "mcu_doc", "part_id": "mcu", "summary": "old controller evidence"}],
        "componentLibrary": {
            "esp32_devkit_v1": {
                "library_key": "esp32_devkit_v1",
                "type": "board_module",
                "name": "ESP32 DevKit V1",
                "partNumber": "ESP32-DEVKIT-V1",
                "pins": [
                    {"number": "4", "label": "GPIO21", "physical_terminal_id": "terminal:esp32:gpio21", "physical_terminal_status": "user_verified", "physical_terminal_authority": True, "source": {"kind": "user_verified"}},
                    {"number": "5", "label": "GPIO22", "physical_terminal_id": "terminal:esp32:gpio22", "physical_terminal_status": "user_verified", "physical_terminal_authority": True, "source": {"kind": "user_verified"}},
                    {"number": "3", "label": "GND", "physical_terminal_id": "terminal:esp32:gnd", "physical_terminal_status": "user_verified", "physical_terminal_authority": True, "source": {"kind": "user_verified"}},
                ],
            },
        },
    }


def common(op, **kwargs):
    return {
        "operation_id": f"op_{op}",
        "op": op,
        "atomic_group_id": "g",
        "reason": "test bounded operation",
        "expected_schematic_revision": 4,
        "architecture_source_revision": 9,
        "evidence_ids": [],
        "approval_required": True,
        "preconditions": [],
        "expected_result": {},
        **kwargs,
    }


def program(*operations, parts=None, nets=None):
    return {
        "schema_version": "1.0",
        "command_type": "patch",
        "request_id": "extended",
        "base_schematic_revision": 4,
        "base_architecture_revision": 9,
        "intent_summary": "extended test",
        "affected_part_ids": parts or [],
        "affected_net_ids": nets or [],
        "operations": list(operations),
    }


def test_remove_part_does_not_delete_unrelated_manual_routes():
    original = state()
    patch = program(common("remove_part", part_id="sensor", remove_dependent_traces=True), parts=["sensor"], nets=["i2c_sda", "i2c_scl", "gnd"])
    result = preview_patch(original, patch, 4, 9)
    assert result["status"] in {"preview_ready", "unsafe_preview"}
    assert {part["id"] for part in result["preview_state"]["schematicParts"]} == {"mcu"}
    assert original["traces"][0]["manual"] is True
    assert original["schematicParts"][1]["id"] == "sensor"


def test_disconnect_only_protocol_net_preserves_ground():
    patch = program(common("disconnect_net", net_id="i2c_sda"), nets=["i2c_sda"])
    result = preview_patch(state(), patch, 4, 9)
    assert result["ok"]
    net_ids = {trace["netId"] for trace in result["preview_state"]["traces"]}
    assert "i2c_sda" not in net_ids
    assert {"i2c_scl", "gnd"}.issubset(net_ids)


def test_update_net_property_changes_only_declared_net():
    before = state()
    patch = program(common("update_net_property", net_id="i2c_sda", property="label", value="SDA_MAIN"), nets=["i2c_sda"])
    result = preview_patch(before, patch, 4, 9)
    assert result["ok"]
    changed = next(trace for trace in result["preview_state"]["traces"] if trace["netId"] == "i2c_sda")
    untouched = next(trace for trace in result["preview_state"]["traces"] if trace["netId"] == "i2c_scl")
    assert changed["label"] == "SDA_MAIN"
    assert untouched == before["traces"][1]


def test_evidence_dependent_support_network_requires_evidence():
    patch = program(common("add_support_network", support_type="manufacturer_recommended", for_part_id="sensor", parts=[], connections=[]), parts=["sensor"])
    errors = validate_patch_program(patch, state(), 4, 9)
    assert any("requires evidence_ids" in error for error in errors)


def test_attach_evidence_and_build_test_are_transactional():
    attach = common("attach_evidence", evidence_ids=["sensor_page_7"], evidence={"id": "sensor_page_7", "part_id": "sensor", "page": 7})
    build_test = {**common("mark_requires_build_test", test={"id": "measure_current", "title": "Measure current", "status": "pending"}), "operation_id": "op_test"}
    patch = program(attach, build_test, parts=["sensor"])
    result = preview_patch(state(), patch, 4, 9)
    assert result["ok"]
    assert any(item["id"] == "sensor_page_7" for item in result["preview_state"]["schematicEvidenceRecords"])
    assert result["preview_state"]["schematicBuildTests"][0]["id"] == "measure_current"


def test_replace_marks_target_evidence_historical_and_preserves_position():
    patch = program(common(
        "replace_part",
        part_id="mcu",
        replacement={"library_key": "esp32_devkit_v1"},
        preserve={"instance_id": True, "position": True, "rotation": True, "reference": True, "user_label": True, "unrelated_metadata": True},
        pin_map=[
            {"old_pin_id": "mcu-pin-1", "new_pin_name": "GPIO21", "net_id": "i2c_sda"},
            {"old_pin_id": "mcu-pin-2", "new_pin_name": "GPIO22", "net_id": "i2c_scl"},
            {"old_pin_id": "mcu-pin-3", "new_pin_name": "GND", "net_id": "gnd"},
        ],
    ), parts=["mcu"], nets=["i2c_sda", "i2c_scl", "gnd"])
    result = preview_patch(state(), patch, 4, 9)
    assert result["status"] in {"preview_ready", "unsafe_preview"}
    replacement = next(part for part in result["preview_state"]["schematicParts"] if part["id"] == "mcu")
    assert (replacement["id"], replacement["x"], replacement["y"], replacement["reference"]) == ("mcu", 100, 80, "U1")
    evidence = result["preview_state"]["schematicEvidenceRecords"][0]
    assert evidence["historical"] and evidence["superseded_by_replacement"]


def test_affected_trace_integrity_rejects_nonexistent_endpoint():
    broken = state()
    broken["traces"][0]["points"][-1] = {"pinId": "missing-pin-1"}
    patch = program(common("update_net_property", net_id="i2c_sda", property="label", value="SDA"), nets=["i2c_sda"])
    result = preview_patch(broken, patch, 4, 9)
    assert not result["ok"]
    assert "nonexistent endpoint" in result["errors"][0]


def test_stale_preview_fingerprint_is_rejected_without_mutation():
    current = state()
    patch = program(common("update_part_property", part_id="sensor", property="userLabel", value="IMU"), parts=["sensor"])
    preview = preview_patch(current, patch, 4, 9)
    result = apply_patch(current, patch, 4, 9, preview_fingerprint="wrong", user_approved=True)
    assert not result["ok"]
    assert result["status"] == "stale_preview"
    assert "userLabel" not in next(part for part in current["schematicParts"] if part["id"] == "sensor")


def test_topology_patch_marks_schematic_ahead_of_architecture():
    patch = program(common("disconnect_net", net_id="i2c_sda"), nets=["i2c_sda"])
    result = preview_patch(state(), patch, 4, 9)
    assert result["preview_state"]["schematicSyncStatus"] == "schematic_ahead_of_architecture"
    assert result["preview_state"]["pendingArchitectureEffects"]


def test_auditor_connect_operation_translates_to_shared_patch_contract():
    operation = {
        "operation_id": "audit_connect",
        "operation": "connect_schematic_pins",
        "reason": "Connect UART",
        "from_pin_id": "mcu-pin-1",
        "to_pin_id": "sensor-pin-1",
        "net_id": "shared_sda",
        "net_class": "I2C",
        "label": "SDA",
        "expected_schematic_revision": 4,
        "architecture_source_revision": 9,
        "evidence_ids": [],
        "approval_required": False,
        "preconditions": [],
        "expected_result": {},
    }
    translated = patch_program_from_auditor_operation(state(), operation, 4, 9)
    assert translated["operations"][0]["op"] == "connect_net"
    assert translated["operations"][0]["endpoints"][0]["pin_id"] == "mcu-pin-1"


def test_move_part_and_explicit_render_policy_are_bounded_editor_operations():
    current = state()
    current["schematicParts"].append({
        "id": "bulk_cap",
        "label": "Bulk capacitor",
        "x": -500,
        "y": 600,
        "pins": [{"number": "1", "label": "+"}, {"number": "2", "label": "-"}],
    })
    current["traces"].append({
        "id": "cap_gnd",
        "points": [{"pinId": "bulk_cap-pin-2"}, {"pinId": "mcu-pin-3"}],
        "netId": "gnd",
        "netClass": "GND",
        "renderAsNetLabel": True,
    })
    patch = {
        "schema_version": "1.0",
        "command_type": "patch",
        "base_schematic_revision": 4,
        "base_architecture_revision": 9,
        "operations": [
            common("move_part", part_id="bulk_cap", placement_hint={"near_part_id": "mcu", "relationship": "adjacent"}),
            common("set_render_policy", part_id="bulk_cap", render_policy="explicit_wire", topology_role="local_parallel_support"),
        ],
    }
    result = apply_patch(current, patch, 4, 9, user_approved=True)
    assert result["ok"], result
    updated = result["schematic_state"]
    capacitor = next(part for part in updated["schematicParts"] if part["id"] == "bulk_cap")
    assert abs(capacitor["x"] - 100) < 250
    assert abs(capacitor["y"] - 80) < 250
    cap_trace = next(trace for trace in updated["traces"] if trace["id"] == "cap_gnd")
    assert cap_trace["renderPolicy"] == "explicit_wire"
    assert cap_trace["requiredRenderedRoute"] is True
    assert cap_trace["renderAsNetLabel"] is False
