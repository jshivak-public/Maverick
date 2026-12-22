from __future__ import annotations

from copy import deepcopy

from architecture.electronic_rules import validate_multidomain_connectivity


def _component(identifier: str, role: str, *, capabilities=None, interfaces=None):
    return {
        "id": identifier,
        "label": identifier.replace("_", " "),
        "canonical_role": role,
        "capabilities": list(capabilities or []),
        "typed_interfaces": list(interfaces or []),
    }


def _connection(identifier: str, source: str, target: str, relationship_type: str, **extra):
    return {
        "id": identifier,
        "source_component_id": source,
        "target_component_id": target,
        "relationship_type": relationship_type,
        **extra,
    }


def _codes(architecture):
    return {item["code"] for item in validate_multidomain_connectivity(architecture)}


def test_passive_heatsink_requires_thermal_and_mechanical_attachment():
    architecture = {
        "components": [
            _component("compute", "compute"),
            _component("heatsink", "thermal_support", capabilities=["heatsink", "passive"]),
        ],
        "connections": [
            _connection("heat", "compute", "heatsink", "thermal_interface"),
            _connection("mount", "heatsink", "compute", "mechanical_mount"),
        ],
    }
    assert _codes(architecture) == set()

    without_thermal = deepcopy(architecture)
    without_thermal["connections"] = [without_thermal["connections"][1]]
    assert "THERMAL.INTERFACE_MISSING" in _codes(without_thermal)

    unattached = deepcopy(architecture)
    unattached["connections"] = []
    assert _codes(unattached) >= {
        "THERMAL.INTERFACE_MISSING", "MECHANICAL.MOUNT_MISSING",
    }


def test_active_fan_requires_power_return_and_declared_pwm_tach_service_paths():
    fan_interfaces = [
        {"id": "fan_pwm", "role": "fan_pwm"},
        {"id": "fan_tach", "role": "fan_tach"},
    ]
    architecture = {
        "components": [
            _component("compute", "compute"),
            _component("rail", "power_converter"),
            _component(
                "active_fan", "thermal_support",
                capabilities=["cooling_fan", "thermal_management", "consumes_power"],
                interfaces=fan_interfaces,
            ),
        ],
        "connections": [
            _connection("heat", "compute", "active_fan", "thermal_interface"),
            _connection("mount", "active_fan", "compute", "mechanical_mount"),
            _connection("power", "rail", "active_fan", "power", classification="positive_power"),
            _connection("return", "active_fan", "rail", "return_path", classification="ground"),
            _connection(
                "pwm", "compute", "active_fan", "electrical_signal",
                classification="control", target_interface_id="fan_pwm",
            ),
            _connection(
                "tach", "active_fan", "compute", "electrical_signal",
                classification="data", source_interface_id="fan_tach",
            ),
        ],
    }
    assert _codes(architecture) == set()

    without_power = deepcopy(architecture)
    without_power["connections"] = [
        item for item in without_power["connections"] if item["id"] not in {"power", "return"}
    ]
    assert "THERMAL.FAN_POWER_PATH_MISSING" in _codes(without_power)

    without_services = deepcopy(architecture)
    without_services["connections"] = [
        item for item in without_services["connections"] if item["id"] not in {"pwm", "tach"}
    ]
    assert "THERMAL.FAN_SERVICE_MISSING" in _codes(without_services)


def test_mechanical_support_needs_a_physical_placement_relationship():
    architecture = {
        "components": [
            _component("compute", "compute"),
            _component("bracket", "mechanical_support"),
        ],
        "connections": [],
    }
    assert "MECHANICAL.SUPPORT_ISOLATED" in _codes(architecture)
    architecture["connections"] = [
        _connection("bracket_mount", "bracket", "compute", "mechanical_mount")
    ]
    assert _codes(architecture) == set()
