"""Deterministic implementation compatibility review and localized repair.

This stage sits between concrete implementation selection and canonical schematic
release.  It intentionally consumes only already-selected/evidenced engineering
facts; it never upgrades discovery snippets or inferred prose into authority.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any, Mapping, MutableMapping, Sequence

from .part_state import reconcile_part_resolution_state


def _text(value: Any) -> str:
    return str(value or "").strip()


def _token(value: Any) -> str:
    return _text(value).lower().replace("-", "_").replace(" ", "_")


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _stable_id(*parts: Any) -> str:
    raw = "|".join(_text(part) for part in parts)
    return "compat:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _stable_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = _text(value)
    if not text:
        return None
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text.replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _first_float(source: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = _float(source.get(key))
        if value is not None:
            return value
    return None


def _first_text(source: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = _text(source.get(key))
        if value:
            return value
    return ""


def _unique(values: Sequence[Any]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        text = _text(value)
        if text and text not in seen:
            seen.add(text)
            output.append(text)
    return output


def _part_facts(part: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten only explicit selected-part facts for deterministic comparison."""
    facts: dict[str, Any] = {}
    for key in (
        "selection_constraints", "specifications", "ratings", "interface_contract",
        "connector_contract",
    ):
        facts.update(_mapping(part.get(key)))
    evidence = _mapping(part.get("evidence"))
    for key in ("ratings", "key_ratings", "specifications", "electrical_characteristics"):
        facts.update(_mapping(evidence.get(key)))
    # Preserve a few exact top-level normalized fields where they are already
    # durable part-resolution output.
    for key in ("package", "part_type", "implementation_level", "module_classification"):
        if part.get(key) not in (None, ""):
            facts.setdefault(key, part.get(key))
    return facts


def _battery_max_voltage(part: Mapping[str, Any]) -> float | None:
    facts = _part_facts(part)
    explicit = _first_float(
        facts,
        "max_charged_voltage_v", "maximum_charged_voltage_v", "battery_max_voltage_v",
        "maximum_voltage_v", "max_voltage_v", "supply_voltage_max_v",
    )
    if explicit is not None:
        return explicit
    cells = _first_float(facts, "series_cells", "cell_count", "cells", "series_cell_count")
    chemistry = _token(_first_text(facts, "chemistry", "battery_chemistry", "cell_chemistry"))
    if cells is None:
        text = " ".join((_text(part.get("exact_part")), _text(part.get("display_description")))).lower()
        match = re.search(r"\b(\d+)\s*s\b", text)
        if match:
            cells = float(match.group(1))
    if cells is None:
        return None
    if chemistry in {"lipo", "li_po", "lithium_polymer", "li_ion", "liion", "lithium_ion", ""}:
        # Only use this chemistry default when the selected product is explicitly
        # battery-like; never infer voltage from an arbitrary "4S" token.
        text = " ".join((_text(part.get("part_type")), _text(part.get("exact_part")), _text(part.get("display_description")))).lower()
        if "batter" in text or "lipo" in text or "li-ion" in text or "liion" in text or chemistry:
            return cells * 4.2
    if chemistry in {"lifepo4", "life_po4", "lithium_iron_phosphate"}:
        return cells * 3.65
    return None


def _component_kind(part: Mapping[str, Any]) -> str:
    text = " ".join(
        _text(part.get(key))
        for key in ("part_type", "module_classification", "implementation_level", "exact_part", "display_description")
    ).lower()
    if any(token in text for token in ("battery", "lipo", "li-ion", "liion")):
        return "battery"
    if "regulator" in text or "buck" in text or "boost" in text or "ldo" in text or "bec" in text:
        return "regulator"
    if "esc" in text or "electronic speed" in text:
        return "esc"
    if "motor" in text or "brushless" in text:
        return "motor"
    if "mcu" in text or "microcontroller" in text or "stm32" in text or "esp32" in text:
        return "mcu"
    return ""


def _endpoint_voltage(endpoint: Mapping[str, Any], part: Mapping[str, Any]) -> tuple[float | None, float | None, float | None]:
    domain = _float(endpoint.get("voltage_domain"))
    facts = _part_facts(part)
    nominal = domain if domain is not None else _first_float(facts, "logic_voltage_v", "io_voltage_v", "nominal_logic_voltage_v")
    low = _first_float(facts, "logic_voltage_min_v", "io_voltage_min_v", "input_logic_voltage_min_v")
    high = _first_float(facts, "logic_voltage_max_v", "io_voltage_max_v", "input_logic_voltage_max_v", "absolute_max_logic_voltage_v")
    return nominal, low, high


def _endpoint_terminal(revision: Mapping[str, Any], endpoint: Mapping[str, Any]) -> dict[str, Any]:
    terminal_id = _text(endpoint.get("physical_terminal_id"))
    pin_number = _text(endpoint.get("physical_pin_number") or endpoint.get("pad_number"))
    component_id = _text(endpoint.get("component_id"))
    for item in _list(revision.get("physical_terminals")):
        if not isinstance(item, Mapping):
            continue
        if terminal_id and _text(item.get("id")) == terminal_id:
            return dict(item)
        if component_id and _text(item.get("component_id")) == component_id and pin_number and pin_number in {
            _text(item.get("physical_pin_number")), _text(item.get("pin_number")), _text(item.get("pad_number")), _text(item.get("terminal")),
        }:
            return dict(item)
    return {}


def compatibility_input_signature(revision: Mapping[str, Any]) -> str:
    """Signature only inputs that can change compatibility conclusions."""
    payload = {
        "selected_parts": [
            {
                "component_id": item.get("component_id"),
                "selected_exact_identity": item.get("selected_exact_identity"),
                "manufacturer": item.get("manufacturer"),
                "mpn": item.get("mpn"),
                "exact_part": item.get("exact_part"),
                "selection_constraints": item.get("selection_constraints"),
                "specifications": item.get("specifications"),
                "ratings": item.get("ratings"),
                "interface_contract": item.get("interface_contract"),
                "connector_contract": item.get("connector_contract"),
                "user_locked_identity": item.get("user_locked_identity"),
                "maverick_replaceable_identity": item.get("maverick_replaceable_identity"),
            }
            for item in _list(revision.get("selected_parts")) if isinstance(item, Mapping)
        ],
        "interface_intents": _list(revision.get("interface_intents")),
        "physical_terminals": _list(revision.get("physical_terminals")),
        "support_obligations": _list(revision.get("support_obligations")),
        "circuit_blocks": _list(revision.get("circuit_blocks")),
        "semantic_nets": _list(revision.get("semantic_nets")),
    }
    return _stable_hash(payload)


