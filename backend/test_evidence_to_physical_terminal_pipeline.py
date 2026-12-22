from __future__ import annotations

from copy import deepcopy

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.implementation_proof import build_implementation_proof
from electrical_design.terminal_cache import NormalizedPhysicalTerminalCache
from electrical_design.terminal_resolution import resolve_revision_terminals


ARCH = "arch:terminal-hydration"


def _trace(component_id: str) -> dict:
    return {
        "architecture_revision_id": ARCH,
        "architecture_component_ids": [component_id],
        "architecture_interface_ids": [],
        "requirement_ids": [],
        "evidence_ids": ["evidence:official"],
    }


def _selected(component_id: str, level: str, identity: str) -> dict:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "Example Manufacturer",
        "mpn": identity,
        "exact_part": identity,
        "implementation_level": level,
        "module_classification": level,
        "selection_status": "document_supported",
        "evidence_revision": "rev:identity",
        "evidence_ids": ["evidence:identity"],
        "hard_constraint_pass": True,
        "traceability": _trace(component_id),
    }


def _cached_identity_record(selected: dict, evidence: dict | None = None) -> dict:
    return {
        **deepcopy(selected),
        "documentation": {
            "manufacturer": selected["manufacturer"],
            "mpn": selected["mpn"],
            "datasheet_url": "https://manufacturer.example/product-manual.pdf",
            "manufacturer_product_url": "https://manufacturer.example/product",
        },
        "evidence": {
            "document_hash": "rev:identity",
            "source_references": [{
                "document": "Official product documentation",
                "url": "https://manufacturer.example/product-manual.pdf",
                "page": 1,
            }],
            "electrical_ratings": {"voltage_min": 3.0, "voltage_max": 3.6},
            **deepcopy(evidence or {}),
        },
    }


def _endpoint(component_id: str, role: str, direction: str, *, protocol: str = "", physical_terminal=None, **extra) -> dict:
    return {
        "component_id": component_id,
        "logical_role": role,
        "protocol": protocol,
        "direction": direction,
        "physical_terminal": physical_terminal,
        "physical_terminal_status": "proposed" if physical_terminal else "unresolved",
        **extra,
    }


def _intent(intent_id: str, source: dict, target: dict, protocol: str = "") -> dict:
    return {
        "id": f"intent:{intent_id}",
        "architecture_interface_id": intent_id,
        "protocol": protocol,
        "source": source,
        "target": target,
        "traceability": {
            "architecture_revision_id": ARCH,
            "architecture_component_ids": [source["component_id"], target["component_id"]],
            "architecture_interface_ids": [intent_id],
            "requirement_ids": [],
            "evidence_ids": [],
        },
    }


def _revision(parts: list[dict], intents: list[dict] | None = None, findings: list[dict] | None = None) -> dict:
    return {
        "architecture_revision_id": ARCH,
        "selected_parts": deepcopy(parts),
        "implementation_roles": [{
            "component_id": part["component_id"],
            "implementation_class": part["implementation_level"],
            "included_in_electrical_realization": True,
        } for part in parts],
        "interface_intents": deepcopy(intents or []),
        "electrical_requirements": [],
        "findings": deepcopy(findings or []),
        "parts_ready": True,
        "wiring_ready": False,
    }


class TargetedTerminalProvider:
    def __init__(self, evidence_by_component: dict[str, dict]):
        self.evidence_by_component = deepcopy(evidence_by_component)
        self.targeted_calls: list[dict] = []
        self.progress_events: list[dict] = []
        self.broad_calls = 0

    def _emit(self, stage, message, **metadata):
        self.progress_events.append({"stage": stage, "message": message, **metadata})

    def resolve_terminal_evidence(self, candidate, *, force=False, required_fields=None, unresolved_surfaces=None):
        self.targeted_calls.append({
            "component_id": candidate.get("component_id"),
            "required_fields": list(required_fields or []),
            "unresolved_surfaces": list(unresolved_surfaces or []),
            "force": force,
        })
        result = deepcopy(dict(candidate))
        merged = deepcopy(result.get("evidence") or {})
        merged.update(deepcopy(self.evidence_by_component.get(candidate.get("component_id"), {})))
        result["evidence"] = merged
        result["evidence_revision"] = str(merged.get("document_hash") or result.get("evidence_revision") or "rev:terminal")
        return result

    def resolve_evidence(self, candidate, *, force=False):
        self.broad_calls += 1
        raise AssertionError("terminal hydration must not reopen broad part resolution")


