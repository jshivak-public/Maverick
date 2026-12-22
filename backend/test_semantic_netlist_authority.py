from __future__ import annotations

from copy import deepcopy
import sys
import types

from electrical_design.semantic_netlist import synthesize_semantic_netlist, validate_semantic_netlist


def _trace(*component_ids: str, interface_ids: list[str] | None = None, evidence_ids: list[str] | None = None) -> dict:
    return {
        "architecture_revision_id": "arch:semantic:1",
        "architecture_component_ids": list(component_ids),
        "architecture_interface_ids": list(interface_ids or []),
        "requirement_ids": [],
        "evidence_ids": list(evidence_ids or []),
    }


def _part(component_id: str, *, level: str = "bare_ic", mpn: str | None = None) -> dict:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "Example Devices",
        "mpn": mpn or f"EX-{component_id.upper()}",
        "exact_part": mpn or f"EX-{component_id.upper()}",
        "part_type": "module" if "module" in level else "ic",
        "implementation_level": level,
        "module_classification": level,
        "selection_status": "document_supported",
        "datasheet_url": f"https://manufacturer.example/{component_id}.pdf",
        "evidence_ids": [f"evidence:{component_id}"],
        "hard_constraint_pass": True,
        "traceability": _trace(component_id, evidence_ids=[f"evidence:{component_id}"]),
    }


def _role(component_id: str, implementation_class: str) -> dict:
    return {
        "id": f"role:{component_id}",
        "component_id": component_id,
        "implementation_class": implementation_class,
        "included_in_electrical_realization": implementation_class != "mechanical_only",
        "requires_internal_circuit_synthesis": implementation_class == "bare_ic",
        "expose_external_terminals_only": implementation_class in {"prebuilt_module", "board_module", "connector", "external_device"},
        "traceability": _trace(component_id),
    }


def _terminal(
    component_id: str,
    terminal_id: str,
    pin_number: str,
    pin_name: str,
    *,
    direction: str = "bidirectional",
    electrical_type: str = "signal",
    logic_domain: str = "3.3V",
    functions: list[str] | None = None,
) -> dict:
    return {
        "id": terminal_id,
        "component_id": component_id,
        "part_id": f"part:{component_id}",
        "terminal": pin_name,
        "physical_pin_number": pin_number,
        "pin_name": pin_name,
        "alternate_functions": list(functions or [pin_name]),
        "electrical_type": electrical_type,
        "direction": direction,
        "logic_domain": logic_domain,
        "status": "document_supported",
        "source": {"kind": "manufacturer_datasheet"},
        "confidence": 1.0,
        "evidence_id": f"evidence:{component_id}",
        "evidence_ids": [f"evidence:{component_id}"],
        "exposed": True,
        "traceability": _trace(component_id, evidence_ids=[f"evidence:{component_id}"]),
    }


def _intent(
    interface_id: str,
    source_component: str,
    source_role: str,
    source_terminal: str,
    target_component: str,
    target_role: str,
    target_terminal: str,
    *,
    protocol: str,
    source_direction: str = "output",
    target_direction: str = "input",
) -> dict:
    return {
        "id": f"intent:{interface_id}",
        "architecture_interface_id": interface_id,
        "protocol": protocol,
        "source": {
            "component_id": source_component,
            "logical_role": source_role,
            "protocol": protocol,
            "direction": source_direction,
            "voltage_domain": "3.3V",
            "physical_terminal_id": source_terminal,
            "physical_terminal_status": "document_supported",
            "evidence_id": f"evidence:{source_component}",
            "confidence": 1.0,
        },
        "target": {
            "component_id": target_component,
            "logical_role": target_role,
            "protocol": protocol,
            "direction": target_direction,
            "voltage_domain": "3.3V",
            "physical_terminal_id": target_terminal,
            "physical_terminal_status": "document_supported",
            "evidence_id": f"evidence:{target_component}",
            "confidence": 1.0,
        },
        "requirement_ids": [],
        "evidence_ids": [],
        "traceability": _trace(source_component, target_component, interface_ids=[interface_id]),
    }


