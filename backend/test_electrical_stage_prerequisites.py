from __future__ import annotations

from copy import deepcopy

from electrical_design.analysis import analyze_electrical_design
from electrical_design.findings import electrical_finding_summary
from electrical_design.semantic_netlist import synthesize_semantic_netlist
from electrical_design.support_synthesis import synthesize_circuit_blocks


def _trace(*component_ids: str, interface_ids: list[str] | None = None) -> dict:
    return {
        "architecture_revision_id": "arch:stage-prereq:1",
        "architecture_component_ids": list(component_ids),
        "architecture_interface_ids": list(interface_ids or []),
        "requirement_ids": [],
        "evidence_ids": [f"ev:{item}" for item in component_ids],
    }


def _part(component_id: str, *, resolved: bool, implementation_level: str) -> dict:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "Fixture Devices" if resolved else "",
        "mpn": f"FX-{component_id.upper()}" if resolved else "",
        "exact_part": f"FX-{component_id.upper()}" if resolved else "",
        "part_type": "microcontroller" if component_id == "mcu" else "external device",
        "implementation_level": implementation_level,
        "selection_status": "document_supported" if resolved else "unresolved",
        "datasheet_url": f"https://fixture.invalid/{component_id}.pdf" if resolved else "",
        "evidence_ids": [f"ev:{component_id}"] if resolved else [],
        "hard_constraint_pass": True if resolved else None,
        "traceability": _trace(component_id),
    }


def _role(component_id: str, implementation_class: str) -> dict:
    return {
        "id": f"role:{component_id}",
        "component_id": component_id,
        "implementation_class": implementation_class,
        "included_in_electrical_realization": True,
        "requires_internal_circuit_synthesis": implementation_class == "bare_ic",
        "expose_external_terminals_only": implementation_class != "bare_ic",
        "traceability": _trace(component_id),
    }


def _terminal(component_id: str, terminal_id: str, pin: str, name: str, *, electrical_type: str, vmax: float | None = None) -> dict:
    item = {
        "id": terminal_id,
        "component_id": component_id,
        "part_id": f"part:{component_id}",
        "terminal": name,
        "physical_pin_number": pin,
        "pin_name": name,
        "alternate_functions": [name],
        "logical_roles": [name],
        "electrical_type": electrical_type,
        "direction": "bidirectional",
        "status": "document_supported",
        "source": {"kind": "manufacturer_datasheet"},
        "evidence_id": f"ev:{component_id}",
        "evidence_ids": [f"ev:{component_id}"],
        "confidence": 1.0,
        "traceability": _trace(component_id),
        "recommended_operating_range": {},
    }
    if vmax is not None:
        item["recommended_operating_range"] = {"voltage_max": vmax, "unit": "V"}
    return item


def _endpoint(component_id: str, role: str, terminal_id: str = "", *, voltage: str = "", direction: str = "bidirectional") -> dict:
    return {
        "component_id": component_id,
        "logical_role": role,
        "protocol": "POWER",
        "direction": direction,
        "voltage_domain": voltage,
        "physical_terminal_id": terminal_id,
        "physical_terminal_status": "document_supported" if terminal_id else "unresolved",
        "evidence_id": f"ev:{component_id}" if terminal_id else "",
        "confidence": 1.0 if terminal_id else 0.0,
    }


def _intent(interface_id: str, source: dict, target: dict) -> dict:
    return {
        "id": f"intent:{interface_id}",
        "architecture_interface_id": interface_id,
        "protocol": "POWER",
        "source": source,
        "target": target,
        "requirement_ids": [],
        "evidence_ids": [],
        "traceability": _trace(source["component_id"], target["component_id"], interface_ids=[interface_id]),
    }


def _fact(component_id: str, key: str, value, unit: str = "") -> dict:
    return {
        "id": f"fact:{component_id}:{key}",
        "component_id": component_id,
        "fact_key": key,
        "value": value,
        "unit": unit,
        "status": "document_supported",
        "evidence_id": f"ev:{component_id}",
        "source_authority": "datasheet_requirement",
        "traceability": _trace(component_id),
    }


