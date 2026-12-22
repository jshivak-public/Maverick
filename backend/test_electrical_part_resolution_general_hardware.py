from __future__ import annotations

from copy import deepcopy

import pytest

import electrical_design.manufacturer_registry as registry_module
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService


class FakeResolutionProvider:
    """Deterministic offline provider spanning every resolver stage."""

    def __init__(self, *, normalized=None, manufacturer=None, distributor=None, evidence=None):
        self.normalized = deepcopy(normalized or {})
        self.manufacturer = deepcopy(manufacturer or {})
        self.distributor = deepcopy(distributor or {})
        self.evidence = deepcopy(evidence or {})
        self.calls: list[tuple[str, str]] = []
        self.resolve_calls: list[str] = []

    @staticmethod
    def _values(mapping, query):
        value = mapping.get(query, [])
        return deepcopy(value if isinstance(value, list) else [value])

    def normalize_identity(self, query, **_kwargs):
        self.calls.append(("normalize_identity", query))
        return self._values(self.normalized, query)

    def search_manufacturer_candidates(self, query, **_kwargs):
        self.calls.append(("search_manufacturer_candidates", query))
        return self._values(self.manufacturer, query)

    def search_candidates(self, query, **_kwargs):
        self.calls.append(("search_candidates", query))
        values = self._values(self.distributor, query)
        for value in values:
            value.setdefault("source_kind", "distributor")
            value.setdefault("source_provider", "DigiKey")
            value.setdefault("source_authority_verified", True)
        return values

    def resolve_evidence(self, candidate, *, force=False):
        result = deepcopy(dict(candidate))
        identity = result.get("mpn") or result.get("product_code") or result.get("exact_part") or ""
        self.resolve_calls.append(str(identity))
        override = self.evidence.get(identity)
        if isinstance(override, dict):
            result.update(deepcopy(override))
        return result


@pytest.fixture(autouse=True)
def isolated_manufacturer_registry(tmp_path, monkeypatch):
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", registry)
    yield registry
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", None)


def _resolve(tmp_path, source, provider=None, *, allow_provider_search=True):
    service = PartResolutionService(
        provider=provider or FakeResolutionProvider(),
        cache=NormalizedPartEvidenceCache(tmp_path / "part_cache"),
    )
    return service.resolve(source, allow_provider_search=allow_provider_search), service


def _part(result, component_id):
    return next(item for item in result["selected_parts"] if item["component_id"] == component_id)


def _official_board_evidence(*terminal_names):
    return {
        "evidence_ids": ["official:product-page"],
        "external_pads": [
            {"name": name, "pin_number": str(index + 1), "evidence_id": "official:product-page"}
            for index, name in enumerate(terminal_names)
        ],
    }