def _support_component(
    component_id: str,
    block_id: str,
    owner_component_id: str,
    requirement_key: str,
    contracts: list[dict],
    *,
    kind: str = "resistor",
    role: str = "support resistor",
    metadata: dict | None = None,
) -> tuple[dict, list[dict], list[dict], dict]:
    circuit_terminal_ids = [contract["circuit_terminal_id"] for contract in contracts]
    circuit_terminals = []
    physical_terminals = []
    for index, circuit_terminal_id in enumerate(circuit_terminal_ids, start=1):
        physical_id = f"physical:{component_id}:{index}"
        circuit_terminals.append({
            "id": circuit_terminal_id,
            "circuit_component_id": component_id,
            "name": str(index),
            "electrical_type": "passive",
            "direction": "passive",
            "physical_terminal_id": physical_id,
            "physical_terminal_status": "document_supported",
            "required": True,
            "traceability": _trace(owner_component_id),
        })
        physical_terminals.append(_terminal(
            component_id,
            physical_id,
            str(index),
            str(index),
            direction="passive",
            electrical_type="passive",
            logic_domain="",
        ))
    support = {
        "id": component_id,
        "circuit_block_id": block_id,
        "owner_component_id": owner_component_id,
        "kind": kind,
        "role": role,
        "reason_required": "Required by selected implementation evidence.",
        "status": "document_supported",
        "value": 100.0,
        "unit": "ohm",
        "value_status": "document_supported",
        "authority": "datasheet_requirement",
        "authority_rank": 2,
        "selected_part_id": f"part:{component_id}",
        "circuit_terminal_ids": circuit_terminal_ids,
        "physical_terminal_ids": [item["id"] for item in physical_terminals],
        "semantic_net_ids": [],
        "evidence_ids": [f"evidence:{component_id}"],
        "calculation_ids": [],
        "placement_constraint": "Place adjacent to the owning signal endpoint.",
        "connection_requirements": contracts,
        "connectivity_status": "pending_semantic_netlist",
        "required": True,
        "provisional": False,
        "metadata": {"requirement_key": requirement_key, **(metadata or {})},
        "traceability": _trace(owner_component_id, evidence_ids=[f"evidence:{component_id}"]),
    }
    return support, circuit_terminals, physical_terminals, _part(component_id, level="discrete_component")


def _revision(*, parts: list[dict], roles: list[dict], terminals: list[dict], intents: list[dict], blocks=None, components=None, circuit_terminals=None) -> dict:
    return {
        "schema_version": "1.0",
        "architecture_revision_id": "arch:semantic:1",
        "selected_parts": deepcopy(parts),
        "implementation_roles": deepcopy(roles),
        "physical_terminals": deepcopy(terminals),
        "interface_intents": deepcopy(intents),
        "circuit_blocks": deepcopy(blocks or []),
        "circuit_components": deepcopy(components or []),
        "circuit_terminals": deepcopy(circuit_terminals or []),
        "electrical_requirements": [],
        "findings": [],
        "parts_ready": True,
        "terminal_wiring_ready": True,
        "support_ready": True,
        "wiring_ready": True,
    }


def _endpoint_part_sets(result: dict) -> list[set[str]]:
    return [
        {endpoint.get("part_id") for endpoint in net.get("endpoints", []) if endpoint.get("part_id")}
        for net in result["semantic_nets"]
    ]


def test_architecture_pwm_intent_can_expand_through_series_support_without_direct_net():
    block_id = "block:pwm-input"
    contracts = [
        {"relationship": "series", "circuit_terminal_id": "ct:r:pwm:1", "required": True},
        {"relationship": "series", "circuit_terminal_id": "ct:r:pwm:2", "required": True},
    ]
    support, cterms, support_pins, support_part = _support_component(
        "support:pwm_series",
        block_id,
        "driver",
        "pwm_input_series_resistor",
        contracts,
        metadata={"series_target_logical_roles": ["PWM_IN", "PWM"]},
    )
    block = {
        "id": block_id,
        "component_ids": ["driver", support["id"]],
        "kind": "MOTOR_DRIVER",
        "status": "resolved",
        "description": "Driver PWM input implementation",
        "owner_component_id": "driver",
        "architecture_interface_ids": ["pwm"],
        "support_component_ids": [support["id"]],
        "primary_part_ids": ["part:driver"],
        "traceability": _trace("driver", interface_ids=["pwm"]),
    }
    pins = [
        _terminal("mcu", "pt:mcu:pwm", "10", "PWM_OUT", direction="output", functions=["PWM"]),
        _terminal("driver", "pt:driver:pwm", "3", "PWM_IN", direction="input", functions=["PWM"]),
        *support_pins,
    ]
    rev = _revision(
        parts=[_part("mcu"), _part("driver"), support_part],
        roles=[_role("mcu", "bare_ic"), _role("driver", "bare_ic")],
        terminals=pins,
        intents=[_intent("pwm", "mcu", "PWM", "pt:mcu:pwm", "driver", "PWM_IN", "pt:driver:pwm", protocol="PWM")],
        blocks=[block],
        components=[support],
        circuit_terminals=cterms,
    )
    result = synthesize_semantic_netlist(rev)

    assert result["semantic_netlist_ready"] is True
    assert len(result["semantic_nets"]) == 2
    part_sets = _endpoint_part_sets(result)
    assert {"part:mcu", "part:driver"} not in part_sets
    assert {"part:mcu", "part:support:pwm_series"} in part_sets
    assert {"part:support:pwm_series", "part:driver"} in part_sets
    assert all(net["architecture_interface_ids"] == ["pwm"] for net in result["semantic_nets"])