def _run(tmp_path, parts: list[dict], provider: TargetedTerminalProvider, *, intents=None, cached=None, findings=None):
    part_cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    for record in cached or [_cached_identity_record(part) for part in parts]:
        part_cache.put(record)
    return resolve_revision_terminals(
        _revision(parts, intents, findings),
        components=[{"id": part["component_id"]} for part in parts],
        part_cache=part_cache,
        terminal_cache=NormalizedPhysicalTerminalCache(tmp_path / "terminals"),
        evidence_provider=provider,
        allow_provider_resolution=True,
    )


def test_resolved_bare_mcu_hydrates_package_pins_from_targeted_evidence(tmp_path):
    mcu = _selected("mcu", "bare_ic", "MCU-64")
    provider = TargetedTerminalProvider({"mcu": {
        "package_pins": [
            {"package_pin_number": "42", "pin_name": "PA9", "alternate_functions": ["USART1_TX"], "direction": "output", "page": 12},
            {"package_pin_number": "43", "pin_name": "PA10", "alternate_functions": ["USART1_RX"], "direction": "input", "page": 12},
        ],
    }})
    result = _run(tmp_path, [mcu], provider)
    assert {item["pin_name"] for item in result["physical_terminals"]} == {"PA9", "PA10"}
    assert all(item["accessibility"] == "package_pin" for item in result["physical_terminals"])
    assert provider.targeted_calls[0]["required_fields"] == ["package_pins"]
    assert provider.broad_calls == 0


def test_resolved_development_board_hydrates_headers_and_excludes_internal_mcu_pins(tmp_path):
    board = _selected("board", "board_module", "DEV-BOARD-X")
    provider = TargetedTerminalProvider({"board": {
        "external_connectors": [{
            "connector_id": "J1",
            "pins": [
                {"pin_number": "1", "pin_name": "TX", "alternate_functions": ["UART_TX"], "direction": "output"},
                {"pin_number": "2", "pin_name": "RX", "alternate_functions": ["UART_RX"], "direction": "input"},
            ],
        }],
        "pinout": [
            {"pin_number": "42", "pin_name": "PA9", "alternate_functions": ["USART1_TX"]},
            {"pin_number": "43", "pin_name": "PA10", "alternate_functions": ["USART1_RX"]},
        ],
    }})
    result = _run(tmp_path, [board], provider)
    assert {item["pin_name"] for item in result["physical_terminals"]} == {"TX", "RX"}
    assert all(item["connector_id"] == "J1" for item in result["physical_terminals"])
    assert not {"PA9", "PA10"} & {item["pin_name"] for item in result["physical_terminals"]}
    assert provider.broad_calls == 0


def test_resolved_sensor_module_hydrates_external_pads_only(tmp_path):
    sensor = _selected("sensor", "prebuilt_module", "SENSOR-MODULE-X")
    provider = TargetedTerminalProvider({"sensor": {
        "external_pads": [
            {"pad_number": "1", "pin_name": "VCC", "electrical_type": "power_in"},
            {"pad_number": "2", "pin_name": "SDA", "alternate_functions": ["I2C_SDA"], "direction": "bidirectional"},
            {"pad_number": "3", "pin_name": "SCL", "alternate_functions": ["I2C_SCL"], "direction": "bidirectional"},
        ],
        "pinout": [{"pin_number": "9", "pin_name": "INTERNAL_INT"}],
    }})
    result = _run(tmp_path, [sensor], provider)
    assert {item["pin_name"] for item in result["physical_terminals"]} == {"VCC", "SDA", "SCL"}
    assert all(item["accessibility"] == "external" for item in result["physical_terminals"])
    assert "INTERNAL_INT" not in {item["pin_name"] for item in result["physical_terminals"]}


