from __future__ import annotations

from copy import deepcopy

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.terminal_cache import NormalizedPhysicalTerminalCache, stable_terminal_cache_key
from electrical_design.terminal_resolution import PhysicalTerminalCatalogService, normalize_terminal_catalog, resolve_revision_terminals
from evidence_contract import normalize_implementation_evidence


def _trace(component_id: str) -> dict:
    return {
        "architecture_revision_id": "arch:impl-aware",
        "architecture_component_ids": [component_id],
        "architecture_interface_ids": [],
        "requirement_ids": [],
        "evidence_ids": ["evidence:official"],
    }


def _selected(component_id: str, implementation_level: str, *, mpn: str = "STM32F405RGT6") -> dict:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "STMicroelectronics" if implementation_level == "bare_ic" else "Example Hardware",
        "mpn": mpn,
        "exact_part": mpn,
        "implementation_level": implementation_level,
        "module_classification": implementation_level,
        "selection_status": "document_supported",
        "evidence_ids": ["evidence:official"],
        "evidence_revision": "rev:2026-08",
        "hard_constraint_pass": True,
        "traceability": _trace(component_id),
    }


def _evidence(selected: dict, evidence: dict) -> dict:
    return {
        **deepcopy(selected),
        "evidence_ids": ["evidence:official"],
        "evidence_revision": selected["evidence_revision"],
        "evidence": {
            "document_hash": selected["evidence_revision"],
            "source_references": [
                {
                    "document": "Official hardware manual",
                    "url": "https://manufacturer.example/manual.pdf",
                    "page": 12,
                    "section": "Connector and pin assignment",
                }
            ],
            **deepcopy(evidence),
        },
    }


def _endpoint(component_id: str, role: str, direction: str, *, protocol: str = "", physical_terminal: str | None = None) -> dict:
    return {
        "component_id": component_id,
        "logical_role": role,
        "protocol": protocol,
        "direction": direction,
        "physical_terminal": physical_terminal,
        "physical_terminal_status": "proposed" if physical_terminal else "unresolved",
    }


def _intent(intent_id: str, source: dict, target: dict, protocol: str = "") -> dict:
    return {
        "id": f"intent:{intent_id}",
        "architecture_interface_id": intent_id,
        "protocol": protocol,
        "source": source,
        "target": target,
        "requirement_ids": [],
        "evidence_ids": [],
        "traceability": {
            "architecture_revision_id": "arch:impl-aware",
            "architecture_component_ids": [source["component_id"], target["component_id"]],
            "architecture_interface_ids": [intent_id],
            "requirement_ids": [],
            "evidence_ids": [],
        },
    }


def _revision(selected_parts: list[dict], intents: list[dict]) -> dict:
    return {
        "architecture_revision_id": "arch:impl-aware",
        "selected_parts": deepcopy(selected_parts),
        "implementation_roles": [
            {
                "component_id": item["component_id"],
                "implementation_class": item["implementation_level"],
                "included_in_electrical_realization": True,
            }
            for item in selected_parts
        ],
        "interface_intents": deepcopy(intents),
        "electrical_requirements": [],
        "findings": [],
        "parts_ready": True,
        "wiring_ready": False,
    }


def _resolve(revision: dict, components: list[dict], tmp_path, evidence_records: list[dict]) -> dict:
    part_cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    for record in evidence_records:
        part_cache.put(record)
    return resolve_revision_terminals(
        revision,
        components=components,
        part_cache=part_cache,
        terminal_cache=NormalizedPhysicalTerminalCache(tmp_path / "terminals"),
    )


def test_stm32_bare_ic_exposes_package_pins_with_source_metadata():
    selected = _selected("mcu", "bare_ic")
    evidence = _evidence(selected, {
        "package_pins": [
            {
                "package_pin_number": "42",
                "pin_name": "PA9",
                "alternate_functions": ["USART1_TX"],
                "electrical_type": "signal",
                "direction": "output",
                "page": 12,
                "source_section": "LQFP64 pin assignment",
            },
            {
                "package_pin_number": "19",
                "pin_name": "VDD",
                "electrical_type": "power_in",
                "recommended_operating_range": {"voltage_min": 1.8, "voltage_max": 3.6, "unit": "V"},
                "page": 12,
            },
        ],
    })
    catalog = normalize_terminal_catalog(selected, evidence_record=evidence, architecture_revision_id="arch:impl-aware")
    assert {item["pin_name"] for item in catalog["terminals"]} == {"PA9", "VDD"}
    pa9 = next(item for item in catalog["terminals"] if item["pin_name"] == "PA9")
    assert pa9["accessibility"] == "package_pin"
    assert pa9["external_internal_classification"] == "external"
    assert pa9["source_document"] == "Official hardware manual"
    assert pa9["source_page"] == 12
    assert pa9["source_section"] == "LQFP64 pin assignment"
    assert pa9["verification_status"] == "document_supported"
    assert pa9["part_revision"] == "rev:2026-08"


