from __future__ import annotations

from copy import deepcopy

import pytest

from electrical_design.models import PhysicalTerminalStatus
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.terminal_cache import NormalizedPhysicalTerminalCache
from electrical_design.terminal_resolution import (
    PhysicalTerminalCatalogService,
    filter_renderer_endpoints,
    normalize_terminal_catalog,
    resolve_revision_terminals,
)
from schematic_pin_catalog import CATALOGS, enrich_component_with_pin_catalog
from schematic_patch import COMPONENT_LIBRARY as PATCH_COMPONENT_LIBRARY, _part_definition_from_operation, canonical_schematic_for_planner


def _trace(component_id: str) -> dict:
    return {
        "architecture_revision_id": "arch:1",
        "architecture_component_ids": [component_id],
        "architecture_interface_ids": [],
        "requirement_ids": [],
        "evidence_ids": ["evidence:datasheet"],
    }


def _selected(component_id: str, implementation_level: str = "bare_ic") -> dict:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "Acme Semiconductor",
        "mpn": f"ACME-{component_id.upper()}",
        "exact_part": f"ACME-{component_id.upper()}",
        "implementation_level": implementation_level,
        "module_classification": implementation_level,
        "selection_status": "document_supported",
        "datasheet_url": f"https://manufacturer.example/{component_id}.pdf",
        "evidence_ids": ["evidence:datasheet"],
        "evidence_revision": "sha256:revA",
        "hard_constraint_pass": True,
        "traceability": _trace(component_id),
    }


def _role(component_id: str, implementation_class: str = "bare_ic") -> dict:
    return {
        "component_id": component_id,
        "implementation_class": implementation_class,
        "included_in_electrical_realization": True,
    }


def _endpoint(component_id: str, logical_role: str, direction: str, *, protocol: str = "", physical_terminal: str | None = None) -> dict:
    return {
        "component_id": component_id,
        "logical_role": logical_role,
        "protocol": protocol,
        "direction": direction,
        "voltage_domain": "3.3V",
        "physical_terminal": physical_terminal,
        "physical_terminal_status": "proposed" if physical_terminal else "unresolved",
        "evidence_id": "",
        "confidence": 0.0,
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
            "architecture_revision_id": "arch:1",
            "architecture_component_ids": [source["component_id"], target["component_id"]],
            "architecture_interface_ids": [intent_id],
            "requirement_ids": [],
            "evidence_ids": [],
        },
    }


def _revision(selected_parts, roles, intents, requirements=None):
    return {
        "architecture_revision_id": "arch:1",
        "selected_parts": deepcopy(selected_parts),
        "implementation_roles": deepcopy(roles),
        "interface_intents": deepcopy(intents),
        "electrical_requirements": deepcopy(requirements or []),
        "findings": [],
        "parts_ready": True,
        "wiring_ready": False,
    }


def _verified_pin(number: str, name: str, *, functions=None, electrical_type="signal", direction="bidirectional", **extra):
    return {
        "physical_pin_number": number,
        "pin_name": name,
        "alternate_functions": list(functions or []),
        "electrical_type": electrical_type,
        "direction": direction,
        "verification_status": "document_supported",
        "evidence_id": "evidence:datasheet",
        **extra,
    }



def _resolve(revision: dict, components: list[dict], tmp_path):
    return resolve_revision_terminals(
        revision,
        components=components,
        part_cache=NormalizedPartEvidenceCache(tmp_path / "part-cache"),
        terminal_cache=NormalizedPhysicalTerminalCache(tmp_path / "terminal-cache"),
    )

def test_architecture_connection_gpio18_does_not_create_gpio18():
    assert CATALOGS == {}
    architecture_component = {
        "id": "controller",
        "type": "Microcontroller",
        "pins": ["GPIO18"],
        "interfaces": ["GPIO18"],
    }
    enriched = enrich_component_with_pin_catalog(architecture_component, None, {})
    assert enriched["pins"] == []
    assert enriched["physical_terminal_authority"] is False