def _base(*, mcu_resolved: bool, pins_resolved: bool, integrated_decoupling: bool | None = None, rail_voltage: str = "5V") -> tuple[dict, list[dict]]:
    source_part = _part("source", resolved=True, implementation_level="external_device")
    mcu_part = _part("mcu", resolved=mcu_resolved, implementation_level="bare_ic")
    source_vout = _terminal("source", "term:source:vout", "1", "VOUT", electrical_type="power_out", vmax=6.0)
    source_gnd = _terminal("source", "term:source:gnd", "2", "GND", electrical_type="ground")
    terminals = [source_vout, source_gnd]
    if pins_resolved:
        terminals += [
            _terminal("mcu", "term:mcu:vdd", "24", "VDD", electrical_type="power_in", vmax=3.6),
            _terminal("mcu", "term:mcu:gnd", "23", "VSS", electrical_type="ground"),
        ]

    intents = [
        _intent(
            "rail",
            _endpoint("source", "VOUT", "term:source:vout", voltage=rail_voltage, direction="output"),
            _endpoint("mcu", "VDD", "term:mcu:vdd" if pins_resolved else "", voltage=rail_voltage, direction="input"),
        ),
        _intent(
            "return",
            _endpoint("source", "GND", "term:source:gnd", direction="bidirectional"),
            _endpoint("mcu", "GND", "term:mcu:gnd" if pins_resolved else "", direction="bidirectional"),
        ),
    ]
    findings = []
    if not pins_resolved:
        findings.append({
            "id": "finding:terminal-catalog:mcu",
            "code": "PHYSICAL_TERMINAL.CATALOG_EVIDENCE_REQUIRED",
            "severity": "verification",
            "subject_type": "component",
            "subject_id": "mcu",
            "message": "fixture terminal catalog wait",
            "traceability": _trace("mcu"),
        })

    facts = [
        _fact("source", "source_continuous_current_capacity", 2.0, "A"),
        _fact("mcu", "current_draw", 0.2, "A"),
    ]
    if integrated_decoupling is not None:
        facts.append(_fact("mcu", "integrated_decoupling", integrated_decoupling))

    revision = {
        "schema_version": "1.0",
        "architecture_revision_id": "arch:stage-prereq:1",
        "selected_parts": [source_part, mcu_part],
        "implementation_roles": [_role("source", "external_device"), _role("mcu", "bare_ic")],
        "physical_terminals": terminals,
        "interface_intents": intents,
        "electrical_requirements": [],
        "datasheet_facts": facts,
        "circuit_blocks": [],
        "circuit_components": [],
        "circuit_terminals": [],
        "calculation_records": [],
        "semantic_nets": [],
        "findings": findings,
        "parts_ready": mcu_resolved,
        "part_resolution_status": "parts_resolved" if mcu_resolved else "parts_unresolved",
        "terminal_wiring_ready": pins_resolved and mcu_resolved,
        "terminal_resolution_status": "terminals_resolved" if pins_resolved and mcu_resolved else "terminals_unresolved",
        "wiring_ready": pins_resolved and mcu_resolved,
        "support_ready": False,
        "support_synthesis_status": "support_unresolved",
        "support_netlist_ready": False,
        "semantic_netlist_ready": False,
        "semantic_netlist_status": "netlist_unresolved",
    }
    components = [
        {"id": "source", "name": "Bench Source", "type": "external_device", "implementation_class": "external_device"},
        {"id": "mcu", "name": "Fixture STM32 Microcontroller", "type": "microcontroller", "implementation_class": "bare_ic"},
    ]
    return revision, components


def _advance(revision: dict, components: list[dict]) -> dict:
    support = synthesize_circuit_blocks(revision, components=components)
    semantic = synthesize_semantic_netlist(support, components=components)
    return analyze_electrical_design(semantic)


def _gates(result: dict) -> dict[str, str]:
    return {item["gate_id"]: item["status"] for item in result["deterministic_gates"]}


def test_unresolved_mcu_downstream_stages_are_pending_not_failures():
    revision, components = _base(mcu_resolved=False, pins_resolved=False)
    result = _advance(revision, components)
    summary = electrical_finding_summary(result["findings"])

    assert summary["blocking_root_count"] == 1
    assert next(item for item in result["findings"] if item.get("is_root_cause_representative"))["code"] == "PART_RESOLUTION.UNRESOLVED"
    assert result["support_synthesis_status"] == "support_pending_dependency"
    assert result["support_synthesis_summary"]["pending_dependency_count"] >= 1
    assert result["support_synthesis_summary"]["declared_prerequisites"] == ["selected_part", "physical_terminal_catalog"]
    assert result["semantic_nets"] == []
    assert result["semantic_netlist_drafts"]
    assert result["semantic_netlist_summary"]["declared_prerequisites"] == ["selected_part", "physical_endpoints", "support_synthesis"]
    assert result["electrical_analysis_summary"]["declared_prerequisites"] == ["semantic_netlist"]
    assert all(item["status"] == "pending" for item in result["erc_rule_results"] if item["applicable"])
    gates = _gates(result)
    assert gates["part_resolution_gate"] == "fail"
    assert gates["pin_resolution_gate"] == "pending"
    assert gates["support_network_gate"] == "pending"
    assert gates["power_gate"] == "pending"
    assert not any(item["code"].startswith("ERC.") and item.get("classification") == "blocker" for item in result["findings"])