def test_exact_resolved_module_missing_connector_documentation_is_terminal_root(tmp_path):
    board = _selected("board", "board_module", "BOARD-WITHOUT-PINOUT")
    identity_record = _cached_identity_record(board)
    identity_record["manufacturer_domain_trusted"] = True
    # Exact product/document evidence is allowed to finish PART_EVIDENCE even
    # when connector facts are absent; PHYSICAL_TERMINALS owns that gate.
    assert build_implementation_proof(identity_record)["complete"] is True
    provider = TargetedTerminalProvider({"board": {}})
    result = _run(tmp_path, [board], provider, cached=[identity_record])
    roots = [
        item for item in result["findings"]
        if item.get("code") == "PHYSICAL_TERMINAL.UNRESOLVED"
        and item.get("classification", item.get("severity")) == "blocker"
    ]
    assert len(roots) == 1
    assert roots[0]["subject_id"] == "board"
    assert result["terminal_resolution_status"] == "terminals_unresolved"
    assert result["terminal_resolution_summary"]["physical_terminal_count"] == 0
    assert result["terminal_resolution_attempt"]["provider_attempts"][0]["operation"] == "resolve_terminal_evidence"
    assert provider.broad_calls == 0


def test_architecture_gpio_label_not_in_evidence_is_never_fabricated(tmp_path):
    board = _selected("board", "board_module", "GPIO-BOARD")
    sink = _selected("sink", "prebuilt_module", "GPIO-SINK")
    cached = [
        _cached_identity_record(board, {"external_pads": [
            {"pad_number": "17", "pin_name": "GPIO17", "alternate_functions": ["GPIO"], "direction": "bidirectional"},
        ]}),
        _cached_identity_record(sink, {"external_pads": [
            {"pad_number": "1", "pin_name": "IN", "alternate_functions": ["GPIO"], "direction": "input"},
        ]}),
    ]
    provider = TargetedTerminalProvider({})
    intents = [_intent(
        "gpio",
        _endpoint("board", "GPIO", "output", physical_terminal="GPIO18"),
        _endpoint("sink", "GPIO", "input"),
        "GPIO",
    )]
    result = _run(tmp_path, [board, sink], provider, intents=intents, cached=cached)
    assert "GPIO18" not in {
        str(item.get("pin_name") or item.get("physical_pin_number") or item.get("pad_number"))
        for item in result["physical_terminals"]
    }
    assert result["interface_intents"][0]["source"].get("physical_terminal") != "GPIO18"


def test_multiple_uart_pins_allocate_deterministically_with_peripheral_constraint(tmp_path):
    mcu = _selected("mcu", "bare_ic", "MCU-UART")
    sink = _selected("sink", "prebuilt_module", "UART-SINK")
    cached = [
        _cached_identity_record(mcu, {"package_pins": [
            {"package_pin_number": "10", "pin_name": "PA9", "alternate_functions": ["USART1_TX"], "direction": "output"},
            {"package_pin_number": "20", "pin_name": "PA2", "alternate_functions": ["USART2_TX"], "direction": "output"},
        ]}),
        _cached_identity_record(sink, {"external_pads": [
            {"pad_number": "1", "pin_name": "RX", "alternate_functions": ["UART_RX"], "direction": "input"},
        ]}),
    ]
    provider = TargetedTerminalProvider({})
    intents = [_intent(
        "uart",
        _endpoint("mcu", "UART_TX", "output", protocol="UART", peripheral_instance="USART2"),
        _endpoint("sink", "UART_RX", "input", protocol="UART"),
        "UART",
    )]
    result = _run(tmp_path, [mcu, sink], provider, intents=intents, cached=cached)
    source = result["interface_intents"][0]["source"]
    assert source["physical_terminal"] == "20"
    assert source["physical_terminal_status"] == "deterministically_verified"
    assert not any(item.get("code") == "PHYSICAL_TERMINAL.DESIGN_DECISION_REQUIRED" for item in result["findings"])