def test_i2c_intent_expands_with_pullup_on_same_open_drain_semantic_bus():
    block_id = "block:i2c"
    contracts = [
        {
            "relationship": "bias",
            "circuit_terminal_id": "ct:pullup:bus",
            "architecture_interface_id": "i2c_sda",
            "target_logical_roles": ["SDA"],
            "required": True,
        },
        {
            "relationship": "bias_to_rail",
            "circuit_terminal_id": "ct:pullup:rail",
            "target_terminal_ids": ["pt:mcu:vdd"],
            "target_logical_roles": ["POWER"],
            "required": True,
        },
    ]
    pullup, cterms, pullup_pins, pullup_part = _support_component(
        "support:i2c_pullup",
        block_id,
        "mcu",
        "i2c_sda_pullup",
        contracts,
        role="I2C SDA pull-up",
    )
    block = {
        "id": block_id,
        "component_ids": ["mcu", "sensor", pullup["id"]],
        "kind": "I2C_BUS",
        "status": "resolved",
        "description": "I2C bus implementation",
        "owner_component_id": "mcu",
        "architecture_interface_ids": ["i2c_sda"],
        "support_component_ids": [pullup["id"]],
        "primary_part_ids": ["part:mcu", "part:sensor"],
        "traceability": _trace("mcu", "sensor", interface_ids=["i2c_sda"]),
    }
    pins = [
        _terminal("mcu", "pt:mcu:sda", "20", "SDA", direction="bidirectional", functions=["I2C_SDA"]),
        _terminal("sensor", "pt:sensor:sda", "4", "SDA", direction="bidirectional", functions=["I2C_SDA"]),
        _terminal("psu", "pt:psu:vout", "1", "3V3", direction="output", electrical_type="power_out"),
        _terminal("mcu", "pt:mcu:vdd", "5", "VDD", direction="input", electrical_type="power_in"),
        *pullup_pins,
    ]
    intents = [
        _intent("i2c_sda", "mcu", "SDA", "pt:mcu:sda", "sensor", "SDA", "pt:sensor:sda", protocol="I2C", source_direction="bidirectional", target_direction="bidirectional"),
        _intent("rail_3v3", "psu", "POWER", "pt:psu:vout", "mcu", "POWER", "pt:mcu:vdd", protocol="POWER"),
    ]
    rev = _revision(
        parts=[_part("mcu"), _part("sensor"), _part("psu", level="prebuilt_module"), pullup_part],
        roles=[_role("mcu", "bare_ic"), _role("sensor", "bare_ic"), _role("psu", "prebuilt_module")],
        terminals=pins,
        intents=intents,
        blocks=[block],
        components=[pullup],
        circuit_terminals=cterms,
    )
    result = synthesize_semantic_netlist(rev)

    i2c_nets = [net for net in result["semantic_nets"] if "i2c_sda" in net["architecture_interface_ids"]]
    assert len(i2c_nets) == 1
    i2c = i2c_nets[0]
    assert i2c["signal_type"] == "open_drain"
    assert i2c["net_class"] == "I2C"
    assert i2c["protocol"] == "I2C"
    assert i2c["voltage_domain"] == "3.3V"
    assert set(i2c["part_ids"]) == {"part:mcu", "part:sensor", "part:support:i2c_pullup"}
    assert i2c["metadata"]["physical_terminal_authority"] is True
    assert i2c["metadata"]["signal_directions"] == ["bidirectional", "passive"]
    assert i2c["metadata"]["power_domains"] == ["3.3V"]
    assert i2c["metadata"]["provenance"]["architecture_interface_ids"] == ["i2c_sda"]
    assert i2c["metadata"]["provenance"]["evidence_ids"]
    # No second architecture-fallback net may recreate a plain two-part path.
    assert not any(set(net["part_ids"]) == {"part:mcu", "part:sensor"} for net in result["semantic_nets"])
    assert result["semantic_netlist_ready"] is True