def test_stm32_development_board_exposes_headers_not_internal_mcu_pins():
    selected = _selected("dev_board", "board_module", mpn="NUCLEO-F405RG")
    evidence = _evidence(selected, {
        "external_connectors": [
            {
                "connector_id": "CN10",
                "page": 18,
                "pins": [
                    {"pin_number": "21", "pin_name": "D8", "alternate_functions": ["UART_TX"], "direction": "output"},
                    {"pin_number": "33", "pin_name": "GND", "electrical_type": "ground"},
                ],
            }
        ],
        # This is an internal MCU table from the board schematic and must not leak.
        "pinout": [
            {"pin_number": "42", "pin_name": "PA9", "alternate_functions": ["USART1_TX"], "page": 43},
            {"pin_number": "43", "pin_name": "PA10", "alternate_functions": ["USART1_RX"], "page": 43},
        ],
    })
    catalog = normalize_terminal_catalog(selected, evidence_record=evidence, architecture_revision_id="arch:impl-aware")
    assert {item["pin_name"] for item in catalog["terminals"]} == {"D8", "GND"}
    assert all(item["connector_id"] == "CN10" for item in catalog["terminals"])
    assert all(item["accessibility"] == "external" for item in catalog["terminals"])
    assert "PA9" not in {item["pin_name"] for item in catalog["terminals"]}


def test_sensor_breakout_exposes_only_external_module_pads():
    selected = _selected("sensor", "prebuilt_module", mpn="SENSOR-BREAKOUT-1")
    evidence = _evidence(selected, {
        "external_pads": [
            {"pad_number": "1", "pin_name": "VIN", "electrical_type": "power_in", "voltage_domain": "3V3-5V", "page": 3},
            {"pad_number": "2", "pin_name": "SDA", "alternate_functions": ["I2C_SDA"], "direction": "bidirectional", "page": 3},
            {"pad_number": "3", "pin_name": "SCL", "alternate_functions": ["I2C_SCL"], "direction": "bidirectional", "page": 3},
        ],
        "pinout": [{"pin_number": "7", "pin_name": "INT1_INTERNAL", "page": 8}],
    })
    catalog = normalize_terminal_catalog(selected, evidence_record=evidence, architecture_revision_id="arch:impl-aware")
    assert {item["pin_name"] for item in catalog["terminals"]} == {"VIN", "SDA", "SCL"}
    assert all(item["pad_number"] for item in catalog["terminals"])
    assert all(item["accessibility"] == "external" for item in catalog["terminals"])


def test_module_internal_schematic_pinout_does_not_create_terminals():
    selected = _selected("radio", "prebuilt_module", mpn="RADIO-MODULE-X")
    sanitized = normalize_implementation_evidence(selected, {
        "pinout": [
            {"pin_number": "17", "pin_name": "PB6", "alternate_functions": ["USART1_TX"], "page": 22},
            {"pin_number": "18", "pin_name": "PB7", "alternate_functions": ["USART1_RX"], "page": 22},
        ],
        "external_pads": [{"pad_number": "4", "pin_name": "TX", "alternate_functions": ["UART_TX"], "page": 4}],
    })
    assert sanitized["pinout"] == []
    evidence = _evidence(selected, sanitized)
    catalog = normalize_terminal_catalog(selected, evidence_record=evidence, architecture_revision_id="arch:impl-aware")
    assert [item["pin_name"] for item in catalog["terminals"]] == ["TX"]
    assert not any(item["pin_name"] in {"PB6", "PB7"} for item in catalog["terminals"])


