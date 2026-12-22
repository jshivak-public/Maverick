from __future__ import annotations

from copy import deepcopy

from electrical_design.compatibility import review_and_repair_compatibility
from electrical_design.recovery import user_decision_requirements


def _identity(mpn: str, manufacturer: str = "Acme") -> dict:
    return {"manufacturer": manufacturer, "mpn": mpn, "orderable_variant": mpn, "exact_product": mpn}


def _part(component_id: str, mpn: str, *, part_type: str, ratings: dict | None = None,
          user_locked: bool = False, replaceable: bool = False, candidates: list[dict] | None = None) -> dict:
    return {
        "id": f"part:{component_id}",
        "component_id": component_id,
        "manufacturer": "Acme",
        "mpn": mpn,
        "exact_part": mpn,
        "selected_exact_identity": _identity(mpn),
        "candidate_identity": _identity(mpn),
        "part_type": part_type,
        "ratings": deepcopy(ratings or {}),
        "specifications": deepcopy(ratings or {}),
        "evidence_ids": [f"ev:{component_id}"],
        "evidence_records": [{
            "evidence_id": f"ev:{component_id}",
            "authority": "manufacturer",
            "verified_domain": True,
            "content_hash": "sha256:" + component_id.encode().hex().ljust(64, "0")[:64],
            "identity_binding": "exact_product",
        }],
        "user_locked_identity": user_locked,
        "maverick_replaceable_identity": replaceable,
        "compatibility_replacement_candidates": deepcopy(candidates or []),
        "part_resolution_state": "FULLY_RESOLVED",
        "proof_state": "FULLY_RESOLVED",
        "last_durable_proof_state": "FULLY_RESOLVED",
    }


def _intent(iid: str, source: str, target: str, protocol: str, *, source_role: str = "OUT", target_role: str = "IN",
            source_direction: str = "output", target_direction: str = "input", source_voltage: str = "", target_voltage: str = "") -> dict:
    return {
        "id": f"intent:{iid}",
        "architecture_interface_id": iid,
        "protocol": protocol,
        "source": {
            "component_id": source,
            "logical_role": source_role,
            "direction": source_direction,
            "voltage_domain": source_voltage,
            "physical_terminal_status": "document_supported",
            "physical_terminal_id": f"term:{source}:{source_role}",
            "physical_pin_number": "1",
            "evidence_id": f"ev:{source}",
        },
        "target": {
            "component_id": target,
            "logical_role": target_role,
            "direction": target_direction,
            "voltage_domain": target_voltage,
            "physical_terminal_status": "document_supported",
            "physical_terminal_id": f"term:{target}:{target_role}",
            "physical_pin_number": "1",
            "evidence_id": f"ev:{target}",
        },
        "metadata": {},
    }


def _revision(parts: list[dict], intents: list[dict]) -> dict:
    terminals = []
    for intent in intents:
        for endpoint in (intent["source"], intent["target"]):
            terminals.append({
                "id": endpoint["physical_terminal_id"],
                "component_id": endpoint["component_id"],
                "physical_pin_number": endpoint["physical_pin_number"],
                "pin_name": endpoint["logical_role"],
                "alternate_functions": [endpoint["logical_role"], intent["protocol"].upper()],
                "status": "document_supported",
                "evidence_id": endpoint["evidence_id"],
            })
    return {
        "architecture_revision_id": "arch:compat:1",
        "selected_parts": deepcopy(parts),
        "interface_intents": deepcopy(intents),
        "physical_terminals": terminals,
        "terminal_resolution_status": "terminals_resolved",
        "terminal_resolution_summary": {"resolved_endpoint_count": len(terminals), "unresolved_endpoint_ids": []},
        "support_obligations": [],
        "circuit_blocks": [
            {"id": "block:local", "owner_component_id": parts[0]["component_id"], "component_ids": [parts[0]["component_id"]], "architecture_interface_ids": [intents[0]["architecture_interface_id"]] if intents else []},
            {"id": "block:unrelated", "owner_component_id": "unrelated", "component_ids": ["unrelated"], "architecture_interface_ids": []},
        ],
        "circuit_components": [
            {"id": "cc:local", "circuit_block_id": "block:local"},
            {"id": "cc:unrelated", "circuit_block_id": "block:unrelated"},
        ],
        "circuit_terminals": [],
        "semantic_nets": [
            {"id": "net:local", "architecture_interface_ids": [intents[0]["architecture_interface_id"]], "endpoints": [{"component_id": parts[0]["component_id"]}, {"component_id": parts[-1]["component_id"]}] if intents else []},
            {"id": "net:unrelated", "architecture_interface_ids": [], "endpoints": [{"component_id": "unrelated"}]},
        ],
        "semantic_netlist_ready": True,
        "semantic_netlist_status": "netlist_resolved",
        "wiring_ready": True,
        "support_ready": True,
        "support_synthesis_status": "support_resolved",
        "deterministic_gates": [{"gate_id": "legacy", "status": "pass"}],
        "complete_reviewable": True,
        "erc_status": "complete_reviewable",
        "findings": [],
    }