def _neighborhood(revision: Mapping[str, Any], component_ids: Sequence[str], interface_ids: Sequence[str] = ()) -> dict[str, Any]:
    component_set = set(_unique(component_ids))
    interface_set = set(_unique(interface_ids))
    for intent in _list(revision.get("interface_intents")):
        if not isinstance(intent, Mapping):
            continue
        source_id = _text(_mapping(intent.get("source")).get("component_id"))
        target_id = _text(_mapping(intent.get("target")).get("component_id"))
        iid = _text(intent.get("architecture_interface_id") or intent.get("id"))
        if source_id in component_set or target_id in component_set or iid in interface_set:
            component_set.update(value for value in (source_id, target_id) if value)
            if iid:
                interface_set.add(iid)
    block_ids = _unique(
        _text(block.get("id"))
        for block in _list(revision.get("circuit_blocks"))
        if isinstance(block, Mapping)
        and (
            _text(block.get("owner_component_id")) in component_set
            or component_set.intersection(_unique(_list(block.get("component_ids"))))
            or interface_set.intersection(_unique(_list(block.get("architecture_interface_ids") or block.get("interface_ids"))))
        )
    )
    net_ids = _unique(
        _text(net.get("id"))
        for net in _list(revision.get("semantic_nets"))
        if isinstance(net, Mapping)
        and (
            interface_set.intersection(_unique(_list(net.get("architecture_interface_ids") or net.get("source_interface_ids"))))
            or component_set.intersection(_unique([
                _text(ep.get("component_id")) for ep in _list(net.get("endpoints")) if isinstance(ep, Mapping)
            ]))
        )
    )
    requirement_ids = _unique(
        req
        for part in _list(revision.get("selected_parts"))
        if isinstance(part, Mapping) and _text(part.get("component_id")) in component_set
        for req in _list(_mapping(part.get("traceability")).get("requirement_ids"))
    )
    return {
        "component_ids": sorted(component_set),
        "interface_ids": sorted(interface_set),
        "circuit_block_ids": sorted(block_ids),
        "net_ids": sorted(net_ids),
        "requirement_ids": sorted(requirement_ids),
    }


def _issue(
    revision: Mapping[str, Any],
    code: str,
    message: str,
    *,
    component_ids: Sequence[str],
    interface_ids: Sequence[str] = (),
    evidence_ids: Sequence[str] = (),
    repair_kind: str = "none",
    deterministic_repair: bool = False,
    verification_required: bool = False,
) -> dict[str, Any]:
    neighborhood = _neighborhood(revision, component_ids, interface_ids)
    subject_id = _text(interface_ids[0] if interface_ids else (component_ids[0] if component_ids else code))
    return {
        "id": _stable_id(code, subject_id, *sorted(neighborhood["component_ids"])),
        "code": code,
        "message": message,
        "classification": "verification_required" if verification_required else "blocker",
        "severity": "verification_required" if verification_required else "blocker",
        "subject_type": "interface_intent" if interface_ids else "component",
        "subject_id": subject_id,
        "component_ids": sorted(set(_unique(component_ids))),
        "interface_ids": sorted(set(_unique(interface_ids))),
        "evidence_ids": sorted(set(_unique(evidence_ids))),
        "repair_kind": repair_kind,
        "deterministic_repair": bool(deterministic_repair),
        "minimum_dependency_neighborhood": neighborhood,
        "progress_blocking": False,
        "artifact_release_blocking": True,
        "verification_required": bool(verification_required),
        "advisory": False,
        "deterministic": True,
        "overridable": False,
    }


def _check_results_template() -> dict[str, dict[str, Any]]:
    names = (
        "supply_voltage", "maximum_charged_battery_voltage", "current_capability", "regulator_headroom",
        "logic_levels", "uart_direction", "i2c", "spi", "analog_video", "connector_interface",
        "motor_esc", "returns", "support_requirements", "mcu_pin_capability", "external_components",
        "physical_terminal_availability",
    )
    return {name: {"status": "not_applicable", "issue_ids": []} for name in names}


def _mark(checks: MutableMapping[str, Any], name: str, issue_id: str | None = None, *, status: str = "pass") -> None:
    record = checks.setdefault(name, {"status": "not_applicable", "issue_ids": []})
    current = _token(record.get("status"))
    order = {"not_applicable": 0, "pass": 1, "verification_required": 2, "fail": 3}
    if order.get(status, 0) >= order.get(current, 0):
        record["status"] = status
    if issue_id and issue_id not in record["issue_ids"]:
        record["issue_ids"].append(issue_id)