def test_verified_catalog_gpio18_may_be_used():
    electrical_design = {
        "selected_parts": [_selected("controller", "board_module")],
        "physical_terminals": [{
            "id": "terminal:controller:gpio18",
            "component_id": "controller",
            "part_id": "part:controller",
            "terminal": "GPIO18",
            "physical_pin_number": "J3-9",
            "pin_name": "GPIO18",
            "alternate_functions": ["GPIO18", "SPI2_SCK"],
            "electrical_type": "signal",
            "direction": "bidirectional",
            "status": "document_supported",
            "source": {"kind": "manufacturer_datasheet"},
            "evidence_ids": ["evidence:datasheet"],
            "exposed": True,
        }],
    }
    enriched = enrich_component_with_pin_catalog({"id": "controller", "pins": ["GPIO18"]}, None, electrical_design)
    assert [pin["label"] for pin in enriched["pins"]] == ["GPIO18"]
    assert enriched["pins"][0]["physical_terminal_authority"] is True
    valid, rejected = filter_renderer_endpoints(
        [{"part_id": "controller", "pin": "GPIO18"}],
        {"controller": electrical_design["physical_terminals"]},
    )
    assert len(valid) == 1
    assert rejected == []
    assert valid[0]["pin_number"] == "J3-9"


def test_invalid_alternate_function_is_rejected(tmp_path):
    components = [
        {"id": "mcu", "verified_physical_terminals": [_verified_pin("42", "PA9", functions=["TIM1_CH2"], direction="output")]},
        {"id": "radio", "verified_physical_terminals": [_verified_pin("1", "RX", functions=["UART_RX"], direction="input")]},
    ]
    revision = _revision(
        [_selected("mcu"), _selected("radio", "prebuilt_module")],
        [_role("mcu"), _role("radio", "prebuilt_module")],
        [_intent("uart", _endpoint("mcu", "UART_TX", "output", protocol="UART", physical_terminal="PA9"), _endpoint("radio", "UART_RX", "input", protocol="UART"), "UART")],
    )
    result = _resolve(revision, components, tmp_path)
    assert result["interface_intents"][0]["source"]["physical_terminal"] is None
    assert result["wiring_ready"] is False
    assert "uart:source" in result["terminal_resolution_summary"]["unresolved_endpoint_ids"]


def test_duplicate_pin_ownership_blocks_incompatible_functions(tmp_path):
    components = [
        {"id": "mcu", "verified_physical_terminals": [
            _verified_pin("42", "PA9", functions=["USART1_TX", "TIM1_CH2", "PWM"], direction="output"),
        ]},
        {"id": "uart_sink", "verified_physical_terminals": [_verified_pin("1", "RX", functions=["UART_RX"], direction="input")]},
        {"id": "pwm_sink", "verified_physical_terminals": [_verified_pin("1", "PWM_IN", functions=["PWM"], direction="input")]},
    ]
    intents = [
        _intent("uart", _endpoint("mcu", "UART_TX", "output", protocol="UART", physical_terminal="PA9"), _endpoint("uart_sink", "UART_RX", "input", protocol="UART"), "UART"),
        _intent("pwm", _endpoint("mcu", "PWM", "output", protocol="PWM", physical_terminal="PA9"), _endpoint("pwm_sink", "PWM", "input", protocol="PWM"), "PWM"),
    ]
    revision = _revision(
        [_selected("mcu"), _selected("uart_sink", "prebuilt_module"), _selected("pwm_sink", "prebuilt_module")],
        [_role("mcu"), _role("uart_sink", "prebuilt_module"), _role("pwm_sink", "prebuilt_module")],
        intents,
    )
    result = _resolve(revision, components, tmp_path)
    assert any(item["code"] == "PHYSICAL_TERMINAL.DUPLICATE_OWNERSHIP" for item in result["findings"])
    assert result["wiring_ready"] is False


def test_unresolved_physical_pin_keeps_realization_incomplete(tmp_path):
    revision = _revision(
        [_selected("mcu"), _selected("sensor", "prebuilt_module")],
        [_role("mcu"), _role("sensor", "prebuilt_module")],
        [_intent("uart", _endpoint("mcu", "UART_TX", "output", protocol="UART"), _endpoint("sensor", "UART_RX", "input", protocol="UART"), "UART")],
    )
    result = _resolve(revision, [{"id": "mcu"}, {"id": "sensor"}], tmp_path)
    assert result["terminal_resolution_status"] == "terminals_unresolved"
    assert result["wiring_ready"] is False
    assert set(result["terminal_resolution_summary"]["missing_catalog_component_ids"]) == {"mcu", "sensor"}


def test_module_exposes_only_documented_external_pads():
    selected = _selected("sensor", "prebuilt_module")
    component = {
        "id": "sensor",
        "verified_physical_terminals": [
            _verified_pin("P1", "VCC", electrical_type="power_in", direction="none"),
            _verified_pin("P2", "SDA", functions=["I2C_SDA"], direction="bidirectional"),
            _verified_pin("U1-7", "INT_INTERNAL", functions=["INT"], internal=True),
        ],
    }
    catalog = normalize_terminal_catalog(selected, component=component, architecture_revision_id="arch:1")
    assert {item["pin_name"] for item in catalog["terminals"]} == {"VCC", "SDA"}
    assert catalog["external_only"] is True