def test_resolved_part_activates_pin_stage_while_support_and_erc_remain_pending():
    revision, components = _base(mcu_resolved=True, pins_resolved=False)
    result = _advance(revision, components)
    gates = _gates(result)

    assert gates["part_resolution_gate"] == "pass"
    assert gates["pin_resolution_gate"] == "verification_required"
    assert gates["support_network_gate"] == "pending"
    assert gates["power_gate"] == "pending"
    assert result["support_synthesis_status"] == "support_pending_dependency"
    assert result["semantic_nets"] == []


def test_resolved_pins_with_no_required_support_advance_to_physical_netlist():
    revision, components = _base(mcu_resolved=True, pins_resolved=True, integrated_decoupling=None)
    result = _advance(revision, components)

    # The current synthesis policy does not invent a decoupling obligation when
    # the selected fixture carries no such requirement. With terminals resolved,
    # the physical power/return nets therefore advance and the real 5 V -> 3.6 V
    # electrical incompatibility is exposed by ERC instead of hidden as support
    # provisioning noise. Provisional-support deadlock is covered separately by
    # the I2C pull-up disposition regression.
    assert result["support_synthesis_status"] == "support_resolved"
    assert result["semantic_netlist_status"] == "netlist_resolved"
    assert len(result["semantic_nets"]) == 2
    assert _gates(result)["support_network_gate"] == "pass"
    assert _gates(result)["power_gate"] == "fail"
    assert any(item["code"] == "ERC.OVERVOLTAGE" and item.get("classification") == "blocker" for item in result["findings"])


def test_support_complete_compiles_physical_nets_then_overvoltage_is_real_blocker():
    revision, components = _base(mcu_resolved=True, pins_resolved=True, integrated_decoupling=True, rail_voltage="5V")
    result = _advance(revision, components)

    assert result["support_ready"] is True
    assert result["semantic_netlist_ready"] is True
    assert len(result["semantic_nets"]) == 2
    assert all(item["realization_status"] == "resolved" and item["physical_net_id"] for item in result["semantic_nets"])
    assert any(item["code"] == "ERC.OVERVOLTAGE" and item.get("classification") == "blocker" for item in result["findings"])
    assert _gates(result)["power_gate"] == "fail"


def test_corrected_voltage_passes_same_active_erc_rule():
    revision, components = _base(mcu_resolved=True, pins_resolved=True, integrated_decoupling=True, rail_voltage="3.3V")
    result = _advance(revision, components)

    assert result["semantic_netlist_ready"] is True
    assert not any(item["code"] == "ERC.OVERVOLTAGE" for item in result["findings"])
    assert _gates(result)["power_gate"] == "pass"
    voltage_rule = next(item for item in result["erc_rule_results"] if item["rule_family"] == "net_voltage")
    assert voltage_rule["status"] == "pass"
    assert voltage_rule["executed"] is True


def test_missing_authoritative_current_capacity_is_verification_not_failure():
    revision, components = _base(mcu_resolved=True, pins_resolved=True, integrated_decoupling=True, rail_voltage="3.3V")
    revision["datasheet_facts"] = [
        item for item in revision["datasheet_facts"]
        if item.get("fact_key") != "source_continuous_current_capacity"
    ]
    result = _advance(revision, components)

    finding = next(item for item in result["findings"] if item.get("code") == "ERC.SOURCE_CURRENT_CAPACITY_UNKNOWN")
    assert finding.get("classification") == "verification_required"
    assert _gates(result)["power_gate"] == "verification_required"
    assert not any(item.get("code") == "ERC.SOURCE_CURRENT_CAPACITY_UNKNOWN" and item.get("classification") == "blocker" for item in result["findings"])


def test_one_unresolved_part_cannot_spawn_downstream_blocker_explosion():
    revision, components = _base(mcu_resolved=False, pins_resolved=False)
    revision["findings"].extend({
        "id": f"finding:pin:{index}",
        "code": "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED",
        "severity": "blocker",
        "subject_type": "component",
        "subject_id": "mcu",
        "message": f"fixture downstream pin {index}",
        "traceability": _trace("mcu"),
    } for index in range(30))
    result = _advance(revision, components)
    summary = electrical_finding_summary(result["findings"])

    assert summary["blocking_root_count"] == 1
    assert summary["pending_dependency_count"] >= 1
    root = next(item for item in result["findings"] if item.get("severity") == "blocker")
    assert int(root.get("related_issue_count") or 0) >= 1
    assert not any(item["code"].startswith("ERC.") and item.get("classification") == "blocker" for item in result["findings"])
