from __future__ import annotations

from copy import deepcopy

from electrical_design.analysis import analyze_electrical_design
from electrical_design.findings import electrical_finding_summary, normalize_electrical_findings, normalize_revision_findings
from electrical_design.semantic_netlist import validate_semantic_netlist


def _role(component_id: str, implementation_class: str = "bare_ic") -> dict:
    return {
        "component_id": component_id,
        "implementation_class": implementation_class,
        "included_in_electrical_realization": True,
    }


def _part(component_id: str, *, resolved: bool) -> dict:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "Fixture" if resolved else "",
        "mpn": f"FX-{component_id.upper()}" if resolved else "",
        "selection_status": "document_supported" if resolved else "unresolved",
    }


def _terminal(component_id: str, index: int, *, resolved: bool = False) -> dict:
    item = {
        "id": f"term:{component_id}:{index}",
        "component_id": component_id,
        "part_id": f"part:{component_id}",
        "terminal": f"P{index}",
        "physical_pin_number": str(index) if resolved else "",
        "pin_name": f"P{index}",
        "status": "document_supported" if resolved else "unresolved",
    }
    if resolved:
        item.update({
            "source": {"kind": "manufacturer_datasheet"},
            "evidence_id": f"evidence:{component_id}",
            "evidence_ids": [f"evidence:{component_id}"],
        })
    return item


def _finding(code: str, subject_type: str, subject_id: str, *, severity: str = "blocker", **extra) -> dict:
    return {
        "code": code,
        "severity": severity,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "message": f"fixture {code} {subject_id}",
        **extra,
    }


def _unresolved_mcu_revision(pin_count: int = 30) -> dict:
    component_id = "flight_controller"
    terminals = [_terminal(component_id, index) for index in range(1, pin_count + 1)]
    net = {
        "id": "net:uart",
        "endpoints": [
            {"component_id": component_id, "part_id": f"part:{component_id}", "resolved": False},
            {"component_id": "radio", "part_id": "part:radio", "resolved": True},
        ],
    }
    findings = [
        _finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", terminal["id"])
        for terminal in terminals
    ]
    findings += [
        _finding("SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT", "semantic_net", "net:uart")
        for _ in range(8)
    ]
    findings += [
        _finding("ERC.MISSING_RETURN", "semantic_net", "net:uart", metadata={"affected_nets": ["net:uart"]})
        for _ in range(3)
    ]
    return {
        "architecture_revision_id": "arch:findings:1",
        "implementation_roles": [_role(component_id), _role("radio", "board_module")],
        "selected_parts": [_part(component_id, resolved=False), _part("radio", resolved=True)],
        "physical_terminals": terminals,
        "semantic_nets": [net],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": findings,
    }


def test_one_unresolved_mcu_is_one_blocker_root_not_pin_explosion():
    revision = _unresolved_mcu_revision(30)
    normalized = normalize_electrical_findings(revision)
    summary = electrical_finding_summary(normalized)

    assert summary["blocking_root_count"] == 1
    root = next(item for item in normalized if item.get("is_root_cause_representative") is True and item.get("classification") == "blocker")
    assert root["code"] == "PART_RESOLUTION.UNRESOLVED"
    assert root["subject_id"] == "flight_controller"

    pin_findings = [item for item in normalized if item["code"].startswith("PHYSICAL_TERMINAL.")]
    assert len(pin_findings) == 30
    assert all(item["classification"] == "pending_dependency" for item in pin_findings)
    assert all(item["dependency_root_id"] == root["root_cause_id"] for item in pin_findings)
    assert root["related_issue_count"] >= 31