def _codes(result: dict) -> set[str]:
    return {item["code"] for item in result["compatibility_review_summary"]["issues"]}


def test_incompatible_logic_voltage_is_deterministically_blocked() -> None:
    source = _part("mcu", "MCU-3V3", part_type="microcontroller", ratings={"logic_voltage_v": 3.3})
    target = _part("module", "MOD-1V8", part_type="module", ratings={"logic_voltage_min_v": 1.7, "logic_voltage_max_v": 1.9})
    revision = _revision([source, target], [_intent("uart", "mcu", "module", "uart", source_role="UART_TX", target_role="UART_RX", source_voltage="3.3V", target_voltage="1.8V")])

    result = review_and_repair_compatibility(revision, allow_repair=False)

    assert "COMPAT.LOGIC_LEVEL_MISMATCH" in _codes(result)
    assert result["compatibility_review_ready"] is False
    assert result["complete_reviewable"] is False


def test_max_charged_battery_voltage_above_regulator_limit_is_blocked() -> None:
    battery = _part("battery", "4S-LIPO", part_type="battery", ratings={"series_cells": 4, "chemistry": "LiPo", "nominal_voltage_v": 14.8})
    regulator = _part("reg", "REG-15V", part_type="regulator", ratings={"input_voltage_max_v": 15.0, "output_voltage_v": 5.0})
    revision = _revision([battery, regulator], [_intent("vbat", "battery", "reg", "power", source_role="VBAT", target_role="VIN")])

    result = review_and_repair_compatibility(revision, allow_repair=False)

    assert "COMPAT.BATTERY_REGULATOR_OVERVOLTAGE" in _codes(result)
    issue = next(item for item in result["compatibility_review_summary"]["issues"] if item["code"] == "COMPAT.BATTERY_REGULATOR_OVERVOLTAGE")
    assert issue["required_values"]["minimum_input_max_voltage_v"] == 16.8


def test_motor_current_above_esc_capability_is_blocked() -> None:
    esc = _part("esc", "ESC-35A", part_type="ESC", ratings={"continuous_current_a": 35.0, "input_voltage_max_v": 25.2})
    motor = _part("motor", "MOTOR-42A", part_type="brushless motor", ratings={"max_current_a": 42.0})
    revision = _revision([esc, motor], [_intent("phase", "esc", "motor", "motor", source_role="PHASE_OUT", target_role="PHASE_IN")])

    result = review_and_repair_compatibility(revision, allow_repair=False)

    assert "COMPAT.MOTOR_ESC_CURRENT" in _codes(result)
    assert result["compatibility_review_summary"]["checks"]["motor_esc"]["status"] == "fail"


def test_uart_direction_metadata_is_repaired_deterministically_and_locally() -> None:
    mcu = _part("mcu", "MCU", part_type="microcontroller", ratings={"logic_voltage_v": 3.3})
    module = _part("module", "UART-MOD", part_type="module", ratings={"logic_voltage_v": 3.3})
    revision = _revision([mcu, module], [_intent("uart", "mcu", "module", "uart", source_role="UART_TX", target_role="UART_RX", source_direction="input", target_direction="output", source_voltage="3.3V", target_voltage="3.3V")])

    result = review_and_repair_compatibility(revision, allow_repair=True, constrained_repair_budget=1)

    repairs = result["compatibility_review_summary"]["repairs_this_attempt"]
    assert len(repairs) == 1
    assert repairs[0]["repair_kind"] == "deterministic_endpoint_direction"
    intent = result["interface_intents"][0]
    assert intent["source"]["direction"] == "output"
    assert intent["target"]["direction"] == "input"
    # Only the affected semantic/circuit neighborhood is invalidated.
    assert {item["id"] for item in result["circuit_blocks"]} == {"block:unrelated"}
    assert {item["id"] for item in result["semantic_nets"]} == {"net:unrelated"}