def _invalidate_local_artifacts(revision: MutableMapping[str, Any], neighborhood: Mapping[str, Any], *, replaced_component_id: str = "") -> dict[str, Any]:
    component_ids = set(_unique(_list(neighborhood.get("component_ids"))))
    interface_ids = set(_unique(_list(neighborhood.get("interface_ids"))))
    block_ids = set(_unique(_list(neighborhood.get("circuit_block_ids"))))
    net_ids = set(_unique(_list(neighborhood.get("net_ids"))))
    removed: dict[str, list[str]] = {"physical_terminal_ids": [], "circuit_block_ids": [], "semantic_net_ids": []}

    if replaced_component_id:
        kept_terminals = []
        for item in _list(revision.get("physical_terminals")):
            if isinstance(item, Mapping) and _text(item.get("component_id")) == replaced_component_id:
                removed["physical_terminal_ids"].append(_text(item.get("id")))
                continue
            kept_terminals.append(item)
        revision["physical_terminals"] = kept_terminals
        # Clear only endpoint mappings touching the replaced implementation.
        intents = []
        for raw in _list(revision.get("interface_intents")):
            if not isinstance(raw, Mapping):
                intents.append(raw)
                continue
            intent = deepcopy(dict(raw))
            for endpoint_key in ("source", "target"):
                endpoint = _mapping(intent.get(endpoint_key))
                if _text(endpoint.get("component_id")) == replaced_component_id:
                    endpoint.update({
                        "physical_terminal": None,
                        "physical_terminal_id": "",
                        "physical_pin_number": "",
                        "pad_number": "",
                        "candidate_terminal_ids": [],
                        "physical_terminal_status": "unresolved",
                        "evidence_id": "",
                        "confidence": 0.0,
                    })
                    intent[endpoint_key] = endpoint
            intents.append(intent)
        revision["interface_intents"] = intents
        revision["terminal_resolution_status"] = "terminals_partial"
        revision["terminal_wiring_ready"] = False

    kept_blocks = []
    for item in _list(revision.get("circuit_blocks")):
        if not isinstance(item, Mapping):
            kept_blocks.append(item)
            continue
        iid_set = set(_unique(_list(item.get("architecture_interface_ids") or item.get("interface_ids"))))
        touches = (
            _text(item.get("id")) in block_ids
            or _text(item.get("owner_component_id")) in component_ids
            or bool(component_ids.intersection(_unique(_list(item.get("component_ids")))))
            or bool(interface_ids.intersection(iid_set))
        )
        if touches:
            removed["circuit_block_ids"].append(_text(item.get("id")))
        else:
            kept_blocks.append(item)
    if removed["circuit_block_ids"]:
        revision["circuit_blocks"] = kept_blocks
        removed_block_set = set(removed["circuit_block_ids"])
        revision["circuit_components"] = [
            item for item in _list(revision.get("circuit_components"))
            if not isinstance(item, Mapping) or _text(item.get("circuit_block_id")) not in removed_block_set
        ]
        revision["circuit_terminals"] = [
            item for item in _list(revision.get("circuit_terminals"))
            if not isinstance(item, Mapping) or _text(item.get("circuit_block_id")) not in removed_block_set
        ]
        revision["support_ready"] = False
        revision["support_synthesis_status"] = "support_pending_dependency"

    kept_nets = []
    for item in _list(revision.get("semantic_nets")):
        if not isinstance(item, Mapping):
            kept_nets.append(item)
            continue
        touches = (
            _text(item.get("id")) in net_ids
            or bool(interface_ids.intersection(_unique(_list(item.get("architecture_interface_ids") or item.get("source_interface_ids")))))
            or bool(component_ids.intersection(_unique([
                _text(ep.get("component_id")) for ep in _list(item.get("endpoints")) if isinstance(ep, Mapping)
            ])))
        )
        if touches:
            removed["semantic_net_ids"].append(_text(item.get("id")))
        else:
            kept_nets.append(item)
    if removed["semantic_net_ids"]:
        revision["semantic_nets"] = kept_nets
        revision["semantic_netlist_ready"] = False
        revision["wiring_ready"] = False
        revision["semantic_netlist_status"] = "netlist_partial"

    if any(removed.values()) or replaced_component_id:
        revision["deterministic_gates"] = []
        revision["erc_status"] = "verification_required"
        revision["complete_reviewable"] = False
        revision["electrical_analysis_summary"] = {}
    return {key: sorted(set(value)) for key, value in removed.items()}


def _candidate_identity(candidate: Mapping[str, Any]) -> str:
    selected = _mapping(candidate.get("selected_exact_identity"))
    return _first_text(selected, "mpn", "orderable_variant", "exact_product", "model") or _first_text(candidate, "mpn", "orderable_variant", "exact_part", "model", "product_code")


def _candidate_satisfies_issue(candidate: Mapping[str, Any], issue: Mapping[str, Any]) -> bool:
    facts = _part_facts(candidate)
    code = _text(issue.get("code"))
    required = _mapping(issue.get("required_values"))
    if code in {"COMPAT.BATTERY_REGULATOR_OVERVOLTAGE", "COMPAT.SUPPLY_OVERVOLTAGE"}:
        needed = _float(required.get("minimum_input_max_voltage_v"))
        candidate_max = _first_float(facts, "input_voltage_max_v", "supply_voltage_max_v", "maximum_input_voltage_v", "absolute_max_input_voltage_v", "vin_max_v")
        return needed is not None and candidate_max is not None and candidate_max + 1e-9 >= needed
    if code == "COMPAT.MOTOR_ESC_CURRENT":
        needed = _float(required.get("minimum_continuous_current_a"))
        candidate_max = _first_float(facts, "continuous_current_a", "max_output_current_a", "current_rating_a", "max_current_a")
        return needed is not None and candidate_max is not None and candidate_max + 1e-9 >= needed
    if code == "COMPAT.LOGIC_LEVEL_MISMATCH":
        source_v = _float(required.get("source_logic_voltage_v"))
        low = _first_float(facts, "logic_voltage_min_v", "io_voltage_min_v")
        high = _first_float(facts, "logic_voltage_max_v", "io_voltage_max_v", "absolute_max_logic_voltage_v")
        return source_v is not None and (low is None or source_v >= low - 1e-9) and (high is None or source_v <= high + 1e-9)
    return bool(_candidate_identity(candidate))