def test_duplicate_exclusive_terminal_allocation_is_blocker(tmp_path):
    board = _selected("board", "board_module", "PWM-BOARD")
    sink_a = _selected("sink_a", "prebuilt_module", "SINK-A")
    sink_b = _selected("sink_b", "prebuilt_module", "SINK-B")
    cached = [
        _cached_identity_record(board, {"external_pads": [
            {"pad_number": "4", "pin_name": "PWM", "alternate_functions": ["PWM"], "direction": "output", "exclusive": True},
        ]}),
        _cached_identity_record(sink_a, {"external_pads": [{"pad_number": "1", "pin_name": "PWM", "alternate_functions": ["PWM"], "direction": "input"}]}),
        _cached_identity_record(sink_b, {"external_pads": [{"pad_number": "1", "pin_name": "PWM", "alternate_functions": ["PWM"], "direction": "input"}]}),
    ]
    provider = TargetedTerminalProvider({})
    intents = [
        _intent("a", _endpoint("board", "PWM", "output"), _endpoint("sink_a", "PWM", "input"), "PWM"),
        _intent("b", _endpoint("board", "PWM", "output"), _endpoint("sink_b", "PWM", "input"), "PWM"),
    ]
    result = _run(tmp_path, [board, sink_a, sink_b], provider, intents=intents, cached=cached)
    blockers = [item for item in result["findings"] if item.get("code") == "PHYSICAL_TERMINAL.DUPLICATE_OWNERSHIP"]
    assert len(blockers) == 1
    assert blockers[0].get("classification", blockers[0].get("severity")) == "blocker"
    assert result["wiring_ready"] is False


def test_unresolved_part_keeps_terminal_failure_as_pending_dependency(tmp_path):
    board = _selected("board", "board_module", "UNRESOLVED-BOARD")
    board["selection_status"] = "unresolved"
    part_root_id = "part_resolution:part:board"
    part_root = {
        "id": "finding:part-board",
        "code": "PART_RESOLUTION.UNRESOLVED",
        "severity": "blocker",
        "classification": "blocker",
        "subject_type": "component",
        "subject_id": "board",
        "root_cause_id": part_root_id,
        "is_root_cause_representative": True,
    }
    provider = TargetedTerminalProvider({"board": {}})
    result = _run(tmp_path, [board], provider, findings=[part_root])
    terminal = next(item for item in result["findings"] if item.get("code") == "PHYSICAL_TERMINAL.UNRESOLVED")
    assert terminal["classification"] == "pending_dependency"
    assert terminal["dependency_root_id"] == part_root_id


def test_terminal_resolution_emits_incremental_catalog_and_endpoint_progress(tmp_path):
    left = _selected("left", "prebuilt_module", "LEFT-X")
    right = _selected("right", "prebuilt_module", "RIGHT-X")
    provider = TargetedTerminalProvider({
        "left": {"external_pads": [{"pad_number": "1", "pin_name": "TX", "alternate_functions": ["UART_TX"], "direction": "output"}]},
        "right": {"external_pads": [{"pad_number": "1", "pin_name": "RX", "alternate_functions": ["UART_RX"], "direction": "input"}]},
    })
    intent = _intent(
        "uart",
        _endpoint("left", "UART_TX", "output", protocol="UART"),
        _endpoint("right", "UART_RX", "input", protocol="UART"),
        protocol="UART",
    )
    result = _run(tmp_path, [left, right], provider, intents=[intent])

    messages = [event["message"] for event in provider.progress_events]
    assert any("catalog hydrated" in message for message in messages)
    assert any("endpoints resolved" in message for message in messages)
    assert any("checkpoint committed" in message for message in messages)
    summary = result["terminal_resolution_summary"]
    assert summary["required_endpoint_count"] == 2
    assert summary["processed_endpoint_count"] == 2
    assert summary["resolved_endpoint_count"] == 2