def test_bare_ic_requires_documented_mandatory_power_pins(tmp_path):
    component = {
        "id": "mcu",
        "verified_physical_terminals": [
            _verified_pin("1", "VDD", electrical_type="power", direction="none"),
            _verified_pin("2", "VSS", electrical_type="ground", direction="none"),
            _verified_pin("3", "PA9", functions=["USART1_TX"], direction="output"),
        ],
    }
    revision = _revision([_selected("mcu")], [_role("mcu")], [])
    result = _resolve(revision, [component], tmp_path)
    omissions = [item for item in result["findings"] if item["code"] == "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED"]
    assert len(omissions) == 2
    assert result["wiring_ready"] is False


def test_nc_pin_cannot_be_connected(tmp_path):
    components = [
        {"id": "mcu", "verified_physical_terminals": [
            _verified_pin("5", "NC", functions=[], electrical_type="nc", direction="none", nc=True),
        ]},
        {"id": "sink", "verified_physical_terminals": [_verified_pin("1", "IN", functions=["GPIO"], direction="input")]},
    ]
    revision = _revision(
        [_selected("mcu"), _selected("sink", "prebuilt_module")],
        [_role("mcu"), _role("sink", "prebuilt_module")],
        [_intent("gpio", _endpoint("mcu", "GPIO", "output", physical_terminal="NC"), _endpoint("sink", "GPIO", "input"))],
    )
    result = _resolve(revision, components, tmp_path)
    assert result["interface_intents"][0]["source"]["physical_terminal"] is None
    assert any("nc_pin" in item["message"] for item in result["findings"] if item["code"] == "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT")


def test_renderer_receives_only_valid_physical_endpoints():
    terminals = {
        "mcu": [
            {
                "id": "t:gpio18", "component_id": "mcu", "terminal": "GPIO18", "physical_pin_number": "12", "pin_name": "GPIO18",
                "alternate_functions": ["GPIO18"], "status": PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value, "exposed": True, "nc": False,
            },
            {
                "id": "t:nc", "component_id": "mcu", "terminal": "NC", "physical_pin_number": "13", "pin_name": "NC",
                "alternate_functions": [], "status": PhysicalTerminalStatus.DOCUMENT_SUPPORTED.value, "exposed": True, "nc": True,
            },
        ]
    }
    valid, rejected = filter_renderer_endpoints(
        [
            {"part_id": "mcu", "pin": "GPIO18"},
            {"part_id": "mcu", "pin": "PA9"},
            {"part_id": "mcu", "pin": "NC"},
        ],
        terminals,
    )
    assert [item["pin_number"] for item in valid] == ["12"]
    assert len(rejected) == 2


def test_input_output_direction_mismatch_is_rejected(tmp_path):
    components = [
        {"id": "mcu", "verified_physical_terminals": [_verified_pin("8", "PA0", functions=["ADC1_IN0"], direction="input")]},
        {"id": "sink", "verified_physical_terminals": [_verified_pin("1", "IN", functions=["GPIO"], direction="input")]},
    ]
    revision = _revision(
        [_selected("mcu"), _selected("sink", "prebuilt_module")],
        [_role("mcu"), _role("sink", "prebuilt_module")],
        [_intent("drive", _endpoint("mcu", "GPIO", "output", physical_terminal="PA0"), _endpoint("sink", "GPIO", "input"))],
    )
    result = _resolve(revision, components, tmp_path)
    assert result["interface_intents"][0]["source"]["physical_terminal"] is None
    assert any("direction_mismatch" in item["message"] for item in result["findings"] if item["code"] == "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT")



def test_architecture_connection_pin_hint_is_not_a_terminal_without_catalog(tmp_path):
    revision = _revision(
        [_selected("mcu"), _selected("sink", "prebuilt_module")],
        [_role("mcu"), _role("sink", "prebuilt_module")],
        [_intent(
            "gpio_connection",
            _endpoint("mcu", "GPIO", "output", physical_terminal="GPIO18"),
            _endpoint("sink", "GPIO", "input"),
        )],
    )
    result = _resolve(revision, [{"id": "mcu", "pins": ["GPIO18"]}, {"id": "sink"}], tmp_path)
    source = result["interface_intents"][0]["source"]
    assert source["physical_terminal"] is None
    assert source["physical_terminal_status"] == "unresolved"
    assert not [item for item in result["physical_terminals"] if item["component_id"] == "mcu"]