def test_missing_physical_endpoint_keeps_final_semantic_netlist_noncanonical():
    source_pin = _terminal("mcu", "pt:mcu:tx", "7", "TX", direction="output", functions=["UART_TX"])
    intent = _intent("uart", "mcu", "UART_TX", "pt:mcu:tx", "module", "UART_RX", "pt:module:rx", protocol="UART")
    rev = _revision(
        parts=[_part("mcu"), _part("module", level="prebuilt_module")],
        roles=[_role("mcu", "bare_ic"), _role("module", "prebuilt_module")],
        terminals=[source_pin],
        intents=[intent],
    )
    result = synthesize_semantic_netlist(rev)

    assert result["semantic_netlist_status"] == "netlist_unresolved"
    assert result["semantic_netlist_ready"] is False
    assert result["wiring_ready"] is False
    assert result["semantic_nets"] == []
    assert any(item.get("architecture_interface_id") == "uart" for item in result["semantic_netlist_drafts"])
    assert any(item["code"] == "SEMANTIC_NETLIST.PENDING_DEPENDENCY" for item in result["findings"])
    assert not any(item["code"] == "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT" for item in result["findings"])
    assert validate_semantic_netlist(result) == []


def _install_flask_stub() -> None:
    if "flask" in sys.modules:
        return
    try:
        __import__("flask")
        return
    except ModuleNotFoundError:
        pass
    flask = types.ModuleType("flask")

    class Blueprint:
        def __init__(self, *args, **kwargs):
            pass

        def post(self, *args, **kwargs):
            return lambda fn: fn

    flask.Blueprint = Blueprint
    flask.Response = type("Response", (), {})
    flask.request = types.SimpleNamespace(get_json=lambda silent=True: {})
    flask.stream_with_context = lambda fn: fn
    sys.modules["flask"] = flask


def _schematic_modules():
    _install_flask_stub()
    import schematic_generation  # type: ignore
    import schematic_compiler  # type: ignore
    return schematic_generation, schematic_compiler


def _projectable_design() -> dict:
    return {
        "electrical_design_revision_id": "electrical:semantic:1",
        "parts_ready": True,
        "terminal_resolution_status": "terminals_resolved",
        "support_synthesis_status": "support_resolved",
        "semantic_netlist_status": "netlist_resolved",
        "semantic_netlist_ready": True,
        "support_ready": True,
        "wiring_ready": True,
        "implementation_roles": [
            {"component_id": "mcu", "implementation_class": "bare_ic"},
            {"component_id": "module", "implementation_class": "prebuilt_module"},
            {"component_id": "prop", "implementation_class": "mechanical_only"},
        ],
        "selected_parts": [
            _part("mcu"),
            _part("module", level="prebuilt_module"),
            _part("prop", level="mechanical_only"),
            _part("support:mcu_decouple", level="discrete_component"),
            _part("support:mcu_reset", level="discrete_component"),
        ],
        "physical_terminals": [
            _terminal("mcu", "pt:mcu:tx", "7", "TX", direction="output"),
            _terminal("module", "pt:module:rx", "J1-2", "RX", direction="input"),
            _terminal("support:mcu_decouple", "pt:cdec:1", "1", "1", direction="passive", electrical_type="passive"),
            _terminal("support:mcu_decouple", "pt:cdec:2", "2", "2", direction="passive", electrical_type="passive"),
            _terminal("support:mcu_reset", "pt:rreset:1", "1", "1", direction="passive", electrical_type="passive"),
            _terminal("support:mcu_reset", "pt:rreset:2", "2", "2", direction="passive", electrical_type="passive"),
        ],
        "circuit_components": [
            {"id": "support:mcu_decouple", "owner_component_id": "mcu", "kind": "capacitor", "role": "local decoupling", "selected_part_id": "part:support:mcu_decouple"},
            {"id": "support:mcu_reset", "owner_component_id": "mcu", "kind": "resistor", "role": "reset bias", "selected_part_id": "part:support:mcu_reset"},
        ],
        "semantic_nets": [{
            "id": "net:uart",
            "name": "UART_TX",
            "net_class": "SIGNAL",
            "voltage_domain": "3.3V",
            "signal_type": "signal",
            "endpoints": [
                {"part_id": "part:mcu", "component_id": "mcu", "physical_terminal_id": "pt:mcu:tx", "physical_pin_number": "7", "pin_name": "TX", "physical_terminal_status": "document_supported", "resolved": True},
                {"part_id": "part:module", "component_id": "module", "physical_terminal_id": "pt:module:rx", "physical_pin_number": "J1-2", "pin_name": "RX", "physical_terminal_status": "document_supported", "resolved": True},
            ],
            "physical_pin_numbers": ["7", "J1-2"],
            "part_ids": ["part:mcu", "part:module"],
            "circuit_block_ids": [],
            "architecture_intent_ids": ["intent:uart"],
            "architecture_interface_ids": ["uart"],
            "calculation_ids": [],
            "evidence_ids": ["evidence:mcu", "evidence:module"],
            "protocol": "UART",
            "logical_roles": ["UART_TX", "UART_RX"],
            "dependency_phase": "communication_buses",
            "dependency_order": 40,
            "realization_status": "resolved",
        }],
        "findings": [],
    }