def test_bare_mcu_ic_requires_and_accepts_physical_ic_identity(tmp_path):
    source = {
        "project_id": "bare-mcu",
        "components": [{
            "id": "mcu",
            "type": "Microcontroller",
            "component_form": "bare_ic",
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32F405RGT6",
            "package": "LQFP64",
            "datasheet_url": "https://www.st.com/resource/en/datasheet/stm32f405rg.pdf",
            "evidence_ids": ["datasheet:stm32f405rg"],
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "mcu")

    assert part["implementation_level"] == "bare_ic"
    assert part["manufacturer"] == "STMicroelectronics"
    assert part["mpn"] == "STM32F405RGT6"
    assert part["package"] == "LQFP64"
    assert part["implementation_proof"]["complete"] is True
    assert result["part_resolution_status"] == "parts_resolved"


def test_commercial_mcu_dev_board_resolves_from_exact_manufacturer_qualified_name_without_mpn(tmp_path):
    source = {
        "project_id": "dev-board",
        "components": [{
            "id": "devkit",
            "type": "Microcontroller Board",
            "component_form": "board_module",
            "manufacturer": "Arduino",
            # Intentionally only a manufacturer-qualified name: this is a common
            # architecture/BOM shape and must not collapse to the generic role.
            "name": "Arduino Nano ESP32",
            "manufacturer_product_url": "https://www.arduino.cc/en/hardware-nano-esp32",
            "evidence": _official_board_evidence("VIN", "GND", "SDA", "SCL", "TX", "RX"),
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "devkit")

    assert part["mpn"] == ""
    assert part["exact_part"] == "Arduino Nano ESP32"
    assert part["manufacturer_domain_trusted"] is True
    assert part["implementation_proof"]["complete"] is True
    assert result["part_resolution_status"] == "parts_resolved"


def test_sensor_breakout_module_resolves_from_official_product_identity_and_pad_contract(tmp_path):
    source = {
        "project_id": "sensor-breakout",
        "components": [{
            "id": "imu",
            "type": "Sensor Breakout",
            "component_form": "board_module",
            "manufacturer": "Adafruit",
            "product_name": "Adafruit 9-DOF Orientation IMU Fusion Breakout",
            "product_code": "4754",
            "manufacturer_product_url": "https://www.adafruit.com/product/4754",
            "evidence": _official_board_evidence("VIN", "3VO", "GND", "SCL", "SDA"),
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "imu")

    assert part["product_code"] == "4754"
    assert part["implementation_level"] == "board_module"
    assert part["implementation_proof"]["complete"] is True
    assert result["parts_ready"] is True


def test_industrial_communication_module_can_establish_trust_from_approved_reference_metadata(tmp_path, isolated_manufacturer_registry):
    identity = "FieldLink EtherCAT Bridge X2"
    source = {
        "project_id": "industrial-module",
        "components": [{
            "id": "fieldbus",
            "type": "Industrial Communication Module",
            "component_form": "prebuilt_module",
            "manufacturer": "FieldLink Systems",
            "product_name": identity,
            "approved_reference_evidence": [{
                "approved": True,
                "component_id": "fieldbus",
                "manufacturer": "FieldLink Systems",
                "exact_part": identity,
                "product_code": "FL-ECAT-X2",
                "manufacturer_domain": "fieldlink.example",
                "manufacturer_product_url": "https://fieldlink.example/products/fl-ecat-x2",
                "evidence_ids": ["reference:fieldlink-x2"],
                "evidence": {
                    "evidence_ids": ["reference:fieldlink-x2"],
                    "external_connectors": [
                        {"name": "POWER", "terminals": [{"name": "24V"}, {"name": "0V"}]},
                        {"name": "ECAT_IN", "terminals": [{"name": "TX+"}, {"name": "TX-"}]},
                    ],
                },
            }],
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "fieldbus")

    assert part["product_code"] == "FL-ECAT-X2"
    assert part["manufacturer_domain_trusted"] is True
    assert part["manufacturer_trust_basis"] == "approved_reference"
    assert isolated_manufacturer_registry.lookup("FieldLink Systems")["domains"] == ["fieldlink.example"]
    assert result["part_resolution_status"] == "parts_resolved"


def test_motor_controller_board_resolves_without_forcing_distributor_mpn(tmp_path):
    identity = "MotionWorks Dual 40A Controller"
    source = {
        "project_id": "motor-controller",
        "components": [{
            "id": "motor_ctl",
            "type": "Motor Controller Board",
            "component_form": "board_module",
            "manufacturer": "MotionWorks",
            "product_name": identity,
            "reference_evidence": [{
                "approved": True,
                "component_id": "motor_ctl",
                "manufacturer": "MotionWorks",
                "exact_part": identity,
                "product_code": "MW-D40",
                "manufacturer_domain": "motionworks.example",
                "manufacturer_product_url": "https://motionworks.example/mw-d40",
                "evidence_ids": ["reference:mw-d40"],
                "evidence": {
                    "evidence_ids": ["reference:mw-d40"],
                    "external_pads": [
                        {"name": "VIN+"}, {"name": "GND"}, {"name": "M1+"}, {"name": "M1-"},
                        {"name": "M2+"}, {"name": "M2-"}, {"name": "PWM1"}, {"name": "PWM2"},
                    ],
                },
            }],
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "motor_ctl")

    assert part["mpn"] == ""
    assert part["product_code"] == "MW-D40"
    assert part["implementation_proof"]["complete"] is True
    assert result["parts_ready"] is True


def test_external_actuator_resolves_from_verified_interface_ratings_and_connector_contract(tmp_path):
    source = {
        "project_id": "external-actuator",
        "components": [{
            "id": "linear_actuator",
            "type": "Actuator",
            "component_form": "external_device",
            "manufacturer": "Actuatek",
            "product_name": "Actuatek LA-12-100",
            "interfaces": ["power", "direction_control"],
            "ratings": {"supply_voltage_min_v": 10.0, "supply_voltage_max_v": 14.0, "max_current_a": 4.0},
            "connector_contract": {
                "terminals": [
                    {"name": "PWR+", "pin_number": "1"},
                    {"name": "PWR-", "pin_number": "2"},
                    {"name": "DIR", "pin_number": "3"},
                ]
            },
            "evidence": {
                "evidence_ids": ["verified-interface:la12"],
                "interfaces": ["power", "direction_control"],
                "ratings": {"nominal_voltage_v": 12.0, "max_current_a": 4.0},
                "pinout": [
                    {"name": "PWR+", "pin_number": "1"},
                    {"name": "PWR-", "pin_number": "2"},
                    {"name": "DIR", "pin_number": "3"},
                ],
            },
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "linear_actuator")

    assert part["implementation_level"] == "external_device"
    assert part["implementation_proof"]["complete"] is True
    assert result["part_resolution_status"] == "parts_resolved"


def test_generic_unresolved_regulator_remains_unresolved_when_no_provider_candidate_exists(tmp_path):
    provider = FakeResolutionProvider()
    source = {
        "project_id": "generic-regulator",
        "components": [{
            "id": "regulator",
            "type": "Regulator",
            "component_form": "bare_ic",
            "electrical_constraints": {"supply_voltage_v": 12.0},
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, provider)
    part = _part(result, "regulator")

    assert part["mpn"] == ""
    assert part["exact_part"] == ""
    assert part["selection_status"] == "unresolved"
    assert result["part_resolution_status"] == "parts_unresolved"


def test_exact_named_product_absent_from_distributor_resolves_from_official_manufacturer_evidence(tmp_path):
    identity = "ESP32-S3-DevKitC-1"
    official = {
        "manufacturer": "Espressif",
        "exact_part": identity,
        "product_code": identity,
        "implementation_level": "board_module",
        "source_kind": "manufacturer",
        "source_provider": "official_manufacturer",
        "manufacturer_product_url": "https://www.espressif.com/en/dev-board/esp32-s3-devkitc-1",
        "evidence_ids": ["official:esp32-s3-devkitc-1"],
        "evidence": _official_board_evidence("5V", "3V3", "GND", "TX", "RX", "SDA", "SCL"),
    }
    provider = FakeResolutionProvider(manufacturer={identity: [official]}, distributor={identity: []})
    source = {
        "project_id": "official-not-distributor",
        "components": [{
            "id": "devkit",
            "type": "MCU Development Board",
            "component_form": "board_module",
            "manufacturer": "Espressif",
            "model": identity,
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, provider)
    part = _part(result, "devkit")

    assert ("search_manufacturer_candidates", identity) in provider.calls
    assert ("search_candidates", identity) not in provider.calls
    assert part["exact_part"] == identity
    assert part["manufacturer_domain_trusted"] is True
    assert result["part_resolution_status"] == "parts_resolved"


def test_distributor_candidate_violating_required_voltage_is_rejected_before_evidence_ranking(tmp_path):
    query = "12V regulator"
    provider = FakeResolutionProvider(distributor={query: [{
        "manufacturer": "Texas Instruments",
        "mpn": "LOWVIN-REG",
        "exact_part": "LOWVIN-REG",
        "implementation_level": "bare_ic",
        "package": "SOIC-8",
        "specifications": {"supply_voltage_min_v": 2.0, "supply_voltage_max_v": 6.0},
        "datasheet_url": "https://www.ti.com/lit/ds/lowvin-reg.pdf",
        "evidence_ids": ["distributor:lowvin-reg"],
    }]})
    source = {
        "project_id": "reject-voltage",
        "components": [{
            "id": "reg",
            "type": "Regulator",
            "component_form": "bare_ic",
            "part_search_query": query,
            "electrical_constraints": {"supply_voltage_v": 12.0},
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, provider)
    part = _part(result, "reg")

    assert part["mpn"] == ""
    assert part["hard_constraint_pass"] is False
    assert any("outside candidate range" in reason for reason in part["rejection_reasons"])
    assert provider.resolve_calls == []


def test_unknown_manufacturer_does_not_become_trusted_from_model_authored_url(tmp_path, isolated_manufacturer_registry):
    source = {
        "project_id": "untrusted-model-url",
        "components": [{
            "id": "mystery_board",
            "type": "Control Board",
            "component_form": "board_module",
            "manufacturer": "Mystery Robotics",
            "product_name": "Mystery Robotics Control X1",
            "manufacturer_domain": "mystery-robotics.example",
            "manufacturer_product_url": "https://mystery-robotics.example/control-x1",
            "evidence": _official_board_evidence("VIN", "GND", "CANH", "CANL"),
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "mystery_board")

    assert isolated_manufacturer_registry.lookup("Mystery Robotics") is None
    assert part["manufacturer_domain_trusted"] is False
    assert "official_manufacturer_documentation" in part["implementation_proof"]["missing"]
    assert result["part_resolution_status"] == "evidence_incomplete"


def test_approved_open_hardware_board_can_supply_authoritative_product_and_pad_evidence(tmp_path):
    identity = "OpenControl Board Rev C"
    source = {
        "project_id": "open-hardware",
        "components": [{
            "id": "open_control",
            "type": "Control Board",
            "component_form": "board_module",
            "product_name": identity,
            "open_hardware_evidence": [{
                "approved": True,
                "component_id": "open_control",
                "exact_part": identity,
                "product_code": "OC-REV-C",
                "repository_url": "https://github.com/example/opencontrol-hardware",
                "evidence_ids": ["open-hardware:rev-c"],
                "evidence": {
                    "evidence_ids": ["open-hardware:rev-c"],
                    "external_pads": [{"name": "VIN"}, {"name": "GND"}, {"name": "CANH"}, {"name": "CANL"}],
                },
            }],
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "open_control")

    assert part["product_code"] == "OC-REV-C"
    assert part["implementation_proof"]["complete"] is True
    assert "approved_open_hardware_documentation" in part["implementation_proof"]["required"]
    assert result["part_resolution_status"] == "parts_resolved"


def test_user_supplied_device_uses_verified_user_documentation_and_interface_contract(tmp_path):
    source = {
        "project_id": "user-device",
        "components": [{
            "id": "custom_io",
            "type": "User Supplied Device",
            "component_form": "user_supplied_device",
            "exact_part": "Custom IO Assembly Rev 4",
            "selection_status": "user_verified",
            "user_documentation_verified": True,
            "connector_contract": {"terminals": [{"name": "24V"}, {"name": "0V"}, {"name": "IN1"}]},
            "evidence": {
                "evidence_ids": ["user-doc:custom-io-r4"],
                "pinout": [{"name": "24V"}, {"name": "0V"}, {"name": "IN1"}],
            },
        }],
        "connections": [],
    }
    result, _ = _resolve(tmp_path, source, allow_provider_search=False)
    part = _part(result, "custom_io")

    assert part["implementation_level"] == "user_supplied_device"
    assert part["implementation_proof"]["complete"] is True
    assert result["part_resolution_status"] == "parts_resolved"


def test_part_cache_latest_index_does_not_regress_from_complete_to_incomplete(tmp_path):
    cache = NormalizedPartEvidenceCache(tmp_path / "monotonic-cache")
    complete = {
        "manufacturer": "Arduino",
        "exact_part": "Arduino Nano ESP32",
        "implementation_level": "board_module",
        "manufacturer_product_url": "https://www.arduino.cc/en/hardware-nano-esp32",
        "manufacturer_domain_trusted": True,
        "evidence_revision": "rev-complete",
        "evidence_ids": ["official:nano"],
        "evidence": {"external_pads": [{"name": "VIN"}, {"name": "GND"}]},
    }
    incomplete = {
        "manufacturer": "Arduino",
        "exact_part": "Arduino Nano ESP32",
        "implementation_level": "board_module",
        "evidence_revision": "rev-incomplete",
    }
    cache.put(complete)
    cache.put(incomplete)

    latest = cache.get_latest_for_candidate(incomplete)
    assert latest["evidence_revision"] == "rev-complete"
    assert latest["manufacturer_product_url"].startswith("https://www.arduino.cc/")