def test_unique_verified_gpio18_is_allocated_deterministically(tmp_path):
    components = [
        {"id": "mcu", "verified_physical_terminals": [_verified_pin("12", "GPIO18", functions=["GPIO"])]},
        {"id": "sink", "verified_physical_terminals": [_verified_pin("1", "IN", functions=["GPIO"], direction="input")]},
    ]
    revision = _revision(
        [_selected("mcu"), _selected("sink", "prebuilt_module")],
        [_role("mcu"), _role("sink", "prebuilt_module")],
        [_intent("gpio", _endpoint("mcu", "GPIO", "output", physical_terminal="GPIO18"), _endpoint("sink", "GPIO", "input"))],
    )
    result = _resolve(revision, components, tmp_path)
    source = result["interface_intents"][0]["source"]
    assert source["physical_terminal"] == "12"
    assert source["physical_terminal_status"] == "deterministically_verified"
    assert source["physical_terminal_id"]


def test_multiple_legal_terminals_create_design_decision(tmp_path):
    components = [
        {"id": "mcu", "verified_physical_terminals": [
            _verified_pin("42", "PA9", functions=["USART1_TX"], direction="output"),
            _verified_pin("58", "PB6", functions=["USART1_TX"], direction="output"),
        ]},
        {"id": "sink", "verified_physical_terminals": [_verified_pin("1", "RX", functions=["UART_RX"], direction="input")]},
    ]
    revision = _revision(
        [_selected("mcu"), _selected("sink", "prebuilt_module")],
        [_role("mcu"), _role("sink", "prebuilt_module")],
        [_intent("uart_choice", _endpoint("mcu", "UART_TX", "output", protocol="UART"), _endpoint("sink", "UART_RX", "input", protocol="UART"), "UART")],
    )
    result = _resolve(revision, components, tmp_path)
    assert result["terminal_resolution_status"] == "design_decision_required"
    source = result["interface_intents"][0]["source"]
    assert source["physical_terminal"] is None
    assert len(source["candidate_terminal_ids"]) == 2


def test_peripheral_instance_conflict_is_rejected(tmp_path):
    components = [
        {"id": "mcu", "verified_physical_terminals": [_verified_pin("17", "PA2", functions=["USART2_TX"], direction="output")]},
        {"id": "sink", "verified_physical_terminals": [_verified_pin("1", "RX", functions=["UART_RX"], direction="input")]},
    ]
    revision = _revision(
        [_selected("mcu"), _selected("sink", "prebuilt_module")],
        [_role("mcu"), _role("sink", "prebuilt_module")],
        [_intent("uart_instance", _endpoint("mcu", "USART1_TX", "output", protocol="UART", physical_terminal="PA2"), _endpoint("sink", "UART_RX", "input", protocol="UART"), "UART")],
    )
    result = _resolve(revision, components, tmp_path)
    assert result["interface_intents"][0]["source"]["physical_terminal"] is None
    assert any("peripheral_instance_mismatch" in item["message"] for item in result["findings"] if item["code"] == "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT")


def test_power_pin_cannot_be_used_as_signal(tmp_path):
    components = [
        {"id": "mcu", "verified_physical_terminals": [_verified_pin("1", "VDD", functions=["GPIO"], electrical_type="power_in", direction="none")]},
        {"id": "sink", "verified_physical_terminals": [_verified_pin("1", "IN", functions=["GPIO"], direction="input")]},
    ]
    revision = _revision(
        [_selected("mcu"), _selected("sink", "prebuilt_module")],
        [_role("mcu"), _role("sink", "prebuilt_module")],
        [_intent("bad_power_signal", _endpoint("mcu", "GPIO", "output", physical_terminal="VDD"), _endpoint("sink", "GPIO", "input"))],
    )
    result = _resolve(revision, components, tmp_path)
    assert result["interface_intents"][0]["source"]["physical_terminal"] is None
    assert any("power_pin_used_as_signal" in item["message"] for item in result["findings"] if item["code"] == "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT")


def test_unverified_catalog_field_does_not_create_terminal():
    selected = _selected("mcu")
    catalog = normalize_terminal_catalog(
        selected,
        component={"id": "mcu", "physical_terminal_catalog": [{"pin_number": "42", "pin_name": "PA9"}]},
        architecture_revision_id="arch:1",
    )
    assert catalog["terminals"] == []
    assert catalog["source"] == "unresolved"