def test_projection_expands_bare_ic_parts_omits_mechanical_and_keeps_module_single():
    sg, _ = _schematic_modules()
    design = _projectable_design()
    architecture = {
        "title": "Generic controller",
        "components": [
            {"id": "mcu", "label": "MCU", "type": "Microcontroller", "pins": ["FAKE_ARCH_PIN"]},
            {"id": "module", "label": "Commercial radio module", "type": "Module", "pins": ["FAKE_RX"]},
            {"id": "prop", "label": "Mechanical fan blade", "type": "Mechanical", "pins": ["NOT_A_PIN"]},
        ],
        "connections": [{"id": "arch_uart", "from": "mcu", "to": "module", "from_pin": "FAKE_ARCH_PIN", "to_pin": "FAKE_RX"}],
        "electrical_design": design,
    }
    plan = sg.semantic_netlist_to_schematic_plan(architecture, design)
    ids = {part["id"] for part in plan["parts"]}

    assert "part:prop" not in ids
    assert {"part:mcu", "part:support:mcu_decouple", "part:support:mcu_reset"}.issubset(ids)
    assert [part["id"] for part in plan["parts"]].count("part:module") == 1
    mcu = next(part for part in plan["parts"] if part["id"] == "part:mcu")
    assert {pin["label"] for pin in mcu["pins"]} == {"TX"}
    assert "FAKE_ARCH_PIN" not in {pin["label"] for pin in mcu["pins"]}


def test_architecture_fallback_helpers_are_fail_closed_and_compiler_uses_semantic_only():
    sg, compiler = _schematic_modules()
    diagnostics = {"omitted_architecture_connections": []}
    assert sg._connection_fallback_nets(
        {"id": "pwm", "from": "mcu", "to": "driver", "from_pin": "PWM", "to_pin": "IN"},
        0,
        {},
        {},
        diagnostics,
    ) == []
    assert sg._quantity_connection_fallback_nets() == []
    assert compiler.available_compiler_operations({}, {}) == []
    assert compiler.apply_compiler_operation({"nets": []}, {"operation": "restore_architecture_connection", "nets": [{"id": "forbidden"}]}) is False

    design = _projectable_design()
    architecture = {
        "title": "Architecture edge must stay logical",
        "components": [{"id": "mcu"}, {"id": "module"}],
        "connections": [{"id": "arch_direct", "from": "mcu", "to": "module", "from_pin": "GPIO18", "to_pin": "RX1"}],
        "electrical_design": design,
    }
    plan = compiler.compile_architecture_schematic(architecture)
    assert [net["id"] for net in plan["nets"]] == ["net:uart"]
    assert "arch_direct" not in plan["nets"][0]["source_connection_ids"]
    assert compiler.compiler_issues(plan, architecture) == []