def test_nc_terminal_cannot_be_assigned(tmp_path):
    mcu = _selected("mcu", "bare_ic")
    sink = _selected("sink", "prebuilt_module", mpn="SINK-MODULE")
    mcu_evidence = _evidence(mcu, {
        "package_pins": [{"package_pin_number": "1", "pin_name": "NC", "electrical_type": "nc", "alternate_functions": ["UART_TX"], "page": 12}],
    })
    sink_evidence = _evidence(sink, {
        "external_pads": [{"pad_number": "1", "pin_name": "RX", "alternate_functions": ["UART_RX"], "direction": "input", "page": 2}],
    })
    revision = _revision([mcu, sink], [
        _intent("uart", _endpoint("mcu", "UART_TX", "output", protocol="UART", physical_terminal="NC"), _endpoint("sink", "UART_RX", "input", protocol="UART"), "UART")
    ])
    result = _resolve(revision, [{"id": "mcu"}, {"id": "sink"}], tmp_path, [mcu_evidence, sink_evidence])
    assert result["interface_intents"][0]["source"]["physical_terminal"] is None
    assert any("nc_pin" in item["message"] for item in result["findings"] if item["code"] == "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT")


def test_unresolved_external_connector_keeps_catalog_and_revision_unresolved(tmp_path):
    board = _selected("board", "board_module", mpn="CONTROL-BOARD-A")
    board_evidence = _evidence(board, {
        "external_connectors": [
            {"connector_id": "J1", "pins": [{"pin_number": "1", "pin_name": "VIN", "electrical_type": "power_in", "page": 5}]},
            {"connector_id": "J2", "name": "Signal connector", "page": 6},  # connector exists, pin contract absent
        ],
    })
    catalog = normalize_terminal_catalog(board, evidence_record=board_evidence, architecture_revision_id="arch:impl-aware")
    assert catalog["complete"] is False
    assert "J2" in catalog["unresolved_external_interfaces"]

    result = _resolve(_revision([board], []), [{"id": "board"}], tmp_path, [board_evidence])
    assert result["terminal_resolution_status"] == "terminals_unresolved"
    assert "board" in result["terminal_resolution_summary"]["incomplete_catalog_component_ids"]
    assert result["wiring_ready"] is False


def test_verified_alternate_function_on_bare_ic_can_be_selected(tmp_path):
    mcu = _selected("mcu", "bare_ic")
    sink = _selected("sink", "prebuilt_module", mpn="UART-SINK")
    mcu_evidence = _evidence(mcu, {
        "package_pins": [
            {"package_pin_number": "42", "pin_name": "PA9", "alternate_functions": ["USART1_TX"], "direction": "output", "page": 12},
        ],
    })
    sink_evidence = _evidence(sink, {
        "external_pads": [{"pad_number": "1", "pin_name": "RX", "alternate_functions": ["UART_RX"], "direction": "input", "page": 2}],
    })
    revision = _revision([mcu, sink], [
        _intent("uart", _endpoint("mcu", "USART1_TX", "output", protocol="UART", physical_terminal="PA9"), _endpoint("sink", "UART_RX", "input", protocol="UART"), "UART")
    ])
    result = _resolve(revision, [{"id": "mcu"}, {"id": "sink"}], tmp_path, [mcu_evidence, sink_evidence])
    source = result["interface_intents"][0]["source"]
    assert source["physical_terminal"] == "42"
    assert source["physical_terminal_status"] == "deterministically_verified"


def test_duplicate_external_terminal_assignment_is_rejected(tmp_path):
    board = _selected("board", "board_module", mpn="CONTROL-BOARD-B")
    sink_a = _selected("sink_a", "prebuilt_module", mpn="SINK-A")
    sink_b = _selected("sink_b", "prebuilt_module", mpn="SINK-B")
    board_evidence = _evidence(board, {
        "external_connectors": [{
            "connector_id": "J3",
            "pins": [{"pin_number": "4", "pin_name": "PWM_OUT", "alternate_functions": ["PWM"], "direction": "output", "exclusive": True, "page": 7}],
        }],
    })
    sink_a_evidence = _evidence(sink_a, {"external_pads": [{"pad_number": "1", "pin_name": "PWM", "alternate_functions": ["PWM"], "direction": "input", "page": 1}]})
    sink_b_evidence = _evidence(sink_b, {"external_pads": [{"pad_number": "1", "pin_name": "PWM", "alternate_functions": ["PWM"], "direction": "input", "page": 1}]})
    revision = _revision([board, sink_a, sink_b], [
        _intent("a", _endpoint("board", "PWM", "output", physical_terminal="PWM_OUT"), _endpoint("sink_a", "PWM", "input"), "PWM"),
        _intent("b", _endpoint("board", "PWM", "output", physical_terminal="PWM_OUT"), _endpoint("sink_b", "PWM", "input"), "PWM"),
    ])
    result = _resolve(revision, [{"id": "board"}, {"id": "sink_a"}, {"id": "sink_b"}], tmp_path, [board_evidence, sink_a_evidence, sink_b_evidence])
    assert any(item["code"] == "PHYSICAL_TERMINAL.DUPLICATE_OWNERSHIP" for item in result["findings"])
    assert result["wiring_ready"] is False


