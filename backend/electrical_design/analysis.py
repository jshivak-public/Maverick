"""Deterministic, unit-aware electrical analysis and ERC for Maverick.

This module is deliberately arithmetic-only.  It consumes the canonical
Electrical Realization records and produces CalculationRecord, ElectricalFinding,
and non-overridable deterministic gate records.  Model/LLM reviewers may append
findings later but cannot change these gate results.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import re
from typing import Any, Iterable, Mapping, MutableMapping, Sequence

from .models import CalculationRecord, ElectricalFinding, ElectricalGateStatus, PhysicalTerminalStatus, Traceability, to_primitive
from .semantic_netlist import validate_semantic_netlist
from .prerequisites import ERC_RULE_PREREQUISITES, STAGE_PREREQUISITES, semantic_netlist_authoritative
from .units import Quantity, UnitError, parse_quantity, quantity_from_domain, try_quantity

_PASS = "pass"
_FAIL = "fail"
_VERIFY = "verification_required"
_PENDING = ElectricalGateStatus.PENDING.value
_NOT_APPLICABLE = ElectricalGateStatus.NOT_APPLICABLE.value


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _text(value).lower()).strip("_")


def _list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _mapping(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def semantic_analysis_signature(revision: Mapping[str, Any]) -> str:
    """Stable signature of the semantic subgraph consumed by deterministic ERC."""
    payload = []
    for item in _list(revision.get("semantic_nets")):
        if not isinstance(item, Mapping):
            continue
        payload.append({
            "id": _text(item.get("id") or item.get("semantic_net_id")),
            "status": _text(item.get("status")),
            "class": _text(item.get("net_class")),
        })
    summary = _mapping(revision.get("semantic_netlist_summary"))
    body = {
        "nets": payload,
        "resolved_interface_ids": sorted(_text(item) for item in _list(summary.get("resolved_interface_ids")) if _text(item)),
        "pending_interface_ids": sorted(_text(item) for item in _list(summary.get("pending_interface_ids")) if _text(item)),
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]


def _unique(values: Iterable[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = _text(raw)
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _stable_id(prefix: str, *parts: Any) -> str:
    raw = "|".join(_text(item) for item in parts)
    return f"{prefix}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def _trace(revision: Mapping[str, Any], *, component_ids: Sequence[str] = (), net_ids: Sequence[str] = (), evidence_ids: Sequence[str] = ()) -> Traceability:
    # Semantic net IDs are carried in affected_nets; Traceability has no net field.
    return Traceability(
        architecture_revision_id=_text(revision.get("architecture_revision_id")),
        architecture_component_ids=_unique(component_ids),
        architecture_interface_ids=[],
        requirement_ids=[],
        evidence_ids=_unique(evidence_ids),
    )


def _facts_by_component(revision: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for raw in _list(revision.get("datasheet_facts")):
        if not isinstance(raw, Mapping):
            continue
        component_id = _text(raw.get("component_id"))
        if component_id:
            result.setdefault(component_id, []).append(dict(raw))
    return result


def _fact_matches(fact: Mapping[str, Any], keys: Sequence[str]) -> bool:
    key = _token(fact.get("fact_key"))
    return any(key == _token(candidate) or key.endswith("_" + _token(candidate)) for candidate in keys)


def _best_fact(facts: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> dict[str, Any] | None:
    matches = [dict(item) for item in facts if _fact_matches(item, keys)]
    if not matches:
        return None
    rank = {"manufacturer_reference": 1, "datasheet_requirement": 2, "deterministic_calculation": 3, "generic_engineering_rule": 4, "unresolved": 5}
    closed = {"document_supported", "deterministically_verified", "user_verified"}
    matches.sort(key=lambda item: (
        rank.get(_token(item.get("source_authority")), 5),
        0 if _token(item.get("status")) in closed else 1,
        _text(item.get("id")),
    ))
    return matches[0]


def _fact_bool(facts: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> bool | None:
    fact = _best_fact(facts, keys)
    if not fact:
        return None
    value = fact.get("value")
    if isinstance(value, bool):
        return value
    token = _token(value)
    if token in {"true", "yes", "required", "enabled", "present", "external"}:
        return True
    if token in {"false", "no", "not_required", "disabled", "integrated", "absent"}:
        return False
    return None


def _fact_quantity(facts: Sequence[Mapping[str, Any]], keys: Sequence[str], dimension: str) -> tuple[Quantity | None, dict[str, Any] | None]:
    fact = _best_fact(facts, keys)
    if not fact:
        return None, None
    q = try_quantity(fact.get("value"), fact.get("unit"), expected_dimension=dimension)
    return q, fact


def _fact_evidence(*facts: Mapping[str, Any] | None) -> list[str]:
    return _unique(
        value
        for fact in facts if fact
        for value in [_text(fact.get("evidence_id")), *_list(fact.get("evidence_ids")), *_list(_mapping(fact.get("traceability")).get("evidence_ids"))]
    )


def _typed_input(q: Quantity, evidence_ids: Sequence[str] = ()) -> dict[str, Any]:
    value = q.as_dict()
    value["evidence_ids"] = _unique(evidence_ids)
    return value


def _typed_scalar(value: Any, *, unit: str = "", dimension: str = "ratio", evidence_ids: Sequence[str] = ()) -> dict[str, Any]:
    if dimension == "ratio" and not unit:
        q = parse_quantity(value, "ratio", expected_dimension="ratio")
    else:
        q = parse_quantity(value, unit, expected_dimension=dimension)
    return _typed_input(q, evidence_ids)


def _margin(result: Quantity, limit: Quantity, mode: str) -> dict[str, Any]:
    if result.dimension != limit.dimension:
        raise UnitError("margin dimensions differ")
    if mode in {"max", "lte"}:
        value = limit.value - result.value
    else:
        value = result.value - limit.value
    return {"value": value, "unit": result.unit, "dimension": result.dimension}


class _Analysis:
    def __init__(self, revision: Mapping[str, Any]):
        self.body = deepcopy(dict(revision or {}))
        self.architecture_revision_id = _text(self.body.get("architecture_revision_id"))
        self.facts = _facts_by_component(self.body)
        self.parts = { _text(item.get("id")): dict(item) for item in _list(self.body.get("selected_parts")) if isinstance(item, Mapping) and _text(item.get("id")) }
        self.parts_by_component = { _text(item.get("component_id")): dict(item) for item in self.parts.values() if _text(item.get("component_id")) }
        self.terminals = { _text(item.get("id")): dict(item) for item in _list(self.body.get("physical_terminals")) if isinstance(item, Mapping) and _text(item.get("id")) }
        self.nets = [dict(item) for item in _list(self.body.get("semantic_nets")) if isinstance(item, Mapping)]
        self.intents = [dict(item) for item in _list(self.body.get("interface_intents")) if isinstance(item, Mapping)]
        self.blocks = { _text(item.get("id")): dict(item) for item in _list(self.body.get("circuit_blocks")) if isinstance(item, Mapping) and _text(item.get("id")) }
        self.circuit_components = [dict(item) for item in _list(self.body.get("circuit_components")) if isinstance(item, Mapping)]
        self.calculations: list[dict[str, Any]] = []
        self.findings: list[dict[str, Any]] = []
        self.erc_rule_results: list[dict[str, Any]] = []
        self._rule_statuses: dict[str, list[str]] = {"power": [], "logic": [], "calculation": []}

    def finding(self, code: str, severity: str, subject_type: str, subject_id: str, message: str, *, parts: Sequence[str] = (), nets: Sequence[str] = (), evidence_ids: Sequence[str] = (), metadata: Mapping[str, Any] | None = None) -> None:
        finding = to_primitive(ElectricalFinding(
            id=_stable_id("erc_finding", code, subject_id, message),
            code=code,
            severity=severity,
            subject_type=subject_type,
            subject_id=subject_id,
            message=message,
            evidence_ids=_unique(evidence_ids),
            traceability=_trace(self.body, component_ids=parts, net_ids=nets, evidence_ids=evidence_ids),
        ))
        if metadata:
            finding["metadata"] = deepcopy(dict(metadata))
        if nets:
            finding.setdefault("metadata", {})["affected_nets"] = _unique(nets)
        self.findings.append(finding)

    def calc(self, rule_id: str, equation: str, inputs: Mapping[str, dict[str, Any]], *, result_value: float | None, result_unit: str, result_dimension: str, limit: Mapping[str, Any] | None = None, margin: Mapping[str, Any] | None = None, status: str, parts: Sequence[str] = (), nets: Sequence[str] = (), evidence_ids: Sequence[str] = (), assumptions: Sequence[str] = (), kind: str = "electrical_check", category: str = "calculation") -> dict[str, Any]:
        cid = _stable_id("calc", rule_id, ",".join(sorted(_unique(parts))), ",".join(sorted(_unique(nets))), len(self.calculations))
        result = None if result_value is None else {"value": result_value, "unit": result_unit, "dimension": result_dimension}
        record = to_primitive(CalculationRecord(
            id=cid,
            kind=kind,
            expression=equation,
            inputs={key: deepcopy(value) for key, value in inputs.items()},
            result=result,
            unit=result_unit,
            status=status,
            traceability=_trace(self.body, component_ids=parts, net_ids=nets, evidence_ids=evidence_ids),
            calculation_id=cid,
            rule_id=rule_id,
            equation=equation,
            typed_inputs={key: deepcopy(value) for key, value in inputs.items()},
            units=result_unit,
            evidence_ids=_unique(evidence_ids),
            assumptions=_unique(assumptions),
            limit=deepcopy(dict(limit or {})),
            margin=deepcopy(dict(margin or {})),
            affected_parts=_unique(parts),
            affected_nets=_unique(nets),
            deterministic=True,
            overridable=False,
        ))
        self.calculations.append(record)
        self._rule_statuses.setdefault(category, []).append(status)
        self._rule_statuses["calculation"].append(status)
        return record

    def fail_from_calc(self, record: Mapping[str, Any], code: str, message: str, *, subject_id: str = "", severity: str = "blocker") -> None:
        self.finding(code, severity, "calculation", subject_id or _text(record.get("calculation_id") or record.get("id")), message,
                     parts=_list(record.get("affected_parts")), nets=_list(record.get("affected_nets")), evidence_ids=_list(record.get("evidence_ids")), metadata={"calculation_id": _text(record.get("calculation_id") or record.get("id")), "deterministic": True, "overridable": False})

    # ---------- power / ratings ----------
    def check_net_voltage(self) -> None:
        for net in self.nets:
            net_id = _text(net.get("id"))
            net_voltage = quantity_from_domain(net.get("voltage_domain"))
            if not net_voltage:
                continue
            for endpoint in _list(net.get("endpoints")):
                if not isinstance(endpoint, Mapping):
                    continue
                terminal = _mapping(self.terminals.get(_text(endpoint.get("physical_terminal_id"))))
                component_id = _text(endpoint.get("component_id"))
                if not terminal:
                    continue
                recommended = _mapping(terminal.get("recommended_operating_range"))
                absolute = _mapping(terminal.get("absolute_max"))
                max_value = recommended.get("voltage_max", recommended.get("max_voltage", recommended.get("max")))
                max_unit = recommended.get("unit") or recommended.get("voltage_unit") or "V"
                if max_value in (None, ""):
                    max_value = absolute.get("voltage_max", absolute.get("max_voltage", absolute.get("max")))
                    max_unit = absolute.get("unit") or absolute.get("voltage_unit") or "V"
                limit = try_quantity(max_value, max_unit, expected_dimension="voltage") if max_value not in (None, "") else None
                if not limit:
                    continue
                passed = net_voltage.value <= limit.value + 1e-12
                status = _PASS if passed else _FAIL
                evidence = _unique([terminal.get("evidence_id"), *_list(terminal.get("evidence_ids"))])
                rec = self.calc("ERC.VOLTAGE.MAX", "V_net <= V_terminal_max", {"net_voltage": _typed_input(net_voltage), "terminal_max": _typed_input(limit, evidence)}, result_value=net_voltage.value, result_unit="V", result_dimension="voltage", limit={"operator": "<=", **_typed_input(limit, evidence)}, margin=_margin(net_voltage, limit, "max"), status=status, parts=[component_id], nets=[net_id], evidence_ids=evidence, category="power", kind="voltage_margin")
                if not passed:
                    self.fail_from_calc(rec, "ERC.OVERVOLTAGE", f"{net_voltage.value:g} V on {net_id} exceeds the documented {limit.value:g} V terminal limit.", subject_id=_text(terminal.get("id")))

    def _component_current(self, component_id: str, keys: Sequence[str], *, dimension: str = "current") -> tuple[Quantity | None, dict[str, Any] | None]:
        return _fact_quantity(self.facts.get(component_id, []), keys, dimension)

    def check_power_net_currents(self) -> None:
        capacity_keys = ["source_continuous_current_capacity", "continuous_current_capacity", "output_current_max", "continuous_output_current", "current_capacity", "regulator_output_current_max"]
        peak_capacity_keys = ["source_peak_current_capacity", "peak_current_capacity", "output_peak_current_max", "peak_output_current"]
        load_keys = ["load_current", "current_draw", "input_current", "continuous_current", "required_current", "branch_current"]
        peak_load_keys = ["peak_current", "peak_current_draw", "stall_current", "motor_stall_current", "inrush_current"]
        for net in self.nets:
            if _token(net.get("net_class")) != "power" and _token(net.get("signal_type")) != "power":
                continue
            net_id = _text(net.get("id"))
            component_ids = _unique(ep.get("component_id") for ep in _list(net.get("endpoints")) if isinstance(ep, Mapping))
            if not quantity_from_domain(net.get("voltage_domain")):
                self.finding("ERC.POWER_VOLTAGE_UNKNOWN", "verification", "semantic_net", net_id, "Power rail is physical, but its authoritative voltage domain is still unavailable; voltage-dependent ERC remains verification-required.", parts=component_ids, nets=[net_id])
                self._rule_statuses["power"].append(_VERIFY); self._rule_statuses["calculation"].append(_VERIFY)
            sources: list[tuple[str, Quantity, dict[str, Any]]] = []
            loads: list[tuple[str, Quantity, dict[str, Any]]] = []
            peak_sources: list[tuple[str, Quantity, dict[str, Any]]] = []
            peak_loads: list[tuple[str, Quantity, dict[str, Any]]] = []
            for component_id in component_ids:
                q, fact = self._component_current(component_id, capacity_keys)
                if q and fact:
                    sources.append((component_id, q, fact))
                pq, pf = self._component_current(component_id, peak_capacity_keys)
                if pq and pf:
                    peak_sources.append((component_id, pq, pf))
                lq, lf = self._component_current(component_id, load_keys)
                if lq and lf and not q:
                    loads.append((component_id, lq, lf))
                plq, plf = self._component_current(component_id, peak_load_keys)
                if plq and plf and not pq:
                    peak_loads.append((component_id, plq, plf))
            if len(sources) > 1:
                protected = all(_fact_bool(self.facts.get(source_id, []), ["reverse_current_blocking", "backfeed_blocking", "ideal_diode_or"] ) is True for source_id, _, _ in sources)
                if not protected:
                    self.finding("ERC.POWER.BACKFEED_PATH", "verification", "semantic_net", net_id, "Multiple active sources share this power rail without documented reverse-current/backfeed blocking for every source.", parts=[item[0] for item in sources], nets=[net_id], evidence_ids=_fact_evidence(*[item[2] for item in sources]))
                    self._rule_statuses["power"].append(_VERIFY); self._rule_statuses["calculation"].append(_VERIFY)
            if loads and not sources:
                self.finding("ERC.SOURCE_CURRENT_CAPACITY_UNKNOWN", "verification", "semantic_net", net_id, "Loads are present on a physical power rail, but authoritative source-current capacity is unavailable; current-capacity ERC remains verification-required rather than failed.", parts=[item[0] for item in loads], nets=[net_id])
                self._rule_statuses["power"].append(_VERIFY)
                self._rule_statuses["calculation"].append(_VERIFY)
            elif sources and loads:
                capacity = sum(item[1].value for item in sources)
                demand = sum(item[1].value for item in loads)
                evidence = _unique([*(_fact_evidence(*[item[2] for item in sources])), *(_fact_evidence(*[item[2] for item in loads]))])
                q_capacity = Quantity(capacity, "current", "A", capacity, "A")
                q_demand = Quantity(demand, "current", "A", demand, "A")
                passed = demand <= capacity + 1e-12
                rec = self.calc("ERC.POWER.RAIL_CURRENT_SUM", "sum(I_load) <= sum(I_source_continuous)", {"load_current_sum": _typed_input(q_demand), "source_capacity_sum": _typed_input(q_capacity)}, result_value=demand, result_unit="A", result_dimension="current", limit={"operator": "<=", **_typed_input(q_capacity)}, margin=_margin(q_demand, q_capacity, "max"), status=_PASS if passed else _FAIL, parts=component_ids, nets=[net_id], evidence_ids=evidence, category="power", kind="rail_current")
                if not passed:
                    self.fail_from_calc(rec, "ERC.INSUFFICIENT_CURRENT_CAPACITY", f"Rail demand {demand:g} A exceeds documented continuous source capacity {capacity:g} A.", subject_id=net_id)
            if peak_loads and peak_sources:
                capacity = sum(item[1].value for item in peak_sources)
                demand = sum(item[1].value for item in peak_loads)
                q_capacity = Quantity(capacity, "current", "A", capacity, "A")
                q_demand = Quantity(demand, "current", "A", demand, "A")
                passed = demand <= capacity + 1e-12
                rec = self.calc("ERC.POWER.PEAK_CURRENT", "sum(I_peak_load) <= sum(I_peak_source)", {"peak_load_sum": _typed_input(q_demand), "peak_source_capacity": _typed_input(q_capacity)}, result_value=demand, result_unit="A", result_dimension="current", limit={"operator": "<=", **_typed_input(q_capacity)}, margin=_margin(q_demand, q_capacity, "max"), status=_PASS if passed else _FAIL, parts=component_ids, nets=[net_id], evidence_ids=_fact_evidence(*[item[2] for item in [*peak_sources, *peak_loads]]), category="power", kind="peak_current")
                if not passed:
                    self.fail_from_calc(rec, "ERC.PEAK_CURRENT_CAPACITY", f"Peak rail demand {demand:g} A exceeds documented peak source capacity {capacity:g} A.", subject_id=net_id)

    def check_component_rating_currents(self) -> None:
        required_keys = ["required_current", "branch_current", "load_current", "continuous_current", "current_draw"]
        rating_sets = [
            ("connector", ["connector_current_rating", "contact_current_rating"]),
            ("switch", ["switch_current_rating"]),
            ("fuse", ["fuse_current_rating"]),
            ("regulator", ["regulator_output_current_max", "output_current_max"]),
        ]
        for component_id, facts in self.facts.items():
            required, rf = _fact_quantity(facts, required_keys, "current")
            if not required:
                continue
            for kind, keys in rating_sets:
                rating, rating_fact = _fact_quantity(facts, keys, "current")
                if not rating:
                    continue
                passed = required.value <= rating.value + 1e-12
                evidence = _fact_evidence(rf, rating_fact)
                rec = self.calc(f"ERC.RATING.{kind.upper()}_CURRENT", "I_required <= I_rating", {"required_current": _typed_input(required, _fact_evidence(rf)), "current_rating": _typed_input(rating, _fact_evidence(rating_fact))}, result_value=required.value, result_unit="A", result_dimension="current", limit={"operator": "<=", **_typed_input(rating)}, margin=_margin(required, rating, "max"), status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=evidence, category="power", kind="current_rating")
                if not passed:
                    code = "ERC.CONNECTOR_CURRENT_RATING" if kind == "connector" else f"ERC.{kind.upper()}_CURRENT_RATING"
                    self.fail_from_calc(rec, code, f"Required current {required.value:g} A exceeds {kind} rating {rating.value:g} A.", subject_id=component_id)

    def check_dropout_and_losses(self) -> None:
        for component_id, facts in self.facts.items():
            vin, vin_f = _fact_quantity(facts, ["input_voltage", "vin", "regulator_input_voltage", "minimum_input_voltage"], "voltage")
            vout, vout_f = _fact_quantity(facts, ["output_voltage", "vout", "regulator_output_voltage", "output_voltage_target"], "voltage")
            dropout, drop_f = _fact_quantity(facts, ["dropout_voltage", "minimum_dropout_voltage", "required_headroom_voltage"], "voltage")
            iout, iout_f = _fact_quantity(facts, ["output_current", "load_current", "required_current", "regulator_output_current"], "current")
            if vin and vout and dropout:
                headroom = Quantity(vin.value - vout.value, "voltage", "V", vin.value - vout.value, "V")
                passed = headroom.value + 1e-12 >= dropout.value
                rec = self.calc("ERC.REGULATOR.DROPOUT", "V_in - V_out >= V_dropout", {"input_voltage": _typed_input(vin), "output_voltage": _typed_input(vout), "dropout_voltage": _typed_input(dropout)}, result_value=headroom.value, result_unit="V", result_dimension="voltage", limit={"operator": ">=", **_typed_input(dropout)}, margin=_margin(headroom, dropout, "min"), status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(vin_f, vout_f, drop_f), category="power", kind="regulator_dropout")
                if not passed:
                    self.fail_from_calc(rec, "ERC.REGULATOR_DROPOUT", f"Regulator headroom {headroom.value:g} V is below required dropout {dropout.value:g} V.", subject_id=component_id)
            if vin and vout and iout and vin.value >= vout.value:
                pd = (vin.value - vout.value) * iout.value
                pdq = Quantity(pd, "power", "W", pd, "W")
                assumptions = ["Linear-regulator dissipation model applies only when the selected regulator is linear/LDO."]
                part_text = " ".join([_text(self.parts_by_component.get(component_id, {}).get("part_type")), _text(self.parts_by_component.get(component_id, {}).get("selection_reason"))]).lower()
                is_linear = bool(re.search(r"\b(ldo|linear)\b", part_text)) or _fact_bool(facts, ["linear_regulator"]) is True
                if is_linear:
                    rec = self.calc("ERC.THERMAL.LINEAR_REGULATOR_DISSIPATION", "P_D=(V_in-V_out)*I_out", {"input_voltage": _typed_input(vin), "output_voltage": _typed_input(vout), "output_current": _typed_input(iout)}, result_value=pd, result_unit="W", result_dimension="power", status=_PASS, parts=[component_id], evidence_ids=_fact_evidence(vin_f, vout_f, iout_f), assumptions=assumptions, category="power", kind="power_dissipation")
                    theta, theta_f = _fact_quantity(facts, ["theta_ja", "junction_to_ambient_thermal_resistance"], "thermal_resistance")
                    if theta:
                        rise = pd * theta.value
                        self.calc("ERC.THERMAL.JUNCTION_RISE", "DeltaT=P_D*theta_JA", {"power_dissipation": _typed_input(pdq), "theta_ja": _typed_input(theta)}, result_value=rise, result_unit="C", result_dimension="temperature_delta", status=_PASS, parts=[component_id], evidence_ids=_fact_evidence(theta_f, vin_f, vout_f, iout_f), category="power", kind="thermal")
                    else:
                        self.finding("ERC.THERMAL_DATA_REQUIRED", "verification", "component", component_id, "Linear-regulator dissipation is calculable, but junction-rise verification requires documented thermal resistance or an equivalent thermal model.", parts=[component_id], evidence_ids=_fact_evidence(vin_f, vout_f, iout_f))
                        self._rule_statuses["power"].append(_VERIFY)
                        self._rule_statuses["calculation"].append(_VERIFY)

    def check_voltage_drop_and_efficiency(self) -> None:
        for component_id, facts in self.facts.items():
            current, cf = _fact_quantity(facts, ["branch_current", "current", "load_current", "current_draw"], "current")
            voltage, vf = _fact_quantity(facts, ["applied_voltage", "supply_voltage", "input_voltage", "voltage"], "voltage")
            if voltage and current:
                power = voltage.value * current.value
                self.calc("ERC.POWER.P_EQUALS_VI", "P=V*I", {"voltage": _typed_input(voltage), "current": _typed_input(current)}, result_value=power, result_unit="W", result_dimension="power", status=_PASS, parts=[component_id], evidence_ids=_fact_evidence(vf, cf), category="power", kind="power")
            resistance, rf = _fact_quantity(facts, ["path_resistance", "series_resistance", "resistance"], "resistance")
            if current and resistance:
                drop = current.value * resistance.value
                self.calc("ERC.POWER.VOLTAGE_DROP", "V_drop=I*R", {"current": _typed_input(current), "resistance": _typed_input(resistance)}, result_value=drop, result_unit="V", result_dimension="voltage", status=_PASS, parts=[component_id], evidence_ids=_fact_evidence(cf, rf), category="power", kind="voltage_drop")
            eff, ef = _fact_quantity(facts, ["efficiency"], "ratio")
            pin, pif = _fact_quantity(facts, ["input_power"], "power")
            pout, pof = _fact_quantity(facts, ["output_power"], "power")
            if eff:
                valid = 0 < eff.value <= 1.0
                rec = self.calc("ERC.POWER.EFFICIENCY", "0 < eta <= 1", {"efficiency": _typed_input(eff)}, result_value=eff.value, result_unit="ratio", result_dimension="ratio", limit={"min": 0.0, "max": 1.0, "unit": "ratio"}, status=_PASS if valid else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(ef), category="power", kind="efficiency")
                if not valid:
                    self.fail_from_calc(rec, "ERC.INVALID_EFFICIENCY", "Documented efficiency must be greater than 0 and no greater than 1.", subject_id=component_id)
            elif pin and pout and pin.value > 0:
                eta = pout.value / pin.value
                valid = eta <= 1.0 + 1e-12
                rec = self.calc("ERC.POWER.EFFICIENCY_DERIVED", "eta=P_out/P_in", {"input_power": _typed_input(pin), "output_power": _typed_input(pout)}, result_value=eta, result_unit="ratio", result_dimension="ratio", limit={"operator": "<=", "value": 1.0, "unit": "ratio", "dimension": "ratio"}, margin={"value": 1.0 - eta, "unit": "ratio", "dimension": "ratio"}, status=_PASS if valid else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(pif, pof), category="power", kind="efficiency")
                if not valid:
                    self.fail_from_calc(rec, "ERC.POWER_BALANCE_INVALID", "Derived output power exceeds input power.", subject_id=component_id)

    def check_resistors_and_capacitors(self) -> None:
        for component_id, facts in self.facts.items():
            resistance, rf = _fact_quantity(facts, ["resistance", "resistor_value"], "resistance")
            power_rating, prf = _fact_quantity(facts, ["power_rating", "resistor_power_rating"], "power")
            current, cf = _fact_quantity(facts, ["current", "branch_current", "resistor_current"], "current")
            voltage, vf = _fact_quantity(facts, ["applied_voltage", "voltage_across", "resistor_voltage"], "voltage")
            if resistance and power_rating and (current or voltage):
                if current:
                    p = current.value * current.value * resistance.value
                    equation = "P=I^2*R"
                    inputs = {"current": _typed_input(current), "resistance": _typed_input(resistance)}
                    evidence = _fact_evidence(cf, rf, prf)
                else:
                    assert voltage is not None
                    p = voltage.value * voltage.value / resistance.value
                    equation = "P=V^2/R"
                    inputs = {"voltage": _typed_input(voltage), "resistance": _typed_input(resistance)}
                    evidence = _fact_evidence(vf, rf, prf)
                actual = Quantity(p, "power", "W", p, "W")
                passed = p <= power_rating.value + 1e-12
                rec = self.calc("ERC.RESISTOR.POWER", equation, inputs, result_value=p, result_unit="W", result_dimension="power", limit={"operator": "<=", **_typed_input(power_rating)}, margin=_margin(actual, power_rating, "max"), status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=evidence, category="power", kind="resistor_power")
                if not passed:
                    self.fail_from_calc(rec, "ERC.RESISTOR_UNDERRATED", f"Calculated resistor dissipation {p:g} W exceeds documented rating {power_rating.value:g} W.", subject_id=component_id)
            cap_rating, crf = _fact_quantity(facts, ["capacitor_voltage_rating", "voltage_rating"], "voltage")
            cap_applied, caf = _fact_quantity(facts, ["capacitor_applied_voltage", "applied_voltage"], "voltage")
            if cap_rating and cap_applied:
                derating_fact = _best_fact(facts, ["capacitor_voltage_derating", "voltage_derating_factor"])
                derating = try_quantity(derating_fact.get("value"), derating_fact.get("unit") or "ratio", expected_dimension="ratio") if derating_fact else None
                usable = cap_rating.value * (derating.value if derating and 0 < derating.value <= 1 else 1.0)
                limit_q = Quantity(usable, "voltage", "V", usable, "V")
                passed = cap_applied.value <= usable + 1e-12
                rec = self.calc("ERC.CAPACITOR.VOLTAGE_DERATING", "V_applied <= V_rating*derating", {"applied_voltage": _typed_input(cap_applied), "voltage_rating": _typed_input(cap_rating), **({"derating": _typed_input(derating)} if derating else {})}, result_value=cap_applied.value, result_unit="V", result_dimension="voltage", limit={"operator": "<=", **_typed_input(limit_q)}, margin=_margin(cap_applied, limit_q, "max"), status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(caf, crf, derating_fact), assumptions=[] if derating else ["No additional derating factor was applied because none was documented."], category="power", kind="capacitor_rating")
                if not passed:
                    self.fail_from_calc(rec, "ERC.CAPACITOR_UNDERRATED", f"Applied capacitor voltage {cap_applied.value:g} V exceeds usable documented rating {usable:g} V.", subject_id=component_id)
            ripple_req, rreqf = _fact_quantity(facts, ["ripple_current_required"], "current")
            ripple_rating, rratf = _fact_quantity(facts, ["ripple_current_rating"], "current")
            if ripple_req and ripple_rating:
                passed = ripple_req.value <= ripple_rating.value + 1e-12
                rec = self.calc("ERC.CAPACITOR.RIPPLE_CURRENT", "I_ripple_required <= I_ripple_rating", {"required_ripple_current": _typed_input(ripple_req), "ripple_current_rating": _typed_input(ripple_rating)}, result_value=ripple_req.value, result_unit="A", result_dimension="current", limit={"operator": "<=", **_typed_input(ripple_rating)}, margin=_margin(ripple_req, ripple_rating, "max"), status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(rreqf, rratf), category="power", kind="capacitor_ripple")
                if not passed:
                    self.fail_from_calc(rec, "ERC.CAPACITOR_RIPPLE_CURRENT", "Required capacitor ripple current exceeds the documented ripple-current rating.", subject_id=component_id)

    # ---------- logic / buses ----------
    def _terminal_voltage_max(self, terminal_id: str) -> Quantity | None:
        terminal = _mapping(self.terminals.get(terminal_id))
        for source in [_mapping(terminal.get("recommended_operating_range")), _mapping(terminal.get("absolute_max"))]:
            value = source.get("voltage_max", source.get("max_voltage", source.get("max")))
            if value not in (None, ""):
                q = try_quantity(value, source.get("unit") or source.get("voltage_unit") or "V", expected_dimension="voltage")
                if q:
                    return q
        return None

    def check_logic_interfaces(self) -> None:
        for intent in self.intents:
            protocol = _token(intent.get("protocol"))
            interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
            source = _mapping(intent.get("source")); target = _mapping(intent.get("target"))
            source_component = _text(source.get("component_id")); target_component = _text(target.get("component_id"))
            src_domain = quantity_from_domain(source.get("voltage_domain")); dst_domain = quantity_from_domain(target.get("voltage_domain"))
            dst_max = self._terminal_voltage_max(_text(target.get("physical_terminal_id")))
            if src_domain and dst_max:
                passed = src_domain.value <= dst_max.value + 1e-12
                rec = self.calc("ERC.LOGIC.NOMINAL_VOLTAGE", "V_source <= V_input_max", {"source_logic_voltage": _typed_input(src_domain), "input_max_voltage": _typed_input(dst_max)}, result_value=src_domain.value, result_unit="V", result_dimension="voltage", limit={"operator": "<=", **_typed_input(dst_max)}, margin=_margin(src_domain, dst_max, "max"), status=_PASS if passed else _FAIL, parts=[source_component, target_component], evidence_ids=_unique([source.get("evidence_id"), target.get("evidence_id")]), category="logic", kind="logic_voltage")
                if not passed:
                    self.fail_from_calc(rec, "ERC.LOGIC_OVERVOLTAGE", f"Source logic level {src_domain.value:g} V exceeds target input limit {dst_max.value:g} V.", subject_id=interface_id)
            elif src_domain and dst_domain:
                # Nominal domains provide a useful deterministic incompatibility check,
                # but equal nominal values do not replace VIH/VIL evidence.
                if abs(src_domain.value - dst_domain.value) > max(0.4, 0.15 * dst_domain.value):
                    rec = self.calc("ERC.LOGIC.DOMAIN_COMPATIBILITY", "V_source_domain ~= V_target_domain", {"source_domain": _typed_input(src_domain), "target_domain": _typed_input(dst_domain)}, result_value=src_domain.value, result_unit="V", result_dimension="voltage", limit={"target": dst_domain.value, "unit": "V", "tolerance_rule": "max(0.4V,15%)"}, margin={"value": dst_domain.value-src_domain.value, "unit": "V", "dimension": "voltage"}, status=_FAIL, parts=[source_component,target_component], evidence_ids=_unique([source.get("evidence_id"), target.get("evidence_id")]), category="logic", kind="logic_voltage")
                    self.fail_from_calc(rec, "ERC.LOGIC_DOMAIN_MISMATCH", f"Nominal logic domains {src_domain.value:g} V and {dst_domain.value:g} V are not directly compatible without documented translation.", subject_id=interface_id)
            sfacts = self.facts.get(source_component, []); tfacts = self.facts.get(target_component, [])
            voh, vohf = _fact_quantity(sfacts, ["voh_min", "output_high_voltage_min"], "voltage")
            vol, volf = _fact_quantity(sfacts, ["vol_max", "output_low_voltage_max"], "voltage")
            vih, vihf = _fact_quantity(tfacts, ["vih_min", "input_high_voltage_min"], "voltage")
            vil, vilf = _fact_quantity(tfacts, ["vil_max", "input_low_voltage_max"], "voltage")
            if voh and vih:
                passed = voh.value + 1e-12 >= vih.value
                rec = self.calc("ERC.LOGIC.VOH_VIH", "VOH_min >= VIH_min", {"voh_min": _typed_input(voh), "vih_min": _typed_input(vih)}, result_value=voh.value, result_unit="V", result_dimension="voltage", limit={"operator": ">=", **_typed_input(vih)}, margin=_margin(voh, vih, "min"), status=_PASS if passed else _FAIL, parts=[source_component,target_component], evidence_ids=_fact_evidence(vohf,vihf), category="logic", kind="logic_threshold")
                if not passed:
                    self.fail_from_calc(rec, "ERC.VOH_VIH_INCOMPATIBLE", "Source VOH(min) does not meet target VIH(min).", subject_id=interface_id)
            if vol and vil:
                passed = vol.value <= vil.value + 1e-12
                rec = self.calc("ERC.LOGIC.VOL_VIL", "VOL_max <= VIL_max", {"vol_max": _typed_input(vol), "vil_max": _typed_input(vil)}, result_value=vol.value, result_unit="V", result_dimension="voltage", limit={"operator": "<=", **_typed_input(vil)}, margin=_margin(vol, vil, "max"), status=_PASS if passed else _FAIL, parts=[source_component,target_component], evidence_ids=_fact_evidence(volf,vilf), category="logic", kind="logic_threshold")
                if not passed:
                    self.fail_from_calc(rec, "ERC.VOL_VIL_INCOMPATIBLE", "Source VOL(max) exceeds target VIL(max).", subject_id=interface_id)
            if protocol in {"uart", "serial", "spi"} and not ((voh and vih) and (vol and vil)) and not (src_domain and dst_max):
                self.finding("ERC.LOGIC_THRESHOLDS_REQUIRED", "verification", "interface_intent", interface_id, "Nominal logic domains are not enough for release; documented VOH/VOL versus VIH/VIL limits or an equivalent target input range are required.", parts=[source_component, target_component])
                self._rule_statuses["logic"].append(_VERIFY); self._rule_statuses["calculation"].append(_VERIFY)
            sdir = _token(source.get("direction")); tdir = _token(target.get("direction"))
            if protocol in {"uart", "serial"} and sdir and tdir and not (sdir in {"output","tx","bidirectional"} and tdir in {"input","rx","bidirectional"}):
                self.finding("ERC.UART_DIRECTION", "blocker", "interface_intent", interface_id, "UART physical direction is incompatible; source must drive and target must receive.", parts=[source_component,target_component])
                self._rule_statuses["logic"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)
            if protocol == "spi":
                src_role = _token(source.get("logical_role")); tgt_role = _token(target.get("logical_role"))
                if any(x in src_role for x in ["mosi","sck","cs","chip_select"]) and sdir not in {"output","bidirectional"}:
                    self.finding("ERC.SPI_DIRECTION", "blocker", "interface_intent", interface_id, "SPI controller-driven signal is not allocated to an output-capable source terminal.", parts=[source_component])
                    self._rule_statuses["logic"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)
                if "miso" in src_role and sdir not in {"input","bidirectional"} and "controller" in src_role:
                    self.finding("ERC.SPI_DIRECTION", "blocker", "interface_intent", interface_id, "SPI MISO controller endpoint must be input-capable.", parts=[source_component])
                    self._rule_statuses["logic"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)

    def _blocks_for_interface(self, interface_id: str) -> list[dict[str, Any]]:
        return [block for block in self.blocks.values() if interface_id in _list(block.get("architecture_interface_ids"))]

    def _support_for_blocks(self, blocks: Sequence[Mapping[str, Any]], role_tokens: Sequence[str]) -> list[dict[str, Any]]:
        ids = {_text(block.get("id")) for block in blocks}
        wanted = [_token(x) for x in role_tokens]
        return [item for item in self.circuit_components if _text(item.get("circuit_block_id")) in ids and any(token in _token(item.get("role")) or token in _token(item.get("metadata")) for token in wanted)]

    def check_open_drain_and_i2c(self) -> None:
        for intent in self.intents:
            protocol = _token(intent.get("protocol"))
            metadata = _mapping(intent.get("metadata"))
            open_drain = protocol in {"i2c", "iic"} or metadata.get("open_drain") is True or _token(metadata.get("electrical_mode")) == "open_drain"
            if not open_drain:
                continue
            interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
            blocks = self._blocks_for_interface(interface_id)
            pullups = self._support_for_blocks(blocks, ["pullup", "pull_up"])
            if not pullups:
                self.finding("ERC.OPEN_DRAIN_PULLUP_MISSING", "blocker", "interface_intent", interface_id, "Open-drain/I2C bus has no canonical pull-up support component.", parts=[_text(_mapping(intent.get("source")).get("component_id")), _text(_mapping(intent.get("target")).get("component_id"))])
                self._rule_statuses["logic"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)
                continue
            if protocol not in {"i2c", "iic"}:
                continue
            involved = _unique([_text(_mapping(intent.get("source")).get("component_id")), _text(_mapping(intent.get("target")).get("component_id"))])
            combined_facts = [fact for cid in involved for fact in self.facts.get(cid, [])]
            cap, capf = _fact_quantity(combined_facts, ["i2c_bus_capacitance", "bus_capacitance"], "capacitance")
            tr, trf = _fact_quantity(combined_facts, ["i2c_rise_time_target", "rise_time_target", "maximum_rise_time"], "time")
            sink, sinkf = _fact_quantity(combined_facts, ["i2c_sink_current", "sink_current", "iol_max"], "current")
            vol, volf = _fact_quantity(combined_facts, ["i2c_vol_max", "vol_max", "output_low_voltage_max"], "voltage")
            vdd, vddf = _fact_quantity(combined_facts, ["i2c_bus_voltage", "logic_voltage", "vdd"], "voltage")
            if not all([cap, tr, sink, vol, vdd]):
                self.finding("ERC.I2C_PULLUP_DATA_REQUIRED", "verification", "interface_intent", interface_id, "I2C pull-up exists, but bus capacitance, rise-time target, sink-current capability, VOL(max), and bus voltage are required to calculate valid resistance bounds.", parts=involved)
                self._rule_statuses["logic"].append(_VERIFY); self._rule_statuses["calculation"].append(_VERIFY)
                continue
            assert cap and tr and sink and vol and vdd
            if cap.value <= 0 or sink.value <= 0 or vdd.value <= vol.value:
                self.finding("ERC.I2C_PULLUP_INPUT_INVALID", "blocker", "interface_intent", interface_id, "I2C pull-up bound inputs are physically invalid.", parts=involved)
                self._rule_statuses["logic"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)
                continue
            rmax = tr.value / (0.8473 * cap.value)
            rmin = (vdd.value - vol.value) / sink.value
            inputs = {"bus_capacitance": _typed_input(cap), "rise_time_target": _typed_input(tr), "sink_current": _typed_input(sink), "vol_max": _typed_input(vol), "bus_voltage": _typed_input(vdd)}
            rec = self.calc("ERC.I2C.PULLUP_BOUNDS", "R_min=(Vdd-VOLmax)/IOL; R_max=t_r/(0.8473*C_bus)", inputs, result_value=rmax, result_unit="ohm", result_dimension="resistance", limit={"min_ohm": rmin, "max_ohm": rmax, "unit": "ohm", "dimension": "resistance"}, margin={}, status=_PASS if rmin <= rmax else _FAIL, parts=involved, evidence_ids=_fact_evidence(capf,trf,sinkf,volf,vddf), category="logic", kind="i2c_pullup_bounds")
            if rmin > rmax:
                self.fail_from_calc(rec, "ERC.I2C_NO_VALID_PULLUP_RANGE", "Documented I2C electrical limits produce no valid pull-up resistance range.", subject_id=interface_id)
                continue
            for pullup in pullups:
                rq = try_quantity(pullup.get("value"), pullup.get("unit"), expected_dimension="resistance")
                if not rq:
                    self.finding("ERC.I2C_PULLUP_VALUE_UNRESOLVED", "blocker", "circuit_component", _text(pullup.get("id")), "I2C pull-up resistance is unresolved; electrical compatibility cannot be released.", parts=involved)
                    self._rule_statuses["logic"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)
                    continue
                passed = rmin - 1e-9 <= rq.value <= rmax + 1e-9
                margin_value = min(rq.value-rmin, rmax-rq.value)
                check = self.calc("ERC.I2C.PULLUP_VALUE", "R_min <= R_pullup <= R_max", {"pullup_resistance": _typed_input(rq), **inputs}, result_value=rq.value, result_unit="ohm", result_dimension="resistance", limit={"min_ohm": rmin, "max_ohm": rmax, "unit": "ohm", "dimension": "resistance"}, margin={"value": margin_value, "unit": "ohm", "dimension": "resistance"}, status=_PASS if passed else _FAIL, parts=involved, evidence_ids=_unique([*_fact_evidence(capf,trf,sinkf,volf,vddf), *_list(pullup.get("evidence_ids"))]), category="logic", kind="i2c_pullup")
                if not passed:
                    self.fail_from_calc(check, "ERC.I2C_PULLUP_OUT_OF_RANGE", f"I2C pull-up {rq.value:g} ohm is outside calculated range {rmin:g}..{rmax:g} ohm.", subject_id=_text(pullup.get("id")))

    def check_differential_and_fanout(self) -> None:
        for intent in self.intents:
            protocol = _token(intent.get("protocol"))
            interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
            if protocol in {"can", "canbus", "rs485", "rs_485"}:
                matching = [net for net in self.nets if interface_id in _list(net.get("architecture_interface_ids"))]
                if matching and not all(_token(net.get("signal_type")) in {"differential", "differential_pair", "signal"} for net in matching):
                    self.finding("ERC.DIFFERENTIAL_SEMANTICS", "blocker", "interface_intent", interface_id, "CAN/RS-485 interface lost differential electrical semantics in the semantic netlist.")
                    self._rule_statuses["logic"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)
        by_source: dict[str, int] = {}
        for intent in self.intents:
            source = _mapping(intent.get("source")); sid = _text(source.get("component_id"))
            if sid:
                by_source[sid] = by_source.get(sid, 0) + 1
        for component_id, count in by_source.items():
            maxq, fact = _fact_quantity(self.facts.get(component_id, []), ["max_fanout", "maximum_fanout"], "ratio")
            if maxq:
                passed = count <= maxq.value + 1e-12
                rec = self.calc("ERC.LOGIC.FANOUT", "fanout <= max_fanout", {"fanout": _typed_scalar(count), "max_fanout": _typed_input(maxq)}, result_value=float(count), result_unit="ratio", result_dimension="ratio", limit={"operator": "<=", **_typed_input(maxq)}, margin={"value": maxq.value-count, "unit": "ratio", "dimension": "ratio"}, status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(fact), category="logic", kind="fanout")
                if not passed:
                    self.fail_from_calc(rec, "ERC.BUS_FANOUT", f"Fanout {count} exceeds documented maximum {maxq.value:g}.", subject_id=component_id)

    # ---------- analog / protection / drivers ----------
    def check_analog_calculations(self) -> None:
        for component_id, facts in self.facts.items():
            vin, vif = _fact_quantity(facts, ["divider_input_voltage", "analog_input_voltage", "source_voltage"], "voltage")
            rt, rtf = _fact_quantity(facts, ["divider_top_resistance", "r_top"], "resistance")
            rb, rbf = _fact_quantity(facts, ["divider_bottom_resistance", "r_bottom"], "resistance")
            adcmax, adcf = _fact_quantity(facts, ["adc_max_voltage", "adc_full_scale_voltage", "adc_input_max_voltage"], "voltage")
            if vin and rt and rb:
                vout = vin.value * rb.value / (rt.value + rb.value)
                passed = not adcmax or vout <= adcmax.value + 1e-12
                rec = self.calc("ERC.ADC.DIVIDER_OUTPUT", "V_out=V_in*R_bottom/(R_top+R_bottom)", {"input_voltage": _typed_input(vin), "r_top": _typed_input(rt), "r_bottom": _typed_input(rb)}, result_value=vout, result_unit="V", result_dimension="voltage", limit={"operator": "<=", **_typed_input(adcmax)} if adcmax else {}, margin=_margin(Quantity(vout,"voltage","V",vout,"V"),adcmax,"max") if adcmax else {}, status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(vif,rtf,rbf,adcf), category="calculation", kind="adc_divider")
                if not passed:
                    self.fail_from_calc(rec, "ERC.ADC_RANGE", "Resistor divider output exceeds documented ADC input range.", subject_id=component_id)
            supply, sf = _fact_quantity(facts, ["current_limit_supply_voltage", "led_supply_voltage"], "voltage")
            forward, ff = _fact_quantity(facts, ["forward_voltage", "led_forward_voltage"], "voltage")
            resistor, rlf = _fact_quantity(facts, ["current_limit_resistance"], "resistance")
            if supply and forward and resistor and supply.value > forward.value:
                current = (supply.value-forward.value)/resistor.value
                self.calc("ERC.RESISTOR.CURRENT_LIMIT", "I=(V_supply-V_forward)/R", {"supply_voltage": _typed_input(supply), "forward_voltage": _typed_input(forward), "resistance": _typed_input(resistor)}, result_value=current, result_unit="A", result_dimension="current", status=_PASS, parts=[component_id], evidence_ids=_fact_evidence(sf,ff,rlf), category="calculation", kind="current_limit")
            r, rf = _fact_quantity(facts, ["rc_resistance", "filter_resistance"], "resistance")
            c, cf = _fact_quantity(facts, ["rc_capacitance", "filter_capacitance"], "capacitance")
            if r and c and r.value > 0 and c.value > 0:
                fc = 1/(2*math.pi*r.value*c.value)
                self.calc("ERC.RC.CUTOFF", "f_c=1/(2*pi*R*C)", {"resistance": _typed_input(r), "capacitance": _typed_input(c)}, result_value=fc, result_unit="Hz", result_dimension="frequency", status=_PASS, parts=[component_id], evidence_ids=_fact_evidence(rf,cf), category="calculation", kind="rc_cutoff")

    def check_drivers_and_protection(self) -> None:
        # Driver-to-load current compatibility from interface topology.
        for intent in self.intents:
            src = _mapping(intent.get("source")); dst = _mapping(intent.get("target"))
            sc = _text(src.get("component_id")); dc = _text(dst.get("component_id")); interface_id = _text(intent.get("architecture_interface_id") or intent.get("id"))
            driver_current, dcf = _fact_quantity(self.facts.get(sc, []), ["driver_current_max", "driver_continuous_current", "output_current_max", "continuous_current_capacity"], "current")
            motor_peak, mpf = _fact_quantity(self.facts.get(dc, []), ["motor_stall_current", "stall_current", "peak_current", "peak_current_draw"], "current")
            if driver_current and motor_peak:
                passed = motor_peak.value <= driver_current.value + 1e-12
                rec = self.calc("ERC.DRIVER.CURRENT_MARGIN", "I_load_peak <= I_driver_rating", {"load_peak_current": _typed_input(motor_peak), "driver_current_rating": _typed_input(driver_current)}, result_value=motor_peak.value, result_unit="A", result_dimension="current", limit={"operator": "<=", **_typed_input(driver_current)}, margin=_margin(motor_peak,driver_current,"max"), status=_PASS if passed else _FAIL, parts=[sc,dc], evidence_ids=_fact_evidence(dcf,mpf), category="power", kind="driver_current")
                if not passed:
                    self.fail_from_calc(rec, "ERC.MOTOR_DRIVER_CURRENT", f"Load stall/peak current {motor_peak.value:g} A exceeds driver rating {driver_current.value:g} A.", subject_id=interface_id)
        for component_id, facts in self.facts.items():
            load_voltage, lvf = _fact_quantity(facts, ["load_voltage", "motor_voltage", "driver_output_voltage"], "voltage")
            max_voltage, mvf = _fact_quantity(facts, ["driver_voltage_max", "output_voltage_max", "maximum_load_voltage"], "voltage")
            if load_voltage and max_voltage:
                passed = load_voltage.value <= max_voltage.value + 1e-12
                rec = self.calc("ERC.DRIVER.VOLTAGE_MARGIN", "V_load <= V_driver_max", {"load_voltage": _typed_input(load_voltage), "driver_voltage_max": _typed_input(max_voltage)}, result_value=load_voltage.value, result_unit="V", result_dimension="voltage", limit={"operator":"<=", **_typed_input(max_voltage)}, margin=_margin(load_voltage,max_voltage,"max"), status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(lvf,mvf), category="power", kind="driver_voltage")
                if not passed:
                    self.fail_from_calc(rec, "ERC.DRIVER_VOLTAGE_MARGIN", "Load voltage exceeds documented driver voltage rating.", subject_id=component_id)
            gate_drive, gdf = _fact_quantity(facts, ["gate_drive_voltage", "vgs_drive"], "voltage")
            gate_min, gmf = _fact_quantity(facts, ["gate_drive_min_voltage", "rds_on_test_gate_voltage", "vgs_required"], "voltage")
            if gate_drive and gate_min:
                passed = gate_drive.value + 1e-12 >= gate_min.value
                rec = self.calc("ERC.MOSFET.GATE_DRIVE", "V_gate_drive >= V_gate_required", {"gate_drive_voltage": _typed_input(gate_drive), "required_gate_voltage": _typed_input(gate_min)}, result_value=gate_drive.value, result_unit="V", result_dimension="voltage", limit={"operator":">=", **_typed_input(gate_min)}, margin=_margin(gate_drive,gate_min,"min"), status=_PASS if passed else _FAIL, parts=[component_id], evidence_ids=_fact_evidence(gdf,gmf), category="logic", kind="mosfet_gate_drive")
                if not passed:
                    self.fail_from_calc(rec, "ERC.MOSFET_GATE_DRIVE", "MOSFET gate drive is below the documented voltage required for the selected RDS(on)/current condition.", subject_id=component_id)
            rds, rdsf = _fact_quantity(facts, ["rds_on", "drain_source_on_resistance"], "resistance")
            current, cf = _fact_quantity(facts, ["drain_current", "load_current", "required_current"], "current")
            if rds and current:
                loss = current.value*current.value*rds.value
                self.calc("ERC.MOSFET.CONDUCTION_LOSS", "P_cond=I^2*RDS(on)", {"current": _typed_input(current), "rds_on": _typed_input(rds)}, result_value=loss, result_unit="W", result_dimension="power", status=_PASS, parts=[component_id], evidence_ids=_fact_evidence(rdsf,cf), category="power", kind="driver_conduction_loss")
            inductive = _fact_bool(facts, ["inductive_load", "flyback_required"])
            text = " ".join([_text(self.parts_by_component.get(component_id, {}).get("part_type")), _text(self.parts_by_component.get(component_id, {}).get("exact_part")), _text(self.parts_by_component.get(component_id, {}).get("selection_reason"))]).lower()
            if inductive is True or re.search(r"\b(relay|solenoid|coil)\b", text):
                owned_blocks = {_text(block.get("id")) for block in self.blocks.values() if _text(block.get("owner_component_id")) == component_id}
                flyback = [item for item in self.circuit_components if _text(item.get("circuit_block_id")) in owned_blocks and any(token in _token(item.get("role")) for token in ["flyback","clamp","freewheel"])]
                integrated = _fact_bool(facts, ["integrated_flyback", "integrated_clamp"])
                if not flyback and integrated is not True:
                    self.finding("ERC.FLYBACK_MISSING", "blocker", "component", component_id, "Inductive load requires a documented flyback/clamp path; none is present and no integrated clamp is evidenced.", parts=[component_id])
                    self._rule_statuses["power"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)
            tvs_required = _fact_bool(facts, ["tvs_required", "transient_protection_required"])
            if tvs_required is True:
                owned_blocks = {_text(block.get("id")) for block in self.blocks.values() if _text(block.get("owner_component_id")) == component_id}
                tvs = [item for item in self.circuit_components if _text(item.get("circuit_block_id")) in owned_blocks and any(token in _token(item.get("role")) for token in ["tvs","transient_voltage","esd"])]
                if not tvs:
                    self.finding("ERC.TVS_MISSING", "blocker", "component", component_id, "Documented transient-protection obligation requires a TVS/protection component, but none is present in the owning CircuitBlock.", parts=[component_id])
                    self._rule_statuses["power"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)
            reverse_required = _fact_bool(facts, ["reverse_polarity_protection_required", "reverse_polarity_required"])
            if reverse_required is True:
                owned_blocks = {_text(block.get("id")) for block in self.blocks.values() if _text(block.get("owner_component_id")) == component_id}
                reverse_parts = [item for item in self.circuit_components if _text(item.get("circuit_block_id")) in owned_blocks and any(token in _token(item.get("role")) for token in ["reverse_polarity", "ideal_diode", "polarity_protection"])]
                if not reverse_parts:
                    self.finding("ERC.REVERSE_POLARITY_PROTECTION_MISSING", "blocker", "component", component_id, "Documented reverse-polarity protection obligation is not realized by the owning CircuitBlock.", parts=[component_id])
                    self._rule_statuses["power"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)

    def check_returns(self) -> None:
        powered: set[str] = set(); returned: set[str] = set()
        for net in self.nets:
            cls = _token(net.get("net_class")); sig = _token(net.get("signal_type")); roles = {_token(x) for x in _list(net.get("logical_roles"))}
            comps = {_text(ep.get("component_id")) for ep in _list(net.get("endpoints")) if isinstance(ep, Mapping) and _text(ep.get("component_id"))}
            if cls == "power" or sig == "power" or roles & {"vcc","vdd","vin","vout","power","supply"}:
                powered |= comps
            if cls in {"gnd","return","ground"} or sig == "return" or roles & {"gnd","ground","return","vss"}:
                returned |= comps
        for component_id in sorted(powered-returned):
            role = next((item for item in _list(self.body.get("implementation_roles")) if isinstance(item, Mapping) and _text(item.get("component_id")) == component_id), {})
            if _token(_mapping(role).get("implementation_class")) == "mechanical_only":
                continue
            self.finding("ERC.MISSING_RETURN", "blocker", "component", component_id, "Component is connected to a power rail but has no canonical return/ground SemanticNet path.", parts=[component_id])
            self._rule_statuses["power"].append(_FAIL); self._rule_statuses["calculation"].append(_FAIL)

    def _record_rule_family(self, rule_family: str, status: str, *, executed: bool, applicable: bool, missing_prerequisites: Sequence[str] = (), calculation_ids: Sequence[str] = (), finding_ids: Sequence[str] = ()) -> None:
        self.erc_rule_results.append({
            "rule_family": rule_family,
            "status": status,
            "executed": executed,
            "applicable": applicable,
            "declared_prerequisites": list(ERC_RULE_PREREQUISITES.get(rule_family, ())),
            "missing_prerequisites": _unique(missing_prerequisites),
            "calculation_ids": _unique(calculation_ids),
            "finding_ids": _unique(finding_ids),
            "deterministic": True,
            "overridable": False,
        })

    def _run_rule_family(self, rule_family: str, fn, *, applicable: bool = True) -> None:
        if not applicable:
            self._record_rule_family(rule_family, _NOT_APPLICABLE, executed=False, applicable=False)
            return
        if not semantic_netlist_authoritative(self.body):
            self._record_rule_family(rule_family, _PENDING, executed=False, applicable=True, missing_prerequisites=["semantic_netlist"])
            return
        before_calcs = len(self.calculations)
        before_findings = len(self.findings)
        fn()
        new_calcs = self.calculations[before_calcs:]
        new_findings = self.findings[before_findings:]
        calc_statuses = [_token(item.get("status")) for item in new_calcs]
        finding_classes = [_token(item.get("classification") or item.get("severity")) for item in new_findings]
        if _FAIL in calc_statuses or any(item in {"blocker", "error"} for item in finding_classes):
            status = _FAIL
        elif _VERIFY in calc_statuses or any(item in {"verification", "verification_required"} for item in finding_classes):
            status = _VERIFY
        elif new_calcs or new_findings:
            status = _PASS
        else:
            status = _NOT_APPLICABLE
        self._record_rule_family(
            rule_family, status, executed=True, applicable=True,
            calculation_ids=[item.get("calculation_id") or item.get("id") for item in new_calcs],
            finding_ids=[item.get("id") for item in new_findings],
        )

    def run(self) -> dict[str, Any]:
        has_power_net = any(_token(net.get("net_class")) == "power" or _token(net.get("signal_type")) == "power" for net in self.nets)
        has_logic = any(_token(intent.get("protocol")) in {"uart", "serial", "spi", "i2c", "iic", "can", "canbus", "rs485", "rs_485", "usb", "open_drain", "one_wire", "1_wire"} for intent in self.intents)
        families = [
            ("net_voltage", self.check_net_voltage, has_power_net or bool(self.nets)),
            ("power_current", self.check_power_net_currents, has_power_net),
            ("component_current", self.check_component_rating_currents, bool(self.parts)),
            ("regulator", self.check_dropout_and_losses, bool(self.parts)),
            ("voltage_drop_efficiency", self.check_voltage_drop_and_efficiency, bool(self.parts)),
            ("resistor_capacitor", self.check_resistors_and_capacitors, bool(self.parts)),
            ("logic_interface", self.check_logic_interfaces, has_logic),
            ("open_drain_i2c", self.check_open_drain_and_i2c, any(_token(intent.get("protocol")) in {"i2c", "iic", "open_drain", "open_collector"} for intent in self.intents)),
            ("differential_fanout", self.check_differential_and_fanout, has_logic),
            ("analog", self.check_analog_calculations, bool(self.parts)),
            ("driver_protection", self.check_drivers_and_protection, bool(self.parts)),
            ("returns", self.check_returns, has_power_net),
        ]
        for rule_family, fn, applicable in families:
            self._run_rule_family(rule_family, fn, applicable=applicable)
        return self.finalize()

    def _gate(self, gate_id: str, statuses: Sequence[str], *, prerequisite: bool | None = None, pending_on_prerequisite: bool = False, applicable: bool = True, fail_codes: Sequence[str] = (), verification_codes: Sequence[str] = (), description: str = "") -> dict[str, Any]:
        relevant_findings = [item for item in self.findings if _text(item.get("code")) in fail_codes or _text(item.get("code")) in verification_codes]
        if prerequisite is False:
            status = _PENDING if pending_on_prerequisite else _FAIL
        elif not applicable:
            status = _NOT_APPLICABLE
        elif _FAIL in statuses or any(_text(item.get("code")) in fail_codes and _token(item.get("severity")) in {"blocker","error"} for item in relevant_findings):
            status = _FAIL
        elif _VERIFY in statuses or any(_text(item.get("code")) in verification_codes for item in relevant_findings):
            status = _VERIFY
        else:
            status = _PASS
        return {
            "gate_id": gate_id,
            "status": status,
            "passed": status == _PASS,
            "deterministic": True,
            "overridable": False,
            "description": description,
            "calculation_ids": _unique(item.get("calculation_id") for item in self.calculations if _text(item.get("status")) in statuses),
            "finding_ids": _unique(item.get("id") for item in relevant_findings),
        }

    def finalize(self) -> dict[str, Any]:
        existing_findings = [dict(item) for item in _list(self.body.get("findings")) if isinstance(item, Mapping) and not _text(item.get("code")).startswith("ERC.")]
        existing_calcs = [dict(item) for item in _list(self.body.get("calculation_records")) if isinstance(item, Mapping) and not _text(item.get("rule_id")).startswith("ERC.")]
        semantic_integrity = validate_semantic_netlist(self.body)
        semantic_fail = bool(semantic_integrity)
        # Preserve validator output as deterministic findings too.
        for item in semantic_integrity:
            self.finding(_text(item.get("code")) or "ERC.NETLIST_INTEGRITY", "blocker", "semantic_net", _text(item.get("subject_id")), _text(item.get("message")) or "Semantic netlist integrity failure.")

        support_fail = any(code.startswith("SUPPORT.") and _token(item.get("classification") or item.get("severity")) == "blocker" for item in existing_findings for code in [_text(item.get("code"))])
        terminal_fail = any(code.startswith("PHYSICAL_TERMINAL.") and _token(item.get("classification") or item.get("severity")) == "blocker" for item in existing_findings for code in [_text(item.get("code"))])
        semantic_existing_fail = any(code.startswith("SEMANTIC_NETLIST.") and _token(item.get("classification") or item.get("severity")) == "blocker" for item in existing_findings for code in [_text(item.get("code"))])

        parts_ready = self.body.get("schematic_parts_ready") is True or self.body.get("parts_ready") is True
        part_status = _token(self.body.get("part_resolution_status"))
        part_blocker = any(
            _text(item.get("code")) == "PART_RESOLUTION.UNRESOLVED"
            and _token(item.get("classification") or item.get("severity")) == "blocker"
            for item in existing_findings
        )
        part_summary = _mapping(self.body.get("part_resolution_summary"))
        unresolved_part_ids = {
            _text(value) for value in [
                *_list(part_summary.get("unresolved_component_ids")),
                *_list(part_summary.get("evidence_incomplete_component_ids")),
            ] if _text(value)
        }
        explicit_part_wait_ids = {
            _text(value) for value in [
                *_list(part_summary.get("waiting_for_user_decision_component_ids")),
                *_list(part_summary.get("waiting_for_external_evidence_component_ids")),
            ] if _text(value)
        }
        # Incomplete implementation evidence is actionable by default. It only
        # becomes a non-failing wait state when every unresolved required part is
        # explicitly marked as waiting for a user decision or external evidence.
        part_verification_wait = bool(
            unresolved_part_ids
            and unresolved_part_ids.issubset(explicit_part_wait_ids)
            and not part_blocker
        )
        terminals_ready = bool(self.body.get("terminal_wiring_ready") is True or (_token(self.body.get("terminal_resolution_status")) == "terminals_resolved" and not terminal_fail))
        support_ready = bool(self.body.get("support_ready") is True and not support_fail)
        semantic_ready = bool(self.body.get("semantic_netlist_ready") is True and not semantic_fail and not semantic_existing_fail)
        terminal_verification_wait = any(
            _text(item.get("code")) in {"PHYSICAL_TERMINAL.CATALOG_EVIDENCE_REQUIRED", "PHYSICAL_TERMINAL.DESIGN_DECISION_REQUIRED"}
            and _token(item.get("classification") or item.get("severity")) in {"verification", "verification_required"}
            for item in existing_findings
        )
        support_verification_wait = any(
            _text(item.get("code")) == "SUPPORT.PROVISIONAL_VALUE"
            and _token(item.get("classification") or item.get("severity")) in {"verification", "verification_required"}
            for item in existing_findings
        )

        # Compatibility review is a separate non-overridable deterministic gate.
        # Legacy/manual revisions that do not opt into the new contract remain
        # compatible; every production ElectricalDesignRevision created by
        # realization.py sets compatibility_review_required=True.
        compatibility_required = self.body.get("compatibility_review_required") is True
        compatibility_ready = self.body.get("compatibility_review_ready") is True

        # Downstream gates are pending when authority is missing. Rules that do
        # not apply to this design are explicit not_applicable rather than fake
        # passes. Neither state is an engineering failure.
        compatibility_gates = ([
            self._gate(
                "implementation_compatibility_gate",
                [],
                prerequisite=compatibility_ready,
                pending_on_prerequisite=not compatibility_ready,
                applicable=True,
                description="Concrete selected implementations satisfy deterministic cross-component electrical/interface compatibility checks and all permitted localized repairs are revalidated.",
            )
        ] if compatibility_required else [])
        gates = [
            *compatibility_gates,
            self._gate(
                "part_resolution_gate",
                [_VERIFY] if part_verification_wait else [],
                prerequisite=None if part_verification_wait else parts_ready,
                description="All required primary electrical implementations have an authoritative electrical contract sufficient for schematic realization.",
            ),
            self._gate(
                "pin_resolution_gate",
                [_VERIFY] if parts_ready and not terminals_ready and terminal_verification_wait and not terminal_fail else [],
                prerequisite=(None if parts_ready and not terminals_ready and terminal_verification_wait and not terminal_fail else (terminals_ready if parts_ready else False)),
                pending_on_prerequisite=not parts_ready,
                description="All required physical endpoints are resolved from authoritative terminal catalogs.",
            ),
            self._gate(
                "support_network_gate",
                [_VERIFY] if terminals_ready and not support_ready and support_verification_wait and not support_fail else [],
                prerequisite=(None if terminals_ready and not support_ready and support_verification_wait and not support_fail else (support_ready if terminals_ready else False)),
                pending_on_prerequisite=not terminals_ready,
                description="All required CircuitBlock support networks are present and resolved.",
            ),
            self._gate("power_gate", self._rule_statuses.get("power", []), prerequisite=semantic_ready, pending_on_prerequisite=not semantic_ready, description="Deterministic power, rating, protection, current, voltage, and return-path checks pass."),
            self._gate("logic_gate", self._rule_statuses.get("logic", []), prerequisite=semantic_ready, pending_on_prerequisite=not semantic_ready, description="Deterministic logic-level, direction, bus-electrical, and fanout checks pass."),
            self._gate("netlist_integrity_gate", [], prerequisite=(semantic_ready if support_ready else False), pending_on_prerequisite=not support_ready, description="Canonical SemanticNet connectivity is complete and internally consistent."),
            self._gate("electrical_calculation_gate", self._rule_statuses.get("calculation", []), prerequisite=semantic_ready, pending_on_prerequisite=not semantic_ready, description="All applicable deterministic electrical calculations pass without unresolved verification needed for release."),
        ]
        complete = all(item["status"] in {_PASS, _NOT_APPLICABLE} for item in gates)
        any_fail = any(item["status"] == _FAIL for item in gates)
        status = "complete_reviewable" if complete else ("blocked" if any_fail else "verification_required")
        self.body["calculation_records"] = sorted([*existing_calcs, *self.calculations], key=lambda item: _text(item.get("calculation_id") or item.get("id")))
        self.body["findings"] = sorted([*existing_findings, *self.findings], key=lambda item: (_text(item.get("code")), _text(item.get("subject_id")), _text(item.get("id"))))
        from .findings import electrical_finding_summary, normalize_electrical_findings
        self.body["findings"] = normalize_electrical_findings(self.body)
        finding_summary = electrical_finding_summary(self.body["findings"])
        self.body["finding_summary"] = finding_summary
        self.body["deterministic_gates"] = gates
        self.body["erc_rule_results"] = sorted(self.erc_rule_results, key=lambda item: _text(item.get("rule_family")))
        self.body["erc_status"] = status
        self.body["complete_reviewable"] = complete
        self.body["electrical_analysis_summary"] = {
            "declared_prerequisites": list(STAGE_PREREQUISITES["erc"]),
            "status": status,
            "complete_reviewable": complete,
            "calculation_count": len(self.calculations),
            "pass_count": sum(1 for item in self.calculations if _text(item.get("status")) == _PASS),
            "fail_count": sum(1 for item in self.calculations if _text(item.get("status")) == _FAIL),
            "blocking_root_count": int(finding_summary.get("blocking_root_count") or 0),
            "pending_dependency_count": int(finding_summary.get("pending_dependency_count") or 0),
            "verification_required_count": int(finding_summary.get("verification_item_count") or 0) + sum(1 for item in self.calculations if _text(item.get("status")) == _VERIFY),
            "advisory_count": int(finding_summary.get("advisory_count") or 0),
            "deterministic": True,
            "llm_override_allowed": False,
            "gate_status": {item["gate_id"]: item["status"] for item in gates},
            "gate_pass_count": sum(1 for item in gates if item["status"] == _PASS),
            "gate_pending_count": sum(1 for item in gates if item["status"] == _PENDING),
            "gate_verification_required_count": sum(1 for item in gates if item["status"] == _VERIFY),
            "gate_not_applicable_count": sum(1 for item in gates if item["status"] == _NOT_APPLICABLE),
        }
        return self.body


def analyze_electrical_design(revision: Mapping[str, Any]) -> dict[str, Any]:
    """Run deterministic ERC/calculations over a canonical realization revision."""
    signature = semantic_analysis_signature(revision)
    result = _Analysis(revision).run()
    summary = _mapping(result.get("electrical_analysis_summary"))
    summary["input_semantic_signature"] = signature
    result["electrical_analysis_summary"] = summary
    return result


__all__ = ["analyze_electrical_design"]