def test_two_unresolved_modules_are_two_roots_regardless_of_children():
    revision = {
        "implementation_roles": [_role("mcu", "bare_ic"), _role("radio", "board_module")],
        "selected_parts": [_part("mcu", resolved=False), _part("radio", resolved=False)],
        "physical_terminals": [*[_terminal("mcu", i) for i in range(1, 21)], *[_terminal("radio", i) for i in range(1, 9)]],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [
            *[_finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", f"term:mcu:{i}") for i in range(1, 21)],
            *[_finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", f"term:radio:{i}") for i in range(1, 9)],
        ],
    }
    normalized = normalize_electrical_findings(revision)
    roots = [item for item in normalized if item.get("classification") == "blocker" and item.get("is_root_cause_representative") is True]
    assert [(item["code"], item["subject_id"]) for item in roots] == [
        ("PART_RESOLUTION.UNRESOLVED", "mcu"),
        ("PART_RESOLUTION.UNRESOLVED", "radio"),
    ]


def test_resolved_part_with_genuinely_missing_required_terminal_is_blocker():
    revision = {
        "implementation_roles": [_role("mcu")],
        "selected_parts": [_part("mcu", resolved=True)],
        "physical_terminals": [_terminal("mcu", 1, resolved=True)],
        "semantic_nets": [],
        "interface_intents": [{
            "id": "intent:uart",
            "architecture_interface_id": "uart",
            "source": {"component_id": "mcu"},
            "target": {"component_id": "peer"},
        }],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [_finding("PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT", "interface_endpoint", "uart:source")],
    }
    normalized = normalize_electrical_findings(revision)
    finding = next(item for item in normalized if item["code"] == "PHYSICAL_TERMINAL.NO_VALID_ASSIGNMENT")
    assert finding["classification"] == "blocker"
    assert finding["is_root_cause_representative"] is True
    assert electrical_finding_summary(normalized)["blocking_root_count"] == 1


def test_semantic_endpoint_integrity_finding_has_one_canonical_identity():
    revision = {
        "implementation_roles": [_role("mcu")],
        "selected_parts": [_part("mcu", resolved=True)],
        "physical_terminals": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "semantic_nets": [{
            "id": "net:signal",
            "endpoints": [{
                "component_id": "mcu",
                "part_id": "part:mcu",
                "logical_role": "GPIO",
                "physical_terminal_id": "",
                "physical_pin_number": "",
                "physical_terminal_status": "unresolved",
                "resolved": False,
            }],
        }],
        "findings": [],
    }
    validator_findings = validate_semantic_netlist(revision)
    assert len(validator_findings) == 1
    validator = validator_findings[0]
    synthesis_equivalent = {
        **validator,
        "id": "synthesis-copy",
        "subject_type": "semantic_net_endpoint",
        "message": "Synthesis detected the same physical endpoint defect.",
    }
    revision["findings"] = [synthesis_equivalent, validator]
    normalized = normalize_electrical_findings(revision)
    matches = [item for item in normalized if item["code"] == "SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT"]
    assert len(matches) == 1


def test_resolving_part_activates_dependent_terminal_check():
    revision = _unresolved_mcu_revision(1)
    revision["findings"] = [_finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", "term:flight_controller:1")]
    before = normalize_electrical_findings(revision)
    before_terminal = next(item for item in before if item["code"] == "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED")
    assert before_terminal["classification"] == "pending_dependency"

    resolved = deepcopy(revision)
    resolved["selected_parts"][0] = _part("flight_controller", resolved=True)
    after = normalize_electrical_findings(resolved)
    after_terminal = next(item for item in after if item["code"] == "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED")
    assert after_terminal["classification"] == "blocker"
    assert after_terminal["is_root_cause_representative"] is True


def _erc_ready_fixture() -> dict:
    parts = [_part("source", resolved=True), _part("load", resolved=True)]
    terminals = [
        {**_terminal("source", 1, resolved=True), "id": "term:source:vout", "pin_name": "VOUT", "recommended_operating_range": {"voltage_max": 6.0, "unit": "V"}},
        {**_terminal("load", 1, resolved=True), "id": "term:load:vcc", "pin_name": "VCC", "recommended_operating_range": {"voltage_max": 3.6, "unit": "V"}},
    ]
    # Ensure terminal IDs and endpoint identities agree with the selected parts.
    terminals[0]["part_id"] = "part:source"
    terminals[1]["part_id"] = "part:load"
    return {
        "architecture_revision_id": "arch:erc:dependency",
        "parts_ready": True,
        "terminal_wiring_ready": True,
        "terminal_resolution_status": "terminals_resolved",
        "support_ready": True,
        "support_synthesis_status": "support_resolved",
        "semantic_netlist_ready": True,
        "semantic_netlist_status": "netlist_resolved",
        "wiring_ready": True,
        "selected_parts": parts,
        "physical_terminals": terminals,
        "implementation_roles": [_role("source", "external_device"), _role("load", "board_module")],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "circuit_terminals": [],
        "semantic_nets": [{
            "id": "net:5v",
            "name": "5V",
            "net_class": "POWER",
            "signal_type": "power",
            "voltage_domain": "5V",
            "realization_status": "resolved",
            "physical_net_id": "net:5v",
            "endpoints": [
                {"component_id": "source", "part_id": "part:source", "physical_terminal_id": "term:source:vout", "physical_pin_number": "1", "pin_name": "VOUT", "physical_terminal_status": "document_supported", "resolved": True},
                {"component_id": "load", "part_id": "part:load", "physical_terminal_id": "term:load:vcc", "physical_pin_number": "1", "pin_name": "VCC", "physical_terminal_status": "document_supported", "resolved": True},
            ],
        }],
        "datasheet_facts": [],
        "calculation_records": [],
        "findings": [],
    }


def test_all_prerequisites_resolved_actual_electrical_law_failure_is_blocker():
    result = analyze_electrical_design(_erc_ready_fixture())
    overvoltage = next(item for item in result["findings"] if item["code"] == "ERC.OVERVOLTAGE")
    assert overvoltage["classification"] == "blocker"
    assert overvoltage["is_root_cause_representative"] is True
    power_gate = next(item for item in result["deterministic_gates"] if item["gate_id"] == "power_gate")
    assert power_gate["status"] == "fail"


def test_blocker_root_count_and_id_are_deterministic_across_revalidation():
    revision = _unresolved_mcu_revision(30)
    first = normalize_electrical_findings(revision)
    second_revision = deepcopy(revision)
    second_revision["findings"] = deepcopy(first)
    second = normalize_electrical_findings(second_revision)

    first_roots = [(item["root_cause_id"], item["code"], item["subject_id"]) for item in first if item.get("classification") == "blocker" and item.get("is_root_cause_representative") is True]
    second_roots = [(item["root_cause_id"], item["code"], item["subject_id"]) for item in second if item.get("classification") == "blocker" and item.get("is_root_cause_representative") is True]
    assert first_roots == second_roots
    assert electrical_finding_summary(first)["blocking_root_count"] == electrical_finding_summary(second)["blocking_root_count"] == 1


def test_downstream_gates_are_pending_not_failed_when_part_prerequisite_is_unresolved():
    design = _unresolved_mcu_revision(1)
    design.update({
        "parts_ready": False,
        "part_resolution_status": "parts_unresolved",
        "terminal_wiring_ready": False,
        "terminal_resolution_status": "terminals_unresolved",
        "support_ready": False,
        "support_synthesis_status": "support_unresolved",
        "semantic_netlist_ready": False,
        "semantic_netlist_status": "netlist_partial",
        "wiring_ready": False,
        "datasheet_facts": [],
        "calculation_records": [],
        "circuit_terminals": [],
    })
    result = analyze_electrical_design(design)
    gate_status = {item["gate_id"]: item["status"] for item in result["deterministic_gates"]}
    assert gate_status["part_resolution_gate"] == "fail"
    assert gate_status["pin_resolution_gate"] == "pending"
    assert gate_status["support_network_gate"] == "pending"
    assert gate_status["power_gate"] == "pending"
    assert gate_status["logic_gate"] == "pending"
    assert gate_status["electrical_calculation_gate"] == "pending"
    assert result["finding_summary"]["blocking_root_count"] == 1


def test_evidence_incomplete_part_is_actionable_part_root_and_downstream_is_pending():
    revision = {
        "implementation_roles": [_role("mcu")],
        "selected_parts": [_part("mcu", resolved=True)],
        "part_resolution_status": "evidence_incomplete",
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": ["mcu"],
            "evidence_incomplete_component_ids": ["mcu"],
        },
        "physical_terminals": [_terminal("mcu", 1)],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [_finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", "term:mcu:1")],
    }
    normalized = normalize_electrical_findings(revision)
    summary = electrical_finding_summary(normalized)
    assert summary["blocking_root_count"] == 1
    root = next(item for item in normalized if item["code"] == "PART_RESOLUTION.UNRESOLVED")
    assert root["classification"] == "blocker"
    assert root["repairability"] == "automatic_evidence_resolution"
    assert root["architecture_component_id"] == "mcu"
    assert root["implementation_level"] == "bare_ic"
    assert root["attempted_identity"] == "FX-MCU"
    assert root["reason_unresolved"]
    terminal = next(item for item in normalized if item["code"] == "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED")
    assert terminal["classification"] == "pending_dependency"
    assert terminal["dependency_root_id"] == root["root_cause_id"]


def test_regression_a_four_required_parts_zero_resolved_yields_four_part_roots():
    revision = {
        "implementation_roles": [_role(component_id, "board_module") for component_id in ("a", "b", "c", "d")],
        "selected_parts": [_part(component_id, resolved=False) for component_id in ("a", "b", "c", "d")],
        "part_resolution_summary": {
            "required_component_count": 4,
            "resolved_component_count": 0,
            "required_component_ids": ["a", "b", "c", "d"],
            "unresolved_component_ids": ["a", "b", "c", "d"],
        },
        "physical_terminals": [_terminal(component_id, 1) for component_id in ("a", "b", "c", "d")],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [
            _finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", f"term:{component_id}:1")
            for component_id in ("a", "b", "c", "d")
        ],
    }
    normalized = normalize_electrical_findings(revision)
    roots = [
        item for item in normalized
        if item.get("code") == "PART_RESOLUTION.UNRESOLVED"
        and item.get("classification") == "blocker"
        and item.get("is_root_cause_representative") is True
    ]
    assert [item["subject_id"] for item in roots] == ["a", "b", "c", "d"]
    assert all(item["repairability"] == "automatic_evidence_resolution" for item in roots)
    assert all(item["root_cause_id"] == f"part_resolution:part:{item['subject_id']}" for item in roots)
    assert all(item["classification"] == "pending_dependency" for item in normalized if item["code"].startswith("PHYSICAL_TERMINAL."))


def test_regression_b_one_unresolved_mcu_with_32_terminals_is_one_root_plus_32_dependencies():
    component_id = "mcu"
    revision = {
        "implementation_roles": [_role(component_id, "bare_ic")],
        "selected_parts": [_part(component_id, resolved=False)],
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": [component_id],
            "unresolved_component_ids": [component_id],
        },
        "physical_terminals": [_terminal(component_id, index) for index in range(1, 33)],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [
            _finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", f"term:{component_id}:{index}")
            for index in range(1, 33)
        ],
    }
    normalized = normalize_electrical_findings(revision)
    summary = electrical_finding_summary(normalized)
    root = next(item for item in normalized if item.get("code") == "PART_RESOLUTION.UNRESOLVED")
    terminal_dependencies = [item for item in normalized if item.get("code") == "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED"]
    assert summary["blocking_root_count"] == 1
    assert len(terminal_dependencies) == 32
    assert all(item["classification"] == "pending_dependency" for item in terminal_dependencies)
    assert all(item["dependency_root_id"] == root["root_cause_id"] for item in terminal_dependencies)
    assert root["affected_dependent_counts"]["physical_terminal_count"] == 32
    assert root["affected_dependent_counts"]["total"] == 32


def test_regression_c_part_resolution_removes_root_and_activates_terminal_checks():
    revision = {
        "implementation_roles": [_role("mcu")],
        "selected_parts": [_part("mcu", resolved=False)],
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": ["mcu"],
            "unresolved_component_ids": ["mcu"],
        },
        "physical_terminals": [_terminal("mcu", 1)],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [_finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", "term:mcu:1")],
    }
    before = normalize_electrical_findings(revision)
    assert electrical_finding_summary(before)["blocking_root_count"] == 1
    assert next(item for item in before if item["code"].startswith("PHYSICAL_TERMINAL."))["classification"] == "pending_dependency"

    resolved = deepcopy(revision)
    resolved["selected_parts"] = [_part("mcu", resolved=True)]
    resolved["part_resolution_summary"] = {
        "required_component_count": 1,
        "resolved_component_count": 1,
        "required_component_ids": ["mcu"],
        "resolved_component_ids": ["mcu"],
        "unresolved_component_ids": [],
        "evidence_incomplete_component_ids": [],
    }
    after = normalize_electrical_findings(resolved)
    assert not any(item["code"] == "PART_RESOLUTION.UNRESOLVED" for item in after)
    terminal = next(item for item in after if item["code"].startswith("PHYSICAL_TERMINAL."))
    assert terminal["classification"] == "blocker"
    assert terminal["is_root_cause_representative"] is True


def test_regression_d_resolved_part_missing_mandatory_supply_pin_is_real_terminal_blocker():
    revision = {
        "implementation_roles": [_role("mcu", "bare_ic")],
        "selected_parts": [_part("mcu", resolved=True)],
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 1,
            "required_component_ids": ["mcu"],
            "resolved_component_ids": ["mcu"],
        },
        "physical_terminals": [_terminal("mcu", 1, resolved=True)],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [_finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", "term:mcu:1")],
    }
    normalized = normalize_electrical_findings(revision)
    terminal = next(item for item in normalized if item["code"] == "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED")
    assert electrical_finding_summary(normalized)["blocking_root_count"] == 1
    assert terminal["classification"] == "blocker"
    assert terminal["is_root_cause_representative"] is True


def test_regression_e_mechanical_only_component_never_gets_part_resolution_root():
    revision = {
        "implementation_roles": [_role("frame", "mechanical_only")],
        "selected_parts": [],
        "part_resolution_summary": {
            "required_component_count": 0,
            "resolved_component_count": 0,
            "mechanical_only_ignored_count": 1,
        },
        "physical_terminals": [],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [],
    }
    normalized = normalize_electrical_findings(revision)
    assert not any(item["code"].startswith("PART_RESOLUTION.") for item in normalized)
    assert electrical_finding_summary(normalized)["blocking_root_count"] == 0


def test_regression_f_unresolved_progress_can_never_report_zero_actionable_roots():
    # Corrupt/stale serialized state: progress says nothing is resolved, while
    # selected records look resolved and no unresolved IDs survived. The causal
    # invariant must fail closed rather than showing 0 blocker roots.
    revision = {
        "implementation_roles": [_role(component_id) for component_id in ("a", "b", "c", "d")],
        "selected_parts": [_part(component_id, resolved=True) for component_id in ("a", "b", "c", "d")],
        "part_resolution_summary": {
            "required_component_count": 4,
            "resolved_component_count": 0,
            "required_component_ids": ["a", "b", "c", "d"],
        },
        "physical_terminals": [],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [],
    }
    normalized = normalize_electrical_findings(revision)
    summary = electrical_finding_summary(normalized)
    assert not (revision["part_resolution_summary"]["required_component_count"] > revision["part_resolution_summary"]["resolved_component_count"] and summary["blocking_root_count"] == 0)
    roots = [item for item in normalized if item.get("code") == "PART_RESOLUTION.UNRESOLVED" and item.get("classification") == "blocker"]
    assert len(roots) == 4
    assert {item["subject_id"] for item in roots} == {"a", "b", "c", "d"}


def test_explicit_external_evidence_wait_is_not_misreported_as_actionable_blocker():
    part = _part("mcu", resolved=True)
    part["resolution_wait_state"] = "waiting_for_external_evidence"
    revision = {
        "implementation_roles": [_role("mcu")],
        "selected_parts": [part],
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": ["mcu"],
            "evidence_incomplete_component_ids": ["mcu"],
            "waiting_for_external_evidence_component_ids": ["mcu"],
        },
        "physical_terminals": [_terminal("mcu", 1)],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [_finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", "term:mcu:1")],
    }
    normalized = normalize_electrical_findings(revision)
    summary = electrical_finding_summary(normalized)
    wait = next(item for item in normalized if item["code"] == "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE")
    terminal = next(item for item in normalized if item["code"].startswith("PHYSICAL_TERMINAL."))
    assert summary["blocking_root_count"] == 0
    assert wait["classification"] == "verification_required"
    assert terminal["classification"] == "pending_dependency"
    assert terminal["dependency_root_id"] == wait["root_cause_id"]



def test_part_resolution_roots_are_regenerated_not_carried_forward_stale():
    revision = {
        "architecture_revision_id": "arch:stale-root:1",
        "implementation_roles": [_role("camera", "prebuilt_module")],
        "selected_parts": [_part("camera", resolved=False)],
        "part_resolution_summary": {
            "required_component_count": 1,
            "schematic_ready_component_count": 0,
            "required_component_ids": ["camera"],
            "unresolved_component_ids": ["camera"],
            "schematic_evidence_incomplete_component_ids": ["camera"],
        },
        "physical_terminals": [],
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": [],
    }
    first = normalize_revision_findings(revision)
    roots = [f for f in first["findings"] if f.get("code") == "PART_RESOLUTION.UNRESOLVED"]
    assert len(roots) == 1

    resolved = deepcopy(first)
    resolved["selected_parts"] = [_part("camera", resolved=True)]
    resolved["part_resolution_summary"] = {
        "required_component_count": 1,
        "schematic_ready_component_count": 1,
        "required_component_ids": ["camera"],
        "schematic_ready_component_ids": ["camera"],
        "resolved_component_ids": ["camera"],
        "unresolved_component_ids": [],
        "schematic_evidence_incomplete_component_ids": [],
    }
    second = normalize_revision_findings(resolved)
    assert not [f for f in second["findings"] if f.get("code") == "PART_RESOLUTION.UNRESOLVED"]
    third = normalize_revision_findings(second)
    assert third["findings"] == second["findings"]


def test_stale_part_summary_cannot_resurrect_currently_schematic_ready_part_root():
    part = {
        "id": "part:camera",
        "component_id": "camera",
        "implementation_level": "prebuilt_module",
        "manufacturer": "RunCam",
        "exact_part": "RunCam Phoenix 2",
        "selection_status": "document_supported",
        "source_kind": "manufacturer",
        "manufacturer_domain_trusted": True,
        "datasheet_url": "https://runcam.example/phoenix2",
        "evidence_ids": ["evidence:camera"],
        "evidence": {"document_hash": "sha256:camera"},
        "hard_constraint_pass": True,
    }
    revision = {
        "implementation_roles": [_role("camera", "prebuilt_module")],
        "selected_parts": [part],
        # Deliberately stale summary from an earlier action.
        "part_resolution_summary": {
            "required_component_count": 1,
            "resolved_component_count": 0,
            "required_component_ids": ["camera"],
            "resolved_component_ids": [],
            "unresolved_component_ids": ["camera"],
            "evidence_incomplete_component_ids": ["camera"],
            "schematic_ready_component_count": 0,
            "schematic_ready_component_ids": [],
            "schematic_evidence_incomplete_component_ids": ["camera"],
        },
        "findings": [],
        "physical_terminals": [],
        "semantic_nets": [],
        "circuit_blocks": [],
    }
    normalized = normalize_electrical_findings(revision)
    assert not any(item.get("code") == "PART_RESOLUTION.UNRESOLVED" for item in normalized)