def test_provider_evidence_pinout_populates_normalized_terminal_cache(tmp_path):
    part_cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    terminal_cache = NormalizedPhysicalTerminalCache(tmp_path / "terminals")
    selected = _selected("mcu")
    part_cache.put({
        "manufacturer": selected["manufacturer"],
        "mpn": selected["mpn"],
        "evidence_revision": selected["evidence_revision"],
        "evidence_ids": ["evidence:manufacturer-datasheet"],
        "evidence": {
            "document_hash": selected["evidence_revision"],
            "pinout": [
                {"pin_number": "42", "name": "PA9", "function": "USART1_TX", "direction": "output"},
                {"pin_number": "43", "name": "PA10", "function": "USART1_RX", "direction": "input"},
            ],
        },
    })
    service = PhysicalTerminalCatalogService(part_cache=part_cache, terminal_cache=terminal_cache)
    catalog = service.catalog_for_part(selected, component={"id": "mcu"}, architecture_revision_id="arch:1")
    assert catalog["source"] == "provider_backed_evidence"
    assert {item["pin_name"] for item in catalog["terminals"]} == {"PA9", "PA10"}
    cached = terminal_cache.get_catalog(selected["manufacturer"], selected["mpn"], selected["evidence_revision"])
    assert cached is not None
    assert len(cached["terminals"]) == 2


def test_duplicate_exclusive_connector_pad_blocks_even_same_role(tmp_path):
    components = [
        {"id": "connector", "connector_specification": {
            "id": "J1", "status": "document_supported", "evidence_id": "evidence:connector",
            "pins": [{
                "pin_number": "1", "pin_name": "SIG", "functions": ["GPIO"],
                "electrical_type": "signal", "direction": "bidirectional", "exclusive": True,
            }],
        }},
        {"id": "sink_a", "verified_physical_terminals": [_verified_pin("1", "IN", functions=["GPIO"], direction="input")]},
        {"id": "sink_b", "verified_physical_terminals": [_verified_pin("1", "IN", functions=["GPIO"], direction="input")]},
    ]
    revision = _revision(
        [_selected("connector", "connector"), _selected("sink_a", "prebuilt_module"), _selected("sink_b", "prebuilt_module")],
        [_role("connector", "connector"), _role("sink_a", "prebuilt_module"), _role("sink_b", "prebuilt_module")],
        [
            _intent("edge_a", _endpoint("connector", "GPIO", "output", physical_terminal="SIG"), _endpoint("sink_a", "GPIO", "input")),
            _intent("edge_b", _endpoint("connector", "GPIO", "output", physical_terminal="SIG"), _endpoint("sink_b", "GPIO", "input")),
        ],
    )
    result = _resolve(revision, components, tmp_path)
    assert any(item["code"] == "PHYSICAL_TERMINAL.DUPLICATE_OWNERSHIP" for item in result["findings"])
    assert result["wiring_ready"] is False



def test_schematic_patch_has_no_hardcoded_physical_pin_catalog():
    assert PATCH_COMPONENT_LIBRARY == {}
    canonical = canonical_schematic_for_planner({"schematicParts": [], "traces": []})
    assert canonical["available_library_keys"] == []
    assert canonical["available_component_library"] == []


def test_model_inline_part_definition_cannot_create_physical_pins():
    state = {"schematicParts": [], "traces": []}
    with pytest.raises(ValueError, match="no verified physical-terminal authority"):
        _part_definition_from_operation(state, {
            "library_key": "fake_mcu",
            "definition": {
                "name": "Fake MCU",
                "pins": [{"number": "42", "label": "PA9"}],
            },
        })


def test_user_verified_component_library_definition_is_usable():
    state = {
        "schematicParts": [],
        "traces": [],
        "componentLibrary": {
            "verified_connector": {
                "library_key": "verified_connector",
                "type": "connector",
                "name": "Verified connector",
                "pins": [{
                    "number": "3",
                    "label": "TX",
                    "physical_terminal_id": "terminal:J1:3",
                    "physical_terminal_status": "user_verified",
                    "physical_terminal_authority": True,
                    "source": {"kind": "user_verified", "reference": "connector:J1"},
                }],
            },
        },
    }
    definition = _part_definition_from_operation(state, {"library_key": "verified_connector"})
    assert definition["pins"][0]["physical_terminal_id"] == "terminal:J1:3"
    canonical = canonical_schematic_for_planner(state)
    assert canonical["available_library_keys"] == ["verified_connector"]