class _ReplacementProvider:
    def __init__(self, candidate: dict):
        self.candidate = deepcopy(candidate)
        self.calls = []

    def search_compatible_candidates(self, query: str, *, component=None, constraints=None, source=None):
        self.calls.append({"query": query, "component_id": component.get("component_id") if component else ""})
        return [deepcopy(self.candidate)]


def test_maverick_selected_replaceable_component_can_be_replaced_but_must_reverify() -> None:
    battery = _part("battery", "4S-LIPO", part_type="battery", ratings={"series_cells": 4, "chemistry": "LiPo"})
    regulator = _part("reg", "REG-15V", part_type="regulator", ratings={"input_voltage_max_v": 15.0}, replaceable=True)
    candidate = {
        "manufacturer": "Acme",
        "mpn": "REG-24V",
        "exact_part": "REG-24V",
        "selected_exact_identity": _identity("REG-24V"),
        "part_type": "regulator",
        "ratings": {"input_voltage_max_v": 24.0},
        "specifications": {"input_voltage_max_v": 24.0},
        "source_confidence": 0.95,
    }
    provider = _ReplacementProvider(candidate)
    revision = _revision([battery, regulator], [_intent("vbat", "battery", "reg", "power", source_role="VBAT", target_role="VIN")])

    result = review_and_repair_compatibility(revision, provider=provider, allow_repair=True, constrained_repair_budget=1)

    selected = {item["component_id"]: item for item in result["selected_parts"]}
    assert selected["reg"]["mpn"] == "REG-24V"
    assert selected["reg"]["replacement_of_identity"] == "REG-15V"
    assert selected["reg"]["proof_state"] == "IDENTITY_SELECTED"
    assert selected["reg"]["verification_state"] == "CANDIDATE_SELECTED"
    identity_invalidation = next(item for item in selected["reg"]["resolution_invalidations"] if item.get("kind") == "selected_identity_changed")
    assert identity_invalidation["affected_dependency"] == "selected_identity"
    assert identity_invalidation["reason"]
    assert selected["reg"]["evidence_ids"] == []
    assert result["compatibility_review_status"] == "repair_pending_validation"
    assert result["compatibility_review_ready"] is False
    assert provider.calls == [{"query": "REG-15V", "component_id": "reg"}]
    repairs = result["compatibility_review_summary"]["repairs_this_attempt"]
    assert repairs[0]["old_implementation"] == "REG-15V"
    assert repairs[0]["new_implementation"] == "REG-24V"
    assert "part_resolution" in repairs[0]["validators_rerun"]
    # Unrelated artifacts survive the localized invalidation.
    assert {item["id"] for item in result["circuit_blocks"]} == {"block:unrelated"}
    assert {item["id"] for item in result["semantic_nets"]} == {"net:unrelated"}


def test_user_locked_incompatible_component_is_preserved_and_not_silently_replaced() -> None:
    battery = _part("battery", "4S-LIPO", part_type="battery", ratings={"series_cells": 4, "chemistry": "LiPo"})
    regulator = _part("reg", "REG-15V", part_type="regulator", ratings={"input_voltage_max_v": 15.0}, user_locked=True, replaceable=False)
    candidate = {
        "manufacturer": "Acme",
        "mpn": "REG-24V",
        "exact_part": "REG-24V",
        "selected_exact_identity": _identity("REG-24V"),
        "part_type": "regulator",
        "ratings": {"input_voltage_max_v": 24.0},
        "specifications": {"input_voltage_max_v": 24.0},
    }
    provider = _ReplacementProvider(candidate)
    revision = _revision([battery, regulator], [_intent("vbat", "battery", "reg", "power", source_role="VBAT", target_role="VIN")])

    result = review_and_repair_compatibility(revision, provider=provider, allow_repair=True, constrained_repair_budget=2)

    selected = {item["component_id"]: item for item in result["selected_parts"]}
    assert selected["reg"]["mpn"] == "REG-15V"
    assert provider.calls == []
    assert result["compatibility_review_summary"]["repairs_this_attempt"] == []
    issue = next(item for item in result["compatibility_review_summary"]["issues"] if item["code"] == "COMPAT.BATTERY_REGULATOR_OVERVOLTAGE")
    assert issue["user_locked_component"] is True
    assert issue["automatic_repair_permitted"] is False
    assert result["compatibility_review_ready"] is False
    assert user_decision_requirements(result) == [{
        "code": "COMPATIBILITY.USER_DECISION_REQUIRED",
        "subject_id": "vbat",
    }]