def _apply_replacement(
    revision: MutableMapping[str, Any],
    issue: Mapping[str, Any],
    *,
    provider: Any | None,
) -> dict[str, Any] | None:
    component_ids = _list(issue.get("component_ids"))
    if not component_ids:
        return None
    part_by_component = {
        _text(item.get("component_id")): item
        for item in _list(revision.get("selected_parts")) if isinstance(item, MutableMapping)
    }
    # Prefer the component explicitly identified by the validator as repairable.
    target_id = _text(issue.get("repair_component_id"))
    candidates_to_try = [target_id] if target_id else list(component_ids)
    target = None
    for component_id in candidates_to_try:
        part = part_by_component.get(component_id)
        if part and part.get("maverick_replaceable_identity") is True and part.get("user_locked_identity") is not True:
            target = part
            target_id = component_id
            break
    if not target:
        return None

    candidates = [
        dict(item) for item in _list(target.get("compatibility_replacement_candidates") or _mapping(target.get("resolution_diagnostics")).get("compatible_candidates"))
        if isinstance(item, Mapping)
    ]
    if not candidates and provider is not None and callable(getattr(provider, "search_compatible_candidates", None)):
        query = _text(target.get("exact_part") or target.get("mpn") or target.get("display_description"))
        try:
            candidates = [dict(item) for item in provider.search_compatible_candidates(
                query,
                component=deepcopy(target),
                constraints=deepcopy(_mapping(target.get("selection_constraints"))),
                source={"compatibility_issue": deepcopy(dict(issue))},
            ) if isinstance(item, Mapping)]
        except Exception:
            candidates = []
    candidates = [candidate for candidate in candidates if _candidate_identity(candidate) and _candidate_satisfies_issue(candidate, issue)]
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-float(item.get("source_confidence") or 0.0), _candidate_identity(item)))
    candidate = candidates[0]

    prior_target = deepcopy(target)
    old_identity = _text(target.get("mpn") or target.get("exact_part") or _candidate_identity(target))
    new_identity = _candidate_identity(candidate)
    if not new_identity or new_identity == old_identity:
        return None

    keep = {
        "id": target.get("id"),
        "component_id": target.get("component_id"),
        "implementation_requirement": deepcopy(target.get("implementation_requirement")),
        "selection_constraints": deepcopy(target.get("selection_constraints")),
        "user_locked_identity": False,
        "maverick_replaceable_identity": True,
        "traceability": deepcopy(target.get("traceability")),
    }
    target.clear()
    target.update(keep)
    target.update(deepcopy(candidate))
    target["id"] = keep["id"]
    target["component_id"] = keep["component_id"]
    target["implementation_requirement"] = keep["implementation_requirement"]
    target["selection_constraints"] = keep["selection_constraints"]
    target["user_locked_identity"] = False
    target["maverick_replaceable_identity"] = True
    target["selected_exact_identity"] = deepcopy(_mapping(candidate.get("selected_exact_identity"))) or {
        "manufacturer": _text(candidate.get("manufacturer")),
        "mpn": new_identity,
        "orderable_variant": _text(candidate.get("orderable_variant") or candidate.get("mpn") or new_identity),
        "exact_product": _text(candidate.get("exact_part") or new_identity),
    }
    target["candidate_identity"] = deepcopy(_mapping(candidate.get("candidate_identity"))) or deepcopy(target["selected_exact_identity"])
    target["replacement_of_identity"] = old_identity
    target["selection_reason"] = f"Compatibility repair: {_text(issue.get('message'))}"
    # A replacement is not allowed to inherit the old implementation's proof.
    for key, empty in (
        ("evidence_ids", []), ("evidence_records", []), ("evidence_attempt_diagnostics", []),
        ("verified_physical_terminals", []), ("proof_work_queue", []),
    ):
        target[key] = empty
    target["evidence"] = {}
    target["implementation_proof"] = {}
    target["resolution_wait_state"] = ""
    target["current_strategy"] = "identity_document"
    # Identity replacement is a real proof-dependency invalidation. Route the
    # rollback through the same monotonic reconciler so it is auditable instead
    # of directly overwriting proof_state.
    reconciled = reconcile_part_resolution_state(
        target,
        prior_record=prior_target,
        architecture_revision_id=_text(revision.get("architecture_revision_id")),
        current_strategy="identity_document",
    )
    target.clear()
    target.update(reconciled)
    invalidated = _invalidate_local_artifacts(revision, issue.get("minimum_dependency_neighborhood") or {}, replaced_component_id=target_id)
    return {
        "old_implementation": old_identity,
        "new_implementation": new_identity,
        "repair_component_id": target_id,
        "repair_kind": "compatible_replacement",
        "invalidated_artifacts": invalidated,
    }