def test_legacy_implementation_agnostic_terminal_cache_is_not_reused(tmp_path):
    root = tmp_path / "terminals"
    root.mkdir()
    key = stable_terminal_cache_key("Example Hardware", "BOARD-X", "rev:old")
    (root / f"{key}.json").write_text(
        __import__("json").dumps({
            "cache_schema_version": 1,
            "catalog": {
                "implementation_level": "board_module",
                "terminals": [{"pin_name": "PA9", "physical_pin_number": "42"}],
            },
        }),
        encoding="utf-8",
    )
    cache = NormalizedPhysicalTerminalCache(root)
    assert cache.get_catalog("Example Hardware", "BOARD-X", "rev:old") is None


def test_connector_implementation_uses_connector_terminals_only():
    selected = _selected("connector", "connector", mpn="CONN-4P")
    evidence = _evidence(selected, {
        "connector_terminals": [
            {"connector_id": "J1", "pin_number": "1", "pin_name": "VIN", "electrical_type": "power_in", "page": 2},
            {"connector_id": "J1", "pin_number": "2", "pin_name": "GND", "electrical_type": "ground", "page": 2},
        ],
        "pinout": [{"pin_number": "99", "pin_name": "INTERNAL_TEST", "page": 8}],
    })
    catalog = normalize_terminal_catalog(selected, evidence_record=evidence, architecture_revision_id="arch:impl-aware")
    assert {item["pin_name"] for item in catalog["terminals"]} == {"VIN", "GND"}
    assert all(item["connector_id"] == "J1" for item in catalog["terminals"])
    assert all(item["external_internal_classification"] == "external" for item in catalog["terminals"])


def test_external_device_uses_documented_pigtail_contract_only():
    selected = _selected("actuator", "external_device", mpn="ACTUATOR-X")
    evidence = _evidence(selected, {
        "pigtail_terminals": [
            {"connector_id": "PIGTAIL", "terminal_label": "RED", "pin_name": "MOTOR+", "electrical_type": "power_in", "current_limit_a": 8.0, "page": 4},
            {"connector_id": "PIGTAIL", "terminal_label": "BLACK", "pin_name": "MOTOR-", "electrical_type": "return", "current_limit_a": 8.0, "page": 4},
        ],
        "pinout": [{"pin_number": "6", "pin_name": "INTERNAL_HALL", "page": 10}],
    })
    catalog = normalize_terminal_catalog(selected, evidence_record=evidence, architecture_revision_id="arch:impl-aware")
    assert {item["pin_name"] for item in catalog["terminals"]} == {"MOTOR+", "MOTOR-"}
    assert all(item["connector_id"] == "PIGTAIL" for item in catalog["terminals"])
    assert all(item["recommended_operating_range"]["current_max"] == 8.0 for item in catalog["terminals"])


def test_incomplete_provider_terminal_catalog_is_not_cached(tmp_path):
    selected = _selected("board", "board_module", mpn="BOARD-INCOMPLETE")
    record = _evidence(selected, {
        "external_connectors": [
            {"connector_id": "J1", "pins": [{"pin_number": "1", "pin_name": "VIN", "electrical_type": "power_in", "page": 2}]},
            {"connector_id": "J2", "name": "Signal header", "page": 3},
        ],
    })
    part_cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    terminal_cache = NormalizedPhysicalTerminalCache(tmp_path / "terminals")
    part_cache.put(record)
    service = PhysicalTerminalCatalogService(part_cache=part_cache, terminal_cache=terminal_cache)
    catalog = service.catalog_for_part(selected, component={"id": "board"}, architecture_revision_id="arch:impl-aware")
    assert catalog["complete"] is False
    assert terminal_cache.get_catalog(selected["manufacturer"], selected["mpn"], selected["evidence_revision"]) is None