def test_projection_of_partial_netlist_stays_visible_but_noncanonical():
    sg, compiler = _schematic_modules()
    design = _projectable_design()
    design["semantic_netlist_ready"] = False
    design["wiring_ready"] = False
    design["semantic_netlist_status"] = "netlist_partial"
    design["semantic_nets"][0]["realization_status"] = "partial"
    design["semantic_nets"][0]["endpoints"][1] = {
        "part_id": "part:module",
        "component_id": "module",
        "physical_terminal_id": "",
        "pin_name": "",
        "physical_terminal_status": "unresolved",
        "resolved": False,
    }
    design["findings"] = [{
        "code": "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT",
        "severity": "blocker",
        "subject_id": "intent:uart:target",
        "message": "Target physical endpoint unresolved.",
    }]
    architecture = {"title": "Partial", "components": [{"id": "mcu"}, {"id": "module"}], "connections": [], "electrical_design": design}
    plan = compiler.compile_architecture_schematic(architecture)

    assert plan["generation_status"] == "partial"
    assert len(plan["nets"]) == 1
    assert len(plan["nets"][0]["endpoints"]) == 1
    assert len(plan["nets"][0]["unresolved_endpoints"]) == 1
    assert any(issue["code"] == "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT" for issue in compiler.compiler_issues(plan, architecture))


def test_projection_rejects_endpoint_not_present_in_verified_terminal_catalog():
    sg, compiler = _schematic_modules()
    design = _projectable_design()
    # A forged endpoint string is not authority even when it claims a verified status.
    design["semantic_netlist_ready"] = False
    design["wiring_ready"] = False
    design["semantic_nets"][0]["realization_status"] = "partial"
    design["semantic_nets"][0]["endpoints"][0] = {
        "part_id": "part:mcu",
        "component_id": "mcu",
        "physical_terminal_id": "pt:mcu:not_in_catalog",
        "physical_pin_number": "PA9",
        "pin_name": "PA9",
        "physical_terminal_status": "document_supported",
        "resolved": True,
    }
    architecture = {
        "title": "Forged endpoint must remain unresolved",
        "components": [{"id": "mcu"}, {"id": "module"}],
        "connections": [{"id": "arch_uart", "from": "mcu", "to": "module", "from_pin": "PA9", "to_pin": "RX1"}],
        "electrical_design": design,
    }
    plan = compiler.compile_architecture_schematic(architecture)
    assert len(plan["nets"]) == 1
    assert {(ep["part_id"], ep["pin_number"]) for ep in plan["nets"][0]["endpoints"]} == {("part:module", "J1-2")}
    assert plan["nets"][0]["unresolved_endpoints"][0]["physical_terminal_id"] == "pt:mcu:not_in_catalog"
    assert any(item["code"] == "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT" for item in compiler.compiler_issues(plan, architecture))


def test_document_supported_placeholder_without_accepted_evidence_cannot_become_semantic_authority():
    source_pin = _terminal("mcu", "pt:mcu:tx", "7", "TX", direction="output", functions=["UART_TX"])
    target_pin = _terminal("module", "pt:module:rx", "J1-2", "RX", direction="input", functions=["UART_RX"])
    # A logical/normalized placeholder is not physical authority merely because
    # a previous stage labeled it document_supported. It must retain accepted
    # evidence provenance (source kind + evidence id/revision).
    target_pin["source"] = {}
    target_pin["evidence_id"] = ""
    target_pin["evidence_ids"] = []
    target_pin["traceability"]["evidence_ids"] = []

    intent = _intent(
        "uart_placeholder",
        "mcu",
        "UART_TX",
        "pt:mcu:tx",
        "module",
        "UART_RX",
        "pt:module:rx",
        protocol="UART",
    )
    revision = _revision(
        parts=[_part("mcu"), _part("module", level="prebuilt_module")],
        roles=[_role("mcu", "bare_ic"), _role("module", "prebuilt_module")],
        terminals=[source_pin, target_pin],
        intents=[intent],
    )

    result = synthesize_semantic_netlist(revision)

    assert result["semantic_netlist_ready"] is False
    assert result["semantic_netlist_status"] == "netlist_unresolved"
    assert result["semantic_nets"] == []
    assert any(
        item.get("architecture_interface_id") == "uart_placeholder"
        for item in result["semantic_netlist_drafts"]
    )
    assert any(item["code"] == "SEMANTIC_NETLIST.PENDING_DEPENDENCY" for item in result["findings"])