def review_and_repair_compatibility(
    revision: Mapping[str, Any],
    *,
    components: Sequence[Mapping[str, Any]] = (),
    provider: Any | None = None,
    allow_repair: bool = True,
    constrained_repair_budget: int = 1,
) -> dict[str, Any]:
    """Validate selected implementations together and perform bounded local repair.

    Missing facts are never invented.  A check only blocks when the already
    authoritative selected-part/interface facts prove an incompatibility.
    """
    body = deepcopy(dict(revision))
    body["compatibility_review_required"] = True
    input_signature = compatibility_input_signature(body)
    parts = [dict(item) for item in _list(body.get("selected_parts")) if isinstance(item, Mapping)]
    part_by_component = {_text(item.get("component_id")): item for item in parts if _text(item.get("component_id"))}
    checks = _check_results_template()
    issues: list[dict[str, Any]] = []
    all_intents = [item for item in _list(body.get("interface_intents")) if isinstance(item, Mapping)]

    def add(check_name: str, issue: dict[str, Any], *, required_values: Mapping[str, Any] | None = None, repair_component_id: str = "") -> None:
        if required_values:
            issue["required_values"] = dict(required_values)
        if repair_component_id:
            issue["repair_component_id"] = repair_component_id
        issues.append(issue)
        _mark(checks, check_name, issue["id"], status="verification_required" if issue.get("verification_required") else "fail")

    # Battery maximum charged voltage and supply/input maximum checks.
    batteries = {cid: part for cid, part in part_by_component.items() if _component_kind(part) == "battery"}
    for intent in _list(body.get("interface_intents")):
        if not isinstance(intent, Mapping):
            continue
        iid = _text(intent.get("architecture_interface_id") or intent.get("id"))
        protocol = _token(intent.get("protocol"))
        source = _mapping(intent.get("source")); target = _mapping(intent.get("target"))
        source_id = _text(source.get("component_id")); target_id = _text(target.get("component_id"))
        source_part = part_by_component.get(source_id, {}); target_part = part_by_component.get(target_id, {})
        source_facts = _part_facts(source_part); target_facts = _part_facts(target_part)

        is_power = protocol in {"power", "supply", "vbat", "dc_power"} or any(
            token in _token(endpoint.get("logical_role")) for endpoint in (source, target) for token in ("vin", "vout", "vbat", "power", "supply")
        )
        if is_power:
            _mark(checks, "supply_voltage", status="pass")
            source_max = _battery_max_voltage(source_part) if source_id in batteries else _first_float(
                source_facts, "output_voltage_max_v", "supply_voltage_max_v", "max_output_voltage_v", "maximum_voltage_v", "voltage_v"
            )
            target_max = _first_float(
                target_facts, "input_voltage_max_v", "supply_voltage_max_v", "maximum_input_voltage_v", "absolute_max_input_voltage_v", "vin_max_v", "max_voltage_v"
            )
            if source_max is not None and target_max is not None and source_max > target_max + 1e-9:
                code = "COMPAT.BATTERY_REGULATOR_OVERVOLTAGE" if source_id in batteries and _component_kind(target_part) == "regulator" else "COMPAT.SUPPLY_OVERVOLTAGE"
                issue = _issue(
                    body, code,
                    f"{source_id} can reach {source_max:g} V, exceeding {target_id}'s verified {target_max:g} V maximum input.",
                    component_ids=[source_id, target_id], interface_ids=[iid],
                    evidence_ids=[*_list(source_part.get("evidence_ids")), *_list(target_part.get("evidence_ids"))],
                    repair_kind="compatible_replacement", deterministic_repair=False,
                )
                add("maximum_charged_battery_voltage" if source_id in batteries else "supply_voltage", issue,
                    required_values={"minimum_input_max_voltage_v": source_max}, repair_component_id=target_id)
            elif source_max is not None and target_max is not None:
                _mark(checks, "maximum_charged_battery_voltage" if source_id in batteries else "supply_voltage", status="pass")

            source_current = _first_float(source_facts, "max_output_current_a", "continuous_output_current_a", "current_capability_a", "max_current_a")
            target_current = _first_float(target_facts, "required_input_current_a", "input_current_a", "required_current_a", "max_current_a")
            if source_current is not None and target_current is not None:
                _mark(checks, "current_capability", status="pass")
                if source_current + 1e-9 < target_current:
                    issue = _issue(body, "COMPAT.CURRENT_CAPABILITY", f"{source_id} is rated for {source_current:g} A but {target_id} requires {target_current:g} A.", component_ids=[source_id, target_id], interface_ids=[iid], evidence_ids=[*_list(source_part.get("evidence_ids")), *_list(target_part.get("evidence_ids"))])
                    add("current_capability", issue)

            # Regulator headroom: explicit input minimum and dropout only.
            if _component_kind(target_part) == "regulator":
                input_nominal = _first_float(source_facts, "output_voltage_v", "supply_voltage_v", "nominal_voltage_v", "voltage_v")
                out_v = _first_float(target_facts, "output_voltage_v", "regulated_output_voltage_v", "vout_v")
                dropout = _first_float(target_facts, "dropout_voltage_v", "minimum_headroom_v")
                min_in = _first_float(target_facts, "input_voltage_min_v", "supply_voltage_min_v", "vin_min_v")
                required_in = max(value for value in [min_in, (out_v + dropout if out_v is not None and dropout is not None else None)] if value is not None) if any(value is not None for value in [min_in, (out_v + dropout if out_v is not None and dropout is not None else None)]) else None
                if input_nominal is not None and required_in is not None:
                    _mark(checks, "regulator_headroom", status="pass")
                    if input_nominal + 1e-9 < required_in:
                        issue = _issue(body, "COMPAT.REGULATOR_HEADROOM", f"{target_id} needs at least {required_in:g} V input for the selected operating point; {source_id} provides {input_nominal:g} V.", component_ids=[source_id, target_id], interface_ids=[iid], evidence_ids=[*_list(source_part.get("evidence_ids")), *_list(target_part.get("evidence_ids"))])
                        add("regulator_headroom", issue)

        if protocol in {"uart", "serial", "i2c", "iic", "spi", "gpio", "pwm", "can", "canbus"}:
            source_v, _, _ = _endpoint_voltage(source, source_part)
            target_v, target_low, target_high = _endpoint_voltage(target, target_part)
            if source_v is not None and (target_v is not None or target_low is not None or target_high is not None):
                _mark(checks, "logic_levels", status="pass")
                mismatch = False
                if target_low is not None and source_v < target_low - 1e-9:
                    mismatch = True
                if target_high is not None and source_v > target_high + 1e-9:
                    mismatch = True
                if target_low is None and target_high is None and target_v is not None and abs(source_v - target_v) > max(0.4, abs(target_v) * 0.15):
                    mismatch = True
                if mismatch:
                    issue = _issue(body, "COMPAT.LOGIC_LEVEL_MISMATCH", f"{source_id} drives {source_v:g} V logic into {target_id}, whose selected implementation does not accept that logic domain.", component_ids=[source_id, target_id], interface_ids=[iid], evidence_ids=[*_list(source_part.get("evidence_ids")), *_list(target_part.get("evidence_ids"))], repair_kind="compatible_replacement", deterministic_repair=False)
                    add("logic_levels", issue, required_values={"source_logic_voltage_v": source_v}, repair_component_id=target_id)

        if protocol in {"uart", "serial"}:
            _mark(checks, "uart_direction", status="pass")
            src_role = _token(source.get("logical_role")); dst_role = _token(target.get("logical_role"))
            src_dir = _token(source.get("direction")); dst_dir = _token(target.get("direction"))
            role_bad = ("tx" in src_role and "tx" in dst_role) or ("rx" in src_role and "rx" in dst_role)
            direction_bad = (src_dir and src_dir not in {"output", "out", "bidirectional", "bidir"}) or (dst_dir and dst_dir not in {"input", "in", "bidirectional", "bidir"})
            if role_bad or direction_bad:
                issue = _issue(body, "COMPAT.UART_DIRECTION", f"UART mapping {iid or source_id + '->' + target_id} is not TX/output to RX/input.", component_ids=[source_id, target_id], interface_ids=[iid], evidence_ids=[source.get("evidence_id"), target.get("evidence_id")], repair_kind="terminal_remap", deterministic_repair=True)
                add("uart_direction", issue)

        if protocol in {"i2c", "iic"}:
            _mark(checks, "i2c", status="pass")
        if protocol == "spi":
            _mark(checks, "spi", status="pass")
        if protocol in {"analog", "video", "composite_video", "csi", "mipi_csi", "cvbs"}:
            _mark(checks, "analog_video", status="pass")
            source_type = _token(_first_text(_part_facts(source_part), "video_interface", "analog_video_interface", "signal_type"))
            target_type = _token(_first_text(_part_facts(target_part), "video_interface", "analog_video_interface", "signal_type"))
            if source_type and target_type and source_type != target_type:
                issue = _issue(body, "COMPAT.ANALOG_VIDEO_INTERFACE", f"{source_id} exposes {source_type} while {target_id} expects {target_type}.", component_ids=[source_id, target_id], interface_ids=[iid], evidence_ids=[*_list(source_part.get("evidence_ids")), *_list(target_part.get("evidence_ids"))])
                add("analog_video", issue)

        source_connector = _mapping(source_part.get("connector_contract")); target_connector = _mapping(target_part.get("connector_contract"))
        source_family = _token(_first_text(source_connector, "family", "connector_family", "series")); target_family = _token(_first_text(target_connector, "family", "connector_family", "series"))
        if source_family and target_family:
            _mark(checks, "connector_interface", status="pass")
            source_pitch = _first_float(source_connector, "pitch_mm", "pitch")
            target_pitch = _first_float(target_connector, "pitch_mm", "pitch")
            if source_family != target_family or (source_pitch is not None and target_pitch is not None and abs(source_pitch-target_pitch) > 1e-6):
                issue = _issue(body, "COMPAT.CONNECTOR_MISMATCH", f"Connector contracts for {source_id} and {target_id} are physically incompatible.", component_ids=[source_id, target_id], interface_ids=[iid], evidence_ids=[*_list(source_part.get("evidence_ids")), *_list(target_part.get("evidence_ids"))])
                add("connector_interface", issue)

        # Motor/ESC pairing is checked only when the endpoints are explicitly those classes.
        source_kind = _component_kind(source_part); target_kind = _component_kind(target_part)
        esc_id = source_id if source_kind == "esc" else target_id if target_kind == "esc" else ""
        motor_id = source_id if source_kind == "motor" else target_id if target_kind == "motor" else ""
        if esc_id and motor_id:
            _mark(checks, "motor_esc", status="pass")
            esc = part_by_component[esc_id]; motor = part_by_component[motor_id]
            esc_facts = _part_facts(esc); motor_facts = _part_facts(motor)
            esc_current = _first_float(esc_facts, "continuous_current_a", "max_output_current_a", "current_rating_a", "max_current_a")
            motor_current = _first_float(motor_facts, "max_current_a", "peak_current_a", "required_current_a", "full_throttle_current_a")
            if esc_current is not None and motor_current is not None and motor_current > esc_current + 1e-9:
                issue = _issue(body, "COMPAT.MOTOR_ESC_CURRENT", f"{motor_id} can demand {motor_current:g} A while {esc_id} is rated for {esc_current:g} A continuous.", component_ids=[esc_id, motor_id], interface_ids=[iid], evidence_ids=[*_list(esc.get("evidence_ids")), *_list(motor.get("evidence_ids"))], repair_kind="compatible_replacement", deterministic_repair=False)
                add("motor_esc", issue, required_values={"minimum_continuous_current_a": motor_current}, repair_component_id=esc_id)

    # I2C bus-level compatibility: explicit addresses must be unique on the same
    # controller/bus, and a resolved support stage must contain pull-ups unless
    # manufacturer facts explicitly prove they are integrated.
    i2c_groups: dict[str, list[tuple[Mapping[str, Any], str, str]]] = {}
    for intent in all_intents:
        if _token(intent.get("protocol")) not in {"i2c", "iic"}:
            continue
        source = _mapping(intent.get("source")); target = _mapping(intent.get("target")); meta = _mapping(intent.get("metadata"))
        source_id = _text(source.get("component_id")); target_id = _text(target.get("component_id"))
        bus_id = _text(meta.get("bus_id") or meta.get("bus_name") or meta.get("peripheral_instance") or source_id or "i2c")
        i2c_groups.setdefault(bus_id, []).append((intent, source_id, target_id))
    for bus_id, rows in i2c_groups.items():
        addresses: dict[str, list[tuple[str, str]]] = {}
        for intent, source_id, target_id in rows:
            facts = _part_facts(part_by_component.get(target_id, {}))
            raw_address = facts.get("i2c_address") or facts.get("i2c_address_7bit") or facts.get("address")
            address = _text(raw_address).lower()
            if address:
                addresses.setdefault(address, []).append((target_id, _text(intent.get("architecture_interface_id") or intent.get("id"))))
        for address, owners in addresses.items():
            if len({component_id for component_id, _ in owners}) > 1:
                component_ids = [component_id for component_id, _ in owners]
                interface_ids = [interface_id for _, interface_id in owners]
                issue = _issue(body, "COMPAT.I2C_ADDRESS_CONFLICT", f"I2C bus {bus_id} has multiple selected devices at address {address}.", component_ids=component_ids, interface_ids=interface_ids, evidence_ids=[eid for component_id in component_ids for eid in _list(part_by_component.get(component_id, {}).get("evidence_ids"))])
                add("i2c", issue)
        support_resolved = _token(body.get("support_synthesis_status")) == "support_resolved" or body.get("support_ready") is True
        if support_resolved:
            involved_ids = {component_id for _, source_id, target_id in rows for component_id in (source_id, target_id) if component_id}
            integrated = any(
                _mapping(_part_facts(part_by_component.get(component_id, {}))).get("integrated_i2c_pullups") is True
                or _mapping(_part_facts(part_by_component.get(component_id, {}))).get("i2c_pullups_integrated") is True
                for component_id in involved_ids
            )
            support_text = " ".join(
                _text(item.get("role") or item.get("kind") or item.get("name"))
                for item in _list(body.get("circuit_components"))
                if isinstance(item, Mapping)
            ).lower()
            has_pullups = bool(re.search(r"pull[-_ ]?up", support_text))
            if not integrated and not has_pullups:
                interface_ids = [_text(intent.get("architecture_interface_id") or intent.get("id")) for intent, _, _ in rows]
                issue = _issue(body, "COMPAT.I2C_PULLUPS_MISSING", f"I2C bus {bus_id} has no resolved pull-up network and no selected device proves integrated pull-ups.", component_ids=sorted(involved_ids), interface_ids=interface_ids, verification_required=True)
                add("i2c", issue)

    # SPI compatibility uses only explicit mode/clock facts. Unknown modes remain
    # unproven rather than being guessed.
    for intent in all_intents:
        if _token(intent.get("protocol")) != "spi":
            continue
        iid = _text(intent.get("architecture_interface_id") or intent.get("id")); source = _mapping(intent.get("source")); target = _mapping(intent.get("target"))
        source_id = _text(source.get("component_id")); target_id = _text(target.get("component_id"))
        source_facts = _part_facts(part_by_component.get(source_id, {})); target_facts = _part_facts(part_by_component.get(target_id, {}))
        def modes(facts: Mapping[str, Any]) -> set[str]:
            values = _list(facts.get("spi_modes"))
            if not values and facts.get("spi_mode") not in (None, ""):
                values = [facts.get("spi_mode")]
            return {_token(value) for value in values if _text(value)}
        source_modes = modes(source_facts); target_modes = modes(target_facts)
        if source_modes and target_modes:
            _mark(checks, "spi", status="pass")
            if not source_modes.intersection(target_modes):
                issue = _issue(body, "COMPAT.SPI_MODE_MISMATCH", f"SPI endpoints {source_id} and {target_id} have no common explicit clock mode.", component_ids=[source_id, target_id], interface_ids=[iid], evidence_ids=[*_list(part_by_component.get(source_id, {}).get("evidence_ids")), *_list(part_by_component.get(target_id, {}).get("evidence_ids"))])
                add("spi", issue)
        source_hz = _first_float(source_facts, "spi_clock_hz", "spi_frequency_hz", "clock_hz")
        target_max_hz = _first_float(target_facts, "spi_max_clock_hz", "max_spi_clock_hz", "max_clock_hz")
        if source_hz is not None and target_max_hz is not None:
            _mark(checks, "spi", status="pass")
            if source_hz > target_max_hz + 1e-9:
                issue = _issue(body, "COMPAT.SPI_CLOCK_TOO_FAST", f"{source_id} is configured for {source_hz:g} Hz SPI while {target_id} is rated to {target_max_hz:g} Hz.", component_ids=[source_id, target_id], interface_ids=[iid], evidence_ids=[*_list(part_by_component.get(source_id, {}).get("evidence_ids")), *_list(part_by_component.get(target_id, {}).get("evidence_ids"))])
                add("spi", issue)

    # Required returns: only enforce when a power intent explicitly declares that
    # a return is required; do not invent hidden board topology from prose.
    for intent in all_intents:
        meta = _mapping(intent.get("metadata"))
        if meta.get("return_required") is not True:
            continue
        source_id = _text(_mapping(intent.get("source")).get("component_id")); target_id = _text(_mapping(intent.get("target")).get("component_id"))
        _mark(checks, "returns", status="pass")
        has_return = any(
            other is not intent
            and {_text(_mapping(other.get("source")).get("component_id")), _text(_mapping(other.get("target")).get("component_id"))} == {source_id, target_id}
            and (_token(other.get("protocol")) in {"ground", "gnd", "return"} or any(token in _token(_mapping(other.get(side)).get("logical_role")) for side in ("source", "target") for token in ("gnd", "ground", "return")))
            for other in all_intents
        )
        if not has_return:
            issue = _issue(body, "COMPAT.RETURN_PATH_MISSING", f"{source_id} → {target_id} requires a return/ground path, but none is present in the selected interface neighborhood.", component_ids=[source_id, target_id], interface_ids=[_text(intent.get("architecture_interface_id") or intent.get("id"))])
            add("returns", issue)

    # Explicit support/external-component obligations remain release relevant.
    unresolved_support = [
        item for item in _list(body.get("support_obligations"))
        if isinstance(item, Mapping) and _token(item.get("status")) not in {"resolved", "verified", "not_applicable"}
    ]
    if _list(body.get("support_obligations")):
        _mark(checks, "support_requirements", status="pass")
    if unresolved_support:
        # This is not a second independent circuit failure: it is a compatibility
        # verification dependency on the existing support obligation.
        issue = _issue(body, "COMPAT.SUPPORT_REQUIREMENTS_PENDING", "Required protection/support circuits are not yet resolved for the selected implementations.", component_ids=_unique([_text(item.get("owner_component_id") or item.get("component_id")) for item in unresolved_support]), interface_ids=_unique([iid for item in unresolved_support for iid in _list(item.get("architecture_interface_ids") or item.get("interface_ids"))]), verification_required=True)
        add("support_requirements", issue)

    # Physical terminal authority and MCU alternate-function capability.
    terminal_stage_attempted = bool(_mapping(body.get("terminal_resolution_summary"))) or _token(body.get("terminal_resolution_status")) not in {"", "terminals_unresolved"}
    if terminal_stage_attempted:
        _mark(checks, "physical_terminal_availability", status="pass")
        for intent in all_intents:
            iid = _text(intent.get("architecture_interface_id") or intent.get("id")); protocol = _token(intent.get("protocol"))
            for side in ("source", "target"):
                endpoint = _mapping(intent.get(side)); component_id = _text(endpoint.get("component_id"))
                status = _token(endpoint.get("physical_terminal_status"))
                if status not in {"document_supported", "deterministically_verified", "user_verified"}:
                    issue = _issue(body, "COMPAT.PHYSICAL_TERMINAL_UNAVAILABLE", f"{component_id} has no authoritative physical terminal for {iid or protocol}.", component_ids=[component_id], interface_ids=[iid], evidence_ids=[endpoint.get("evidence_id")], verification_required=True)
                    add("physical_terminal_availability", issue)
                    continue
                if _component_kind(part_by_component.get(component_id, {})) == "mcu":
                    terminal = _endpoint_terminal(body, endpoint)
                    functions = " ".join(_unique([*_list(terminal.get("alternate_functions")), terminal.get("pin_name"), terminal.get("logical_role")])).upper()
                    role = _text(endpoint.get("logical_role")).upper()
                    expected_tokens = []
                    if protocol in {"uart", "serial"}:
                        expected_tokens = ["UART", "USART", "TX" if "TX" in role else "RX" if "RX" in role else ""]
                    elif protocol == "spi":
                        expected_tokens = ["SPI"]
                    elif protocol in {"i2c", "iic"}:
                        expected_tokens = ["I2C"]
                    if expected_tokens:
                        _mark(checks, "mcu_pin_capability", status="pass")
                        meaningful = [token for token in expected_tokens if token]
                        if meaningful and not any(token in functions for token in meaningful):
                            issue = _issue(body, "COMPAT.MCU_PIN_ALTERNATE_FUNCTION", f"MCU terminal {_text(terminal.get('pin_name') or terminal.get('physical_pin_number') or endpoint.get('physical_pin_number'))} does not expose the required {protocol} alternate function for {iid}.", component_ids=[component_id], interface_ids=[iid], evidence_ids=[endpoint.get("evidence_id")], repair_kind="terminal_remap", deterministic_repair=True)
                            add("mcu_pin_capability", issue)

    for component_id, part in part_by_component.items():
        required_external = _list(_part_facts(part).get("required_external_components"))
        if not required_external:
            continue
        _mark(checks, "external_components", status="pass")
        realized_text = " ".join(
            _text(item.get("role") or item.get("kind") or item.get("name"))
            for item in _list(body.get("circuit_components"))
            if isinstance(item, Mapping) and (
                _text(item.get("owner_component_id")) == component_id
                or _text(item.get("source_component_id")) == component_id
            )
        ).lower()
        missing = [str(req) for req in required_external if _text(req).lower() not in realized_text]
        if missing:
            issue = _issue(body, "COMPAT.REQUIRED_EXTERNAL_COMPONENT_MISSING", f"{component_id} still requires external component(s): {', '.join(missing)}.", component_ids=[component_id], evidence_ids=_list(part.get("evidence_ids")), verification_required=True)
            add("external_components", issue)

    repair_records: list[dict[str, Any]] = []
    repair_budget = max(0, int(constrained_repair_budget))
    if allow_repair:
        # Deterministic UART endpoint-direction correction is safe only when the
        # logical roles already prove TX/RX; no part identity is changed.
        for issue in list(issues):
            if issue["code"] != "COMPAT.UART_DIRECTION" or repair_budget <= 0:
                continue
            iid = _text(_list(issue.get("interface_ids"))[0] if _list(issue.get("interface_ids")) else "")
            changed = False
            for intent in _list(body.get("interface_intents")):
                if not isinstance(intent, MutableMapping) or _text(intent.get("architecture_interface_id") or intent.get("id")) != iid:
                    continue
                source = _mapping(intent.get("source")); target = _mapping(intent.get("target"))
                src_role = _token(source.get("logical_role")); dst_role = _token(target.get("logical_role"))
                old_mapping = {
                    "source_role": _text(source.get("logical_role")),
                    "source_direction": _text(source.get("direction")),
                    "target_role": _text(target.get("logical_role")),
                    "target_direction": _text(target.get("direction")),
                }
                if "tx" in src_role and "rx" in dst_role:
                    if _token(source.get("direction")) not in {"output", "out"}:
                        source["direction"] = "output"; changed = True
                    if _token(target.get("direction")) not in {"input", "in"}:
                        target["direction"] = "input"; changed = True
                if changed:
                    intent["source"] = source; intent["target"] = target
                    invalidated = _invalidate_local_artifacts(body, issue.get("minimum_dependency_neighborhood") or {})
                    repair_records.append({
                        "repair_id": _stable_id("repair", issue["id"], "uart_direction"),
                        "issue_id": issue["id"],
                        "old_implementation": old_mapping,
                        "new_implementation": {
                            "source_role": _text(source.get("logical_role")),
                            "source_direction": "output",
                            "target_role": _text(target.get("logical_role")),
                            "target_direction": "input",
                        },
                        "reason": issue["message"],
                        "evidence": deepcopy(issue.get("evidence_ids")),
                        "affected_requirements": deepcopy(_mapping(issue.get("minimum_dependency_neighborhood")).get("requirement_ids", [])),
                        "affected_nets": deepcopy(_mapping(issue.get("minimum_dependency_neighborhood")).get("net_ids", [])),
                        "affected_components": deepcopy(issue.get("component_ids")),
                        "affected_interfaces": deepcopy(issue.get("interface_ids")),
                        "invalidated_artifacts": invalidated,
                        "validators_rerun": ["uart_direction", "physical_terminal_availability", "semantic_netlist", "erc"],
                        "repair_kind": "deterministic_endpoint_direction",
                        "automatic": True,
                    })
                    repair_budget -= 1
                break

        # Bounded compatible replacement for Maverick-owned parts only.
        if repair_budget > 0:
            for issue in list(issues):
                if issue.get("repair_kind") != "compatible_replacement" or repair_budget <= 0:
                    continue
                repair = _apply_replacement(body, issue, provider=provider)
                if repair:
                    repair_records.append({
                        "repair_id": _stable_id("repair", issue["id"], repair["new_implementation"]),
                        "issue_id": issue["id"],
                        "old_implementation": repair["old_implementation"],
                        "new_implementation": repair["new_implementation"],
                        "reason": issue["message"],
                        "evidence": deepcopy(issue.get("evidence_ids")),
                        "affected_requirements": deepcopy(_mapping(issue.get("minimum_dependency_neighborhood")).get("requirement_ids", [])),
                        "affected_nets": deepcopy(_mapping(issue.get("minimum_dependency_neighborhood")).get("net_ids", [])),
                        "affected_components": deepcopy(issue.get("component_ids")),
                        "affected_interfaces": deepcopy(issue.get("interface_ids")),
                        "invalidated_artifacts": repair["invalidated_artifacts"],
                        "validators_rerun": [
                            "part_resolution", "compatibility_review", "physical_terminal_resolution",
                            "support_synthesis", "semantic_netlist", "erc",
                        ],
                        "repair_kind": "compatible_replacement",
                        "automatic": True,
                    })
                    repair_budget -= 1
                    break

    # A repair changes the input facts. Do not claim the old review passed; the
    # scheduler must re-prove the replacement/mapping and rerun affected stages.
    repaired_issue_ids = {record["issue_id"] for record in repair_records}
    unresolved = [issue for issue in issues if issue["id"] not in repaired_issue_ids]
    locked_blockers = []
    for issue in unresolved:
        for component_id in _list(issue.get("component_ids")):
            part = part_by_component.get(_text(component_id), {})
            if part.get("user_locked_identity") is True:
                locked_blockers.append(issue["id"])
                issue["user_locked_component"] = True
                issue["automatic_repair_permitted"] = False
    status = "repair_pending_validation" if repair_records else ("pass" if not unresolved else "blocked")
    ready = status == "pass"

    existing_findings = [
        dict(item) for item in _list(body.get("findings"))
        if isinstance(item, Mapping) and not _text(item.get("code")).startswith("COMPAT.")
    ]
    compatibility_findings = [deepcopy(issue) for issue in unresolved]
    body["findings"] = [*existing_findings, *compatibility_findings]
    history = [dict(item) for item in _list(body.get("compatibility_repair_history")) if isinstance(item, Mapping)]
    history.extend(deepcopy(repair_records))
    body["compatibility_repair_history"] = history[-64:]
    body["compatibility_review_ready"] = ready
    body["compatibility_review_status"] = status
    body["compatibility_review_summary"] = {
        "status": status,
        "ready": ready,
        "deterministic": True,
        "overridable": False,
        "input_signature": input_signature,
        "selected_component_count": len(part_by_component),
        "issue_count": len(issues),
        "unresolved_issue_count": len(unresolved),
        "repair_count": len(repair_records),
        "user_locked_blocker_ids": sorted(set(locked_blockers)),
        "checks": checks,
        "issues": deepcopy(unresolved),
        "repairs_this_attempt": deepcopy(repair_records),
        "affected_dependency_neighborhoods": [deepcopy(issue.get("minimum_dependency_neighborhood")) for issue in unresolved],
    }
    if not ready:
        body["complete_reviewable"] = False
    return body


__all__ = [
    "compatibility_input_signature",
    "review_and_repair_compatibility",
]
