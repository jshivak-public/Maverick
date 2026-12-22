from __future__ import annotations

from architecture.electronic_engine import run_electronic_engine
from architecture.electronic_model import infer_protocol
from architecture.quality_gate import evaluate_candidate_quality


def _iface(interface_id, name, kind, *, protocol="", direction="bidirectional", roles=None, voltage=None):
    item = {
        "id": interface_id,
        "name": name,
        "interface_kind": kind,
        "protocol": protocol,
        "direction": direction,
        "required": True,
        "required_for_operation": True,
    }
    if roles:
        item["signal_roles"] = list(roles)
    if voltage is not None:
        item["voltage_domain"] = voltage
    return item


def _converter(component_id: str, output_v: float) -> dict:
    return {
        "id": component_id,
        "label": f"{output_v:g} V converter",
        "type": "DC-DC Converter",
        "capabilities": [
            "power_conversion", "consumes_power", "provides_power",
            "requires_positive_supply", "requires_return",
        ],
        "power_requirements": {"requires_positive_supply": True, "requires_return": True},
        "typed_interfaces": [
            _iface(f"{component_id}_in", "24 V input", "power_input", direction="input", roles=["POSITIVE"], voltage={"nominal_v": 25.6, "min_v": 20.0, "max_v": 30.0}),
            _iface(f"{component_id}_gnd", "GND", "ground", roles=["GROUND"], voltage=0.0),
            _iface(f"{component_id}_out", f"{output_v:g} V output", "power_source", direction="output", roles=["POSITIVE"], voltage={"nominal_v": output_v, "min_v": output_v * 0.97, "max_v": output_v * 1.03}),
        ],
    }


def _reported_rover_fragment() -> dict:
    return {
        "title": "Autonomous indoor delivery robot",
        "summary": "Battery-powered differential-drive robot with Jetson, STM32, USB hub, and IMU.",
        "requirements": [{"id": "energy", "description": "Six-hour battery-powered mission."}],
        "components": [
            {
                "id": "battery",
                "label": "25.6 V LiFePO4 battery pack",
                "type": "Battery Pack",
                "required": True,
                "live": False,
                "optional": True,
                "capabilities": ["provides_power", "energy_storage"],
                "typed_interfaces": [
                    _iface("battery_positive", "BAT+", "power_source", direction="output", roles=["POSITIVE"], voltage={"nominal_v": 25.6, "min_v": 22.0, "max_v": 29.2}),
                    _iface("battery_return", "BAT-", "ground", roles=["GROUND"], voltage=0.0),
                ],
            },
            {
                "id": "main_fuse",
                "label": "60 A main fuse",
                "type": "Protection",
                "capabilities": ["overcurrent_protection", "passive"],
                "typed_interfaces": [
                    _iface("fuse_input", "Fuse input", "power_input", direction="input", roles=["POSITIVE"], voltage={"nominal_v": 25.6}),
                    _iface("fuse_output", "Fuse output", "power_source", direction="output", roles=["POSITIVE"], voltage={"nominal_v": 25.6}),
                ],
            },
            _converter("converter_19v", 19.0),
            _converter("converter_5v", 5.0),
            _converter("converter_3v3", 3.3),
            {
                "id": "jetson",
                "label": "Jetson Orin Nano USB 3 host",
                "type": "Computer",
                "capabilities": ["controller", "protocol_host", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "typed_interfaces": [
                    _iface("jetson_power", "19 V input", "power_input", direction="input", roles=["POSITIVE"], voltage={"nominal_v": 19.0}),
                    _iface("jetson_ground", "GND", "ground", roles=["GROUND"], voltage=0.0),
                    _iface("jetson_usb", "USB 3 host", "data", protocol="USB3", roles=["DATA"]),
                ],
            },
            {
                "id": "usb_hub",
                "label": "Powered USB 3 hub peripheral",
                "type": "Peripheral",
                "capabilities": ["protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "typed_interfaces": [
                    _iface("hub_power", "5 V input", "power_input", direction="input", roles=["POSITIVE"], voltage={"nominal_v": 5.0}),
                    _iface("hub_ground", "GND", "ground", roles=["GROUND"], voltage=0.0),
                    _iface("hub_uplink", "USB3 uplink device", "data", protocol="USB3", roles=["DATA"]),
                ],
            },
            {
                "id": "stm32",
                "label": "STM32 safety controller",
                "type": "Controller",
                "capabilities": ["controller", "protocol_host", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "typed_interfaces": [
                    _iface("stm32_power", "3V3 input", "power_input", direction="input", roles=["POSITIVE"], voltage={"nominal_v": 3.3}),
                    _iface("stm32_ground", "GND", "ground", roles=["GROUND"], voltage=0.0),
                    _iface("stm32_sda", "I2C SDA", "data", protocol="i2c", roles=["SDA"]),
                    _iface("stm32_scl", "I2C SCL", "data", protocol="i2c", roles=["SCL"]),
                ],
            },
            {
                "id": "imu",
                "label": "3.3 V IMU sensor",
                "type": "Sensor",
                "capabilities": ["sensor", "protocol_device", "consumes_power", "requires_positive_supply", "requires_return"],
                "power_requirements": {"requires_positive_supply": True, "requires_return": True},
                "typed_interfaces": [
                    _iface("imu_power", "3V3 input", "power_input", direction="input", roles=["POSITIVE"], voltage={"nominal_v": 3.3}),
                    _iface("imu_ground", "GND", "ground", roles=["GROUND"], voltage=0.0),
                    _iface("imu_sda", "I2C SDA", "data", protocol="i2c", roles=["SDA"]),
                    _iface("imu_scl", "I2C SCL", "data", protocol="i2c", roles=["SCL"]),
                ],
            },
        ],
        "connections": [
            {"id": "fuse_to_19v", "from": "main_fuse", "to": "converter_19v", "from_interface_id": "fuse_output", "to_interface_id": "converter_19v_in", "label": "24 V supply", "classification": "positive_power"},
            {"id": "fuse_to_5v", "from": "main_fuse", "to": "converter_5v", "from_interface_id": "fuse_output", "to_interface_id": "converter_5v_in", "label": "24 V supply", "classification": "positive_power"},
            {"id": "fuse_to_3v3", "from": "main_fuse", "to": "converter_3v3", "from_interface_id": "fuse_output", "to_interface_id": "converter_3v3_in", "label": "24 V supply", "classification": "positive_power"},
            # Exact malformed contracts observed in the reported generation.
            {"id": "C15", "from": "usb_hub", "to": "jetson", "source_interface_id": "hub_power", "target_interface_id": "jetson_usb", "protocol": "USB3", "label": "USB3_UPLINK", "classification": "data", "wire_kind": "data", "compatibility_status": "incompatible"},
            {"id": "C31", "from": "converter_3v3", "to": "imu", "source_interface_id": "converter_3v3_gnd", "target_interface_id": "imu_sda", "label": "3V3_IMU_REQUIRED", "classification": "positive_power", "compatibility_status": "incompatible"},
            {"id": "imu_sda_link", "from": "stm32", "to": "imu", "from_interface_id": "stm32_sda", "to_interface_id": "imu_sda", "protocol": "i2c", "label": "I2C SDA"},
            {"id": "imu_scl_link", "from": "stm32", "to": "imu", "from_interface_id": "stm32_scl", "to_interface_id": "imu_scl", "protocol": "i2c", "label": "I2C SCL"},
        ],
        "materials": [],
    }


def _blocker_codes(result: dict) -> set[str]:
    return {str(item.get("rule_id") or item.get("id") or "") for item in result["structural_blockers"]}


def test_reported_rover_source_usb_and_imu_contracts_close_canonically():
    result = run_electronic_engine(_reported_rover_fragment())
    codes = _blocker_codes(result)
    assert not codes & {
        "POWER.NO_SOURCE",
        "POWER.DOMAIN_RETURN_MISSING",
        "GRAPH.INVALID_INTERFACE_ENDPOINT",
        "INTERFACE.INCOMPATIBLE_ENDPOINTS",
        "USB.MISSING_DPLUS",
        "USB.MISSING_DMINUS",
        "USB.MISSING_GND",
        "USB.MISSING_VBUS",
        "POWER.VOLTAGE_INCOMPATIBLE",
    }
    assert result["structural_blockers"] == []

    architecture = result["architecture"]
    battery = next(item for item in architecture["components"] if item["id"] == "battery")
    assert battery["live"] is True and battery["optional"] is False

    c15 = next(item for item in architecture["connections"] if item["id"] == "c15")
    assert c15["protocol"] == "usb"
    assert {"D+", "D-", "GROUND", "VBUS"} <= set(c15["signal_roles"])
    assert c15["from"] == "jetson" and c15["to"] == "usb_hub"

    c31_positive = next(item for item in architecture["connections"] if item["id"] == "c31_positive")
    c31_return = next(item for item in architecture["connections"] if item["id"] == "c31_return")
    assert c31_positive["source_interface_id"] != "converter_3v3_gnd"
    assert c31_return["classification"] == "ground"


def test_source_enters_series_protection_before_logic_loads():
    result = run_electronic_engine(_reported_rover_fragment())
    architecture = result["architecture"]
    source_edges = [
        item for item in architecture["connections"]
        if item.get("from") == "battery" and "positive" in set(item.get("power_conductors") or [])
    ]
    assert {item.get("to") for item in source_edges} == {"main_fuse"}
    assert not any(item.get("to") in {"stm32", "imu", "jetson", "usb_hub"} for item in source_edges)
    assert not any(
        item.get("from") == "battery" and item.get("to") == "main_fuse"
        and "return" in set(item.get("power_conductors") or [])
        for item in architecture["connections"]
    )


def test_usb_version_names_normalize_to_one_protocol_family():
    for value in ("USB2", "USB 2.0", "USB3", "USB 3.0", "Superspeed USB", "USB3_UPLINK"):
        assert infer_protocol(value) == "usb"


def test_multidisciplinary_power_domain_has_return_after_closure():
    result = run_electronic_engine(_reported_rover_fragment())
    quality = evaluate_candidate_quality(
        result,
        user_prompt="Design an autonomous battery-powered indoor delivery robot with a 25.6 V battery, Jetson, STM32, USB hub, and IMU.",
    )
    severe = {
        str(item.get("failure_type") or item.get("rule_id") or item.get("id") or "")
        for item in quality.get("multidisciplinary_issues") or []
        if str(item.get("severity") or "").lower() in {"blocker", "critical"}
    }
    assert "POWER.DOMAIN_RETURN_MISSING" not in severe
