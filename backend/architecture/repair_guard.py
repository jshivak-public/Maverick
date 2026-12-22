"""Safety-aware acceptance gates for architecture repair candidates.

Local patches use strict root-cause monotonicity because they are bounded edits.
Topology replacements are compared holistically with stable graph, safety,
coverage, source, and role metrics so regenerated root IDs may change without
masking real regressions. Failed candidates roll back to the best safe working
graph retained by the shared recovery context.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Mapping, Sequence

import re
import time

from .semantic_contracts import is_root_operating_energy_source
from .blocker_resolvers import repair_strategy_for_finding


LOCAL_PATCH = "LOCAL_PATCH"
DETERMINISTIC_CLOSURE = "DETERMINISTIC_CLOSURE"
TOPOLOGY_REPLACEMENT = "TOPOLOGY_REPLACEMENT"
REPAIR_MODES = (LOCAL_PATCH, DETERMINISTIC_CLOSURE, TOPOLOGY_REPLACEMENT)

AUTOMATED_REPAIR_IN_PROGRESS = "AUTOMATED_REPAIR_IN_PROGRESS"
WAITING_FOR_USER_DECISION = "WAITING_FOR_USER_DECISION"
WAITING_FOR_EXTERNAL_EVIDENCE = "WAITING_FOR_EXTERNAL_EVIDENCE"
AUTOMATED_REPAIR_EXHAUSTED = "AUTOMATED_REPAIR_EXHAUSTED"
CANONICAL_READY = "CANONICAL_READY"
RECOVERY_STATES = (
    AUTOMATED_REPAIR_IN_PROGRESS,
    WAITING_FOR_USER_DECISION,
    WAITING_FOR_EXTERNAL_EVIDENCE,
    AUTOMATED_REPAIR_EXHAUSTED,
    CANONICAL_READY,
)


@dataclass(frozen=True)
class CandidateScore:
    """Stable, root-ID-independent recovery score for an architecture candidate."""

    structural_blocker_count: int
    critical_safety_blocker_count: int
    requirement_coverage: float
    critical_requirement_coverage: float
    graph_completeness: float
    power_path_coverage: float
    communication_path_coverage: float
    driver_load_coverage: float
    component_role_completeness: float
    source_integrity: float
    unresolved_user_decisions: int
    structural_severity_score: int

    def ranking_key(self) -> tuple[Any, ...]:
        # Safety and structural closure dominate secondary completeness metrics.
        return (
            1 if self.structural_blocker_count == 0 else 0,
            -self.structural_blocker_count,
            -self.critical_safety_blocker_count,
            -self.structural_severity_score,
            self.critical_requirement_coverage,
            self.requirement_coverage,
            self.source_integrity,
            self.component_role_completeness,
            self.graph_completeness,
            self.power_path_coverage,
            self.communication_path_coverage,
            self.driver_load_coverage,
            -self.unresolved_user_decisions,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "structural_blocker_count": self.structural_blocker_count,
            "critical_safety_blocker_count": self.critical_safety_blocker_count,
            "requirement_coverage": round(self.requirement_coverage, 6),
            "critical_requirement_coverage": round(self.critical_requirement_coverage, 6),
            "graph_completeness": round(self.graph_completeness, 6),
            "power_path_coverage": round(self.power_path_coverage, 6),
            "communication_path_coverage": round(self.communication_path_coverage, 6),
            "driver_load_coverage": round(self.driver_load_coverage, 6),
            "component_role_completeness": round(self.component_role_completeness, 6),
            "source_integrity": round(self.source_integrity, 6),
            "unresolved_user_decisions": self.unresolved_user_decisions,
            "structural_severity_score": self.structural_severity_score,
        }


@dataclass
class RecoveryContext:
    """Shared bounded state for one architecture candidate-closure run.

    Every candidate-producing tier shares this object so regeneration cannot
    accidentally reset repair budgets or loop history.  The context intentionally
    stores only deterministic counters/signatures plus the best visible working
    candidate; it is safe to reuse across replacement candidates.
    """

    max_model_calls: int = 6
    max_regenerations: int = 4
    max_deterministic_iterations: int = 12
    max_auditor_invocations: int = 1
    max_seconds: float = 180.0
    started_monotonic: float = field(default_factory=time.monotonic)
    total_model_calls: int = 0
    regeneration_count: int = 0
    deterministic_iterations: int = 0
    auditor_invocations: int = 0
    recovery_state: str = AUTOMATED_REPAIR_IN_PROGRESS
    blocker_history: list[dict[str, Any]] = field(default_factory=list)
    graph_hashes: list[str] = field(default_factory=list)
    repeated_root_signatures: dict[str, int] = field(default_factory=dict)
    elapsed_recovery_tier: str = "initial"
    attempted_states: set[str] = field(default_factory=set)
    best_candidate: Any = None
    best_issues: list[Any] = field(default_factory=list)
    best_root_count: int | None = None
    best_blocker_count: int | None = None
    best_score: CandidateScore | None = None
    stop_reason: str = ""


    def elapsed_seconds(self) -> float:
        return max(0.0, time.monotonic() - float(self.started_monotonic or 0.0))

    def remaining_seconds(self) -> float:
        limit = max(0.0, float(self.max_seconds or 0.0))
        if limit <= 0:
            return float("inf")
        return max(0.0, limit - self.elapsed_seconds())

    def time_exhausted(self) -> bool:
        limit = max(0.0, float(self.max_seconds or 0.0))
        return bool(limit > 0 and self.elapsed_seconds() >= limit)

    def has_time_for(self, minimum_seconds: float = 0.0) -> bool:
        if float(self.max_seconds or 0.0) <= 0:
            return True
        return self.remaining_seconds() >= max(0.0, float(minimum_seconds or 0.0))

    def consume_model_calls(self, count: int = 1) -> bool:
        count = max(0, int(count or 0))
        if self.total_model_calls + count > max(0, int(self.max_model_calls)):
            return False
        self.total_model_calls += count
        return True

    def consume_regenerations(self, count: int = 1) -> bool:
        count = max(0, int(count or 0))
        if self.regeneration_count + count > max(0, int(self.max_regenerations)):
            return False
        self.regeneration_count += count
        return True

    def consume_auditor_invocation(self, count: int = 1) -> bool:
        count = max(0, int(count or 0))
        if self.auditor_invocations + count > max(0, int(self.max_auditor_invocations)):
            return False
        self.auditor_invocations += count
        return True

    def set_recovery_state(self, state: str) -> str:
        normalized = str(state or "").strip().upper()
        if normalized not in RECOVERY_STATES:
            raise ValueError(f"Unknown architecture recovery state: {state}")
        self.recovery_state = normalized
        return normalized

    def consume_deterministic_iterations(self, count: int = 1) -> bool:
        count = max(0, int(count or 0))
        if self.deterministic_iterations + count > max(0, int(self.max_deterministic_iterations)):
            return False
        self.deterministic_iterations += count
        return True

    def state_key(self, tier: str, graph_hash: str, root_signature: Iterable[str]) -> str:
        roots = "|".join(sorted(str(value) for value in (root_signature or ())))
        return f"{str(tier or '').strip().lower()}::{graph_hash or ''}::{roots}"

    def tier_already_attempted(self, tier: str, graph_hash: str, root_signature: Iterable[str]) -> bool:
        return self.state_key(tier, graph_hash, root_signature) in self.attempted_states

    def mark_tier_attempted(self, tier: str, graph_hash: str, root_signature: Iterable[str]) -> None:
        self.elapsed_recovery_tier = str(tier or self.elapsed_recovery_tier)
        self.attempted_states.add(self.state_key(tier, graph_hash, root_signature))

    def observe(
        self,
        *,
        tier: str,
        graph_hash: str,
        root_signature: Iterable[str],
        blocker_count: int,
    ) -> dict[str, bool]:
        roots = tuple(sorted(str(value) for value in (root_signature or ())))
        hash_value = str(graph_hash or "")
        pair_key = f"{hash_value}::{ '|'.join(roots) }"
        pair_count = int(self.repeated_root_signatures.get(pair_key) or 0) + 1
        self.repeated_root_signatures[pair_key] = pair_count
        exact_repeat = bool(hash_value and hash_value in self.graph_hashes)
        oscillation = bool(
            hash_value
            and len(self.graph_hashes) >= 2
            and hash_value == self.graph_hashes[-2]
            and hash_value != self.graph_hashes[-1]
        )
        same_root_same_graph = pair_count > 1
        self.graph_hashes.append(hash_value)
        del self.graph_hashes[:-32]
        self.elapsed_recovery_tier = str(tier or self.elapsed_recovery_tier)
        self.blocker_history.append({
            "tier": self.elapsed_recovery_tier,
            "graph_hash": hash_value,
            "root_signature": list(roots),
            "root_count": len(roots),
            "blocker_count": int(blocker_count or 0),
            "exact_graph_repeat": exact_repeat,
            "same_root_signature_on_same_graph": same_root_same_graph,
            "oscillation_a_b_a": oscillation,
        })
        del self.blocker_history[:-96]
        return {
            "exact_graph_repeat": exact_repeat,
            "same_root_signature_on_same_graph": same_root_same_graph,
            "oscillation_a_b_a": oscillation,
        }

    def remember_best(self, candidate: Any, issues: Sequence[Any] | None) -> bool:
        structural = [issue for issue in _items(issues) if _structural(issue)]
        roots = canonical_root_cause_set(structural)
        root_count = len(roots)
        blocker_count = len(structural)
        score = candidate_score(candidate, issues)
        better = (
            self.best_candidate is None
            or self.best_score is None
            or score.ranking_key() > self.best_score.ranking_key()
        )
        if better:
            from copy import deepcopy
            self.best_candidate = deepcopy(candidate)
            self.best_issues = deepcopy(list(issues or []))
            self.best_root_count = root_count
            self.best_blocker_count = blocker_count
            self.best_score = score
        return better

    def budget_exhausted(self) -> bool:
        return bool(
            self.total_model_calls >= max(0, int(self.max_model_calls))
            and self.regeneration_count >= max(0, int(self.max_regenerations))
        )


REPAIR_STRATEGIES = (
    "deterministic",
    "constrained_llm",
    "topology_regeneration",
    "requires_user_decision",
    "compiler_defect",
    "not_repairable",
)

_TRANSPORT_ROOT_CODES = {
    "CAN.MISSING_CANH",
    "CAN.MISSING_CANL",
    "CAN.MISSING_CONTROLLER",
    "CAN.MISSING_TRANSCEIVER",
    "CAN.MISSING_TERMINATION",
    "CAN.MISSING_POWER",
    "CAN.MISSING_RETURN",
    "PROTOCOL.CAN",
    "TRANSPORT.INCOMPLETE_TOPOLOGY",
}

_SEVERITY_WEIGHT = {
    "structural_blocker": 100,
    "blocker": 100,
    "critical": 100,
    "error": 80,
    "verification": 30,
    "warning": 20,
    "build_time_test": 10,
    "advisory": 5,
    "informational": 1,
    "info": 1,
}


def _items(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _structural(issue: Any) -> bool:
    if not isinstance(issue, Mapping):
        text = str(issue or "").lower()
        return any(token in text for token in ("blocker", "missing positive", "missing return", "no source", "incompatible"))
    severity = str(issue.get("severity") or "").lower()
    return bool(issue.get("blocking") is True or "structural" in severity or severity in {"blocker", "critical"})


def issue_signature(issue: Any) -> str:
    """Return a stable root-cause signature for mixed legacy/typed issues."""
    if isinstance(issue, Mapping):
        root = str(issue.get("root_cause_id") or "").strip()
        if root:
            return f"root:{root}"
        rule = str(issue.get("rule_id") or issue.get("code") or issue.get("id") or "issue").strip().upper()
        subject = str(issue.get("subject_id") or issue.get("component_id") or issue.get("interface_id") or "architecture").strip()
        return f"rule:{rule}|subject:{subject}"
    text = " ".join(str(issue or "").lower().split())
    return f"legacy:{text[:240]}"


def issue_code(issue: Any) -> str:
    if not isinstance(issue, Mapping):
        return ""
    return str(issue.get("rule_id") or issue.get("code") or issue.get("id") or "").strip().upper()


def canonical_root_cause(issue: Any) -> str:
    """Return the subsystem root represented by a finding.

    Validators often report every missing conductor or identity separately.
    Closure and repair routing operate on this grouped root so one incomplete
    transport is repaired once instead of being patched symptom by symptom.
    """
    if isinstance(issue, Mapping):
        explicit = str(issue.get("root_cause_id") or "").strip()
        code = issue_code(issue)
        subject = str(
            issue.get("root_cause_subject_id")
            or issue.get("subject_id")
            or issue.get("component_id")
            or issue.get("interface_id")
            or issue.get("connection_id")
            or "architecture"
        ).strip()
        if code in _TRANSPORT_ROOT_CODES or code.startswith("CAN."):
            transport_id = str(
                issue.get("transport_id")
                or issue.get("decision_slot_id")
                or issue.get("bus_id")
                or "interprocessor_transport"
            ).strip()
            return f"incomplete_transport:{transport_id}"
        if code.startswith("BOM.") or code == "COMPILER.BOM_LINK_MISSING":
            return f"canonical_bom_identity:{subject}"
        if code.startswith("DRIVER.") or code.startswith("ACTUATOR.DRIVER"):
            return f"driver_load_path:{subject}"
        if code.startswith("MECHANICAL."):
            return f"mechanical_path:{subject}"
        if (
            code.startswith("VOLTAGE.")
            or code.startswith("SIGNAL.")
            or code.startswith("LOGIC.")
            or code.startswith("POWER.VOLTAGE")
            or code.startswith("INTERFACE.INCOMPATIBLE")
        ):
            return f"electrical_interface:{subject}"
        if code.startswith("TRACE.") or code.startswith("COMPILER.UNRELATED"):
            return f"design_traceability:{subject}"
        if explicit:
            return explicit
        return issue_signature(issue)
    return issue_signature(issue)


def canonical_root_cause_set(issues: Iterable[Any]) -> set[str]:
    return {
        canonical_root_cause(issue)
        for issue in _items(list(issues))
        if _structural(issue)
    }


def issue_severity_weight(issue: Any) -> int:
    if not isinstance(issue, Mapping):
        return 100 if _structural(issue) else 0
    if issue.get("blocking") is True:
        return 100
    token = str(issue.get("severity") or issue.get("severity_class") or "").strip().lower()
    return _SEVERITY_WEIGHT.get(token, 0)


def severity_score(issues: Iterable[Any]) -> int:
    return sum(issue_severity_weight(issue) for issue in _items(list(issues)))


def route_repair_strategy(issue: Any) -> str:
    """Route a structural finding only through its registered resolution path.

    Unknown structural codes are fail-closed by the canonical registry.  This
    removes the historical generic ``constrained_llm`` fallback that could
    claim a machine repair mode even when no resolver understood the finding.
    Evidence-only promotions remain terminal to automatic graph repair while
    retaining their explicit ``needs_lookup`` metadata on the issue itself.
    """
    if not isinstance(issue, Mapping):
        return "not_repairable"
    strategy = repair_strategy_for_finding(issue)
    if strategy in REPAIR_STRATEGIES:
        return strategy
    if strategy == "needs_lookup":
        return "not_repairable"
    if strategy in {"alternate_reference_regeneration", "full_isolated_regeneration"}:
        # These are escalation outcomes, not first-choice finding buckets.  The
        # shared closure engine reaches them after its topology tier.
        return "topology_regeneration"
    return "not_repairable"



def next_repair_tier_after_rejection(reason: str, *, current_tier: str = "constrained_llm") -> str:
    """Return the next bounded recovery tier after a rejected transaction.

    A no-op or schema-invalid constrained patch is not the end of recovery. It
    means the requested edit was outside the local patch contract and must be
    promoted to subsystem topology regeneration. A failed topology replacement
    proceeds to alternate references, followed by one full isolated candidate.
    """
    reason_token = str(reason or "").strip().lower()
    tier = str(current_tier or "constrained_llm").strip().lower()
    if tier in {"deterministic", "constrained_llm"}:
        if reason_token in {
            "repair_did_not_remove_a_root_cause",
            "repair_response_schema_invalid",
            "repair_exception",
            "no_applicable_safe_operation",
        }:
            return "topology_regeneration"
    if tier == "topology_regeneration":
        return "alternate_reference_regeneration"
    if tier == "alternate_reference_regeneration":
        return "full_isolated_regeneration"
    if tier == "full_isolated_regeneration":
        return "requires_user_decision"
    return "topology_regeneration"

def partition_findings_by_strategy(issues: Iterable[Any]) -> Dict[str, list[Any]]:
    partitions: Dict[str, list[Any]] = {strategy: [] for strategy in REPAIR_STRATEGIES}
    for issue in _items(list(issues)):
        partitions[route_repair_strategy(issue)].append(issue)
    return partitions


def closure_fixed_point(
    previous_graph_hash: str | None,
    previous_root_causes: Iterable[str] | None,
    graph_hash: str | None,
    root_causes: Iterable[str] | None,
) -> bool:
    """True only when both graph content and grouped root causes are unchanged."""
    return bool(
        previous_graph_hash is not None
        and str(previous_graph_hash) == str(graph_hash or "")
        and set(previous_root_causes or ()) == set(root_causes or ())
    )


def structural_signatures(issues: Iterable[Any]) -> set[str]:
    # Compatibility alias. New callers receive grouped root causes rather than
    # one signature per downstream symptom.
    return canonical_root_cause_set(issues)


def _architecture(result: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(result, Mapping):
        return {}
    nested = result.get("architecture")
    return nested if isinstance(nested, Mapping) else result


def _component_ids(result: Mapping[str, Any] | None) -> set[str]:
    return {
        str(item.get("id"))
        for item in _items(_architecture(result).get("components"))
        if isinstance(item, Mapping) and item.get("id")
    }


def _connection_ids(result: Mapping[str, Any] | None) -> set[str]:
    output: set[str] = set()
    for index, item in enumerate(_items(_architecture(result).get("connections"))):
        if not isinstance(item, Mapping):
            continue
        output.add(str(item.get("id") or f"{item.get('from')}->{item.get('to')}:{index}"))
    return output


def _source_ids(result: Mapping[str, Any] | None) -> set[str]:
    """Return canonical root operating sources for monotonic repair checks.

    Repair acceptance must not preserve a malformed antenna/sensor merely
    because generated metadata says it provides power, and it must not treat a
    regulator as an independent root source.
    """
    return {
        str(item.get("id"))
        for item in _items(_architecture(result).get("components"))
        if isinstance(item, Mapping)
        and item.get("id")
        and is_root_operating_energy_source(item)
    }


def _design_intent_revision(result: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(result, Mapping):
        return {}
    for value in (result.get("design_intent_revision"), _architecture(result).get("design_intent_revision")):
        if isinstance(value, Mapping):
            return value
    return {}


def _requirement_ids_from_revision(revision: Mapping[str, Any], *, critical_only: bool = False) -> set[str]:
    output: set[str] = set()
    for item in _items(revision.get("explicit_requirements")):
        if not isinstance(item, Mapping) or not item.get("id"):
            continue
        critical = bool(
            item.get("required") is True
            or str(item.get("category") or "").lower() in {"safety", "performance"}
            or str(item.get("priority") or "").lower() in {"critical", "must", "required"}
        )
        if critical_only and not critical:
            continue
        output.add(str(item.get("id")))
    return output


def _bound_requirement_ids(result: Mapping[str, Any] | None) -> set[str]:
    architecture = _architecture(result)
    keys = {
        "requirement_id", "requirement_ids", "satisfies_requirement_ids",
        "derived_from_requirement_ids", "parent_requirement_ids",
    }
    output: set[str] = set()

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key in keys:
                    for token in _items(item):
                        if isinstance(token, (str, int)) and str(token).strip():
                            output.add(str(token).strip())
                elif key not in {"design_intent_revision", "planning_contract", "candidate_quality"}:
                    visit(item, depth + 1)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            for item in value:
                visit(item, depth + 1)

    visit(architecture)
    return output


def _coverage(required: set[str], bound: set[str]) -> float:
    if not required:
        return 1.0
    return len(required & bound) / len(required)


def _normalized_role_tokens(value: Any) -> set[str]:
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
    ignored = {"required", "domain", "role", "system", "hardware", "module", "component", "and", "the", "a", "an"}
    return {token for token in text.split() if token and token not in ignored}


def _required_roles(revision: Mapping[str, Any]) -> list[set[str]]:
    output: list[set[str]] = []
    for item in _items(revision.get("required_domain_roles")):
        if not isinstance(item, Mapping):
            continue
        text = item.get("role") or item.get("name") or item.get("statement") or item.get("id")
        tokens = _normalized_role_tokens(text)
        if tokens:
            output.append(tokens)
    return output


def _represented_role_coverage(result: Mapping[str, Any] | None, required_roles: Sequence[set[str]]) -> float:
    if not required_roles:
        return 1.0
    component_tokens: list[set[str]] = []
    for component in _items(_architecture(result).get("components")):
        if not isinstance(component, Mapping):
            continue
        text = " ".join(str(component.get(key) or "") for key in (
            "canonical_role", "role", "type", "component_type", "category", "normalized_category", "label", "name",
        ))
        component_tokens.append(_normalized_role_tokens(text))
    all_tokens = set().union(*component_tokens) if component_tokens else set()
    represented = 0
    for required in required_roles:
        # Compound requirements such as "motor and motor driver" may be
        # represented by separate components, so evaluate the role vocabulary
        # across the graph rather than requiring one component to own all terms.
        if required <= all_tokens or any(required <= tokens for tokens in component_tokens):
            represented += 1
    return represented / len(required_roles)


def _issue_code_set(issues: Sequence[Any] | None) -> list[str]:
    return [issue_code(issue) for issue in _items(issues) if _structural(issue)]


def _critical_safety_count(issues: Sequence[Any] | None) -> int:
    count = 0
    for issue in _items(issues):
        if not _structural(issue):
            continue
        code = issue_code(issue)
        severity = str(issue.get("severity") or "").lower() if isinstance(issue, Mapping) else ""
        text = str(issue.get("message") or "").lower() if isinstance(issue, Mapping) else str(issue or "").lower()
        if (
            severity in {"critical", "safety_critical"}
            or code.startswith("SAFETY.")
            or code in {"POWER.NO_SOURCE", "POWER.SHORT", "POWER.REVERSE_POLARITY", "POWER.CATASTROPHIC_CONTRADICTION"}
            or any(token in code for token in ("SHORT_CIRCUIT", "OVERVOLTAGE", "THERMAL_RUNAWAY"))
            or "catastrophic" in text
        ):
            count += 1
    return count


def _category_coverage(issues: Sequence[Any] | None, prefixes: Sequence[str]) -> float:
    count = sum(
        1 for code in _issue_code_set(issues)
        if any(code.startswith(prefix) for prefix in prefixes)
    )
    return 1.0 / (1.0 + count)


def _graph_completeness(result: Mapping[str, Any] | None) -> float:
    architecture = _architecture(result)
    components = [item for item in _items(architecture.get("components")) if isinstance(item, Mapping) and item.get("id")]
    if not components:
        return 0.0
    if len(components) == 1:
        return 1.0
    ids = {str(item.get("id")) for item in components}
    connected: set[str] = set()
    valid_edges = 0
    for edge in _items(architecture.get("connections")):
        if not isinstance(edge, Mapping):
            continue
        source = str(edge.get("from") or edge.get("source") or "")
        target = str(edge.get("to") or edge.get("target") or "")
        if source in ids and target in ids and source != target:
            connected.update((source, target))
            valid_edges += 1
    if not valid_edges:
        return 0.0
    return len(connected) / len(ids)


def _graph_integrity_ok(result: Mapping[str, Any] | None, issues: Sequence[Any] | None) -> bool:
    architecture = _architecture(result)
    components = _component_ids(result)
    if not components:
        return False
    for edge in _items(architecture.get("connections")):
        if not isinstance(edge, Mapping):
            return False
        source = str(edge.get("from") or edge.get("source") or "")
        target = str(edge.get("to") or edge.get("target") or "")
        if not source or not target or source not in components or target not in components:
            return False
    for code in _issue_code_set(issues):
        if code.startswith("GRAPH.INTEGRITY") or "INVALID_ENDPOINT" in code or "DANGLING_ENDPOINT" in code:
            return False
    return True


def _source_reference_compatible(before_result, before_issues, after_result, after_issues) -> bool:
    before_architecture = _architecture(before_result)
    after_architecture = _architecture(after_result)
    before_mode = str(before_architecture.get("synthesis_mode") or "")
    after_mode = str(after_architecture.get("synthesis_mode") or "")
    if before_mode == "reference_constrained" and after_mode != "reference_constrained":
        return False
    if before_mode == "reference_constrained":
        before_reference = before_architecture.get("reference_retrieval") if isinstance(before_architecture.get("reference_retrieval"), Mapping) else {}
        after_reference = after_architecture.get("reference_retrieval") if isinstance(after_architecture.get("reference_retrieval"), Mapping) else {}
        if bool(before_reference.get("grounded")) and not bool(after_reference.get("grounded")):
            return False
        if int(before_reference.get("reference_count") or 0) > 0 and int(after_reference.get("reference_count") or 0) <= 0:
            return False
    def reference_blockers(issues):
        return sum(1 for code in _issue_code_set(issues) if "REFERENCE" in code or code.startswith("EVIDENCE.") or code.startswith("SOURCE."))
    return reference_blockers(after_issues) <= reference_blockers(before_issues)


def _catastrophic_contradiction_count(issues: Sequence[Any] | None) -> int:
    count = 0
    for issue in _items(issues):
        if not _structural(issue):
            continue
        code = issue_code(issue)
        text = str(issue.get("message") or "").lower() if isinstance(issue, Mapping) else str(issue or "").lower()
        if (
            code.startswith("SAFETY.")
            or any(token in code for token in ("SHORT_CIRCUIT", "REVERSE_POLARITY", "THERMAL_RUNAWAY", "CATASTROPHIC"))
            or "catastrophic" in text
        ):
            count += 1
    return count


def _architecture_requires_energy_source(result: Mapping[str, Any] | None, issues: Sequence[Any] | None) -> bool:
    architecture = _architecture(result)
    if any(code.startswith(("POWER.", "VOLTAGE.")) for code in _issue_code_set(issues)):
        return True
    for edge in _items(architecture.get("connections")):
        if not isinstance(edge, Mapping):
            continue
        kind = str(edge.get("wire_kind") or edge.get("kind") or edge.get("connection_kind") or "").lower()
        if kind in {"power", "power_positive", "supply", "dc_power"}:
            return True
    powered_role_tokens = {"controller", "processor", "computer", "sensor", "driver", "actuator", "motor", "display", "transceiver", "camera"}
    for component in _items(architecture.get("components")):
        if not isinstance(component, Mapping):
            continue
        role_text = " ".join(str(component.get(key) or "") for key in ("canonical_role", "role", "type", "component_type", "category"))
        if _normalized_role_tokens(role_text) & powered_role_tokens:
            return True
    return False


def candidate_score(result: Mapping[str, Any] | None, issues: Sequence[Any] | None) -> CandidateScore:
    structural = [issue for issue in _items(issues) if _structural(issue)]
    revision = _design_intent_revision(result)
    required = _requirement_ids_from_revision(revision)
    critical_required = _requirement_ids_from_revision(revision, critical_only=True)
    bound = _bound_requirement_ids(result)
    roles = _required_roles(revision)
    sources = _source_ids(result)
    source_integrity = 1.0 if sources or not _architecture_requires_energy_source(result, structural) else 0.0
    return CandidateScore(
        structural_blocker_count=len(structural),
        critical_safety_blocker_count=_critical_safety_count(structural),
        requirement_coverage=_coverage(required, bound),
        critical_requirement_coverage=_coverage(critical_required, bound),
        graph_completeness=_graph_completeness(result),
        power_path_coverage=_category_coverage(structural, ("POWER.", "VOLTAGE.")),
        communication_path_coverage=_category_coverage(structural, ("UART.", "CAN.", "I2C.", "SPI.", "RS485.", "TRANSPORT.", "PROTOCOL.")),
        driver_load_coverage=_category_coverage(structural, ("DRIVER.", "ACTUATOR.", "MECHANICAL.")),
        component_role_completeness=_represented_role_coverage(result, roles),
        source_integrity=source_integrity,
        unresolved_user_decisions=sum(1 for issue in structural if repair_strategy_for_finding(issue) == "requires_user_decision"),
        structural_severity_score=(
            severity_score(structural) + (100 * _critical_safety_count(structural))
        ),
    )


@dataclass(frozen=True)
class RepairAcceptance:
    accepted: bool
    reason: str
    before_root_causes: int
    after_root_causes: int
    before_findings: int
    after_findings: int
    removed_root_causes: tuple[str, ...]
    added_root_causes: tuple[str, ...]
    before_severity_score: int = 0
    after_severity_score: int = 0
    repair_mode: str = LOCAL_PATCH
    before_score: CandidateScore | None = None
    after_score: CandidateScore | None = None


def assess_repair_candidate(
    before_result: Mapping[str, Any] | None,
    before_issues: Sequence[Any] | None,
    after_result: Mapping[str, Any] | None,
    after_issues: Sequence[Any] | None,
    *,
    operation_count: int = 0,
    repair_mode: str = LOCAL_PATCH,
) -> RepairAcceptance:
    if repair_mode not in REPAIR_MODES:
        raise ValueError(f"Unknown architecture repair mode: {repair_mode!r}")
    before_structural = [issue for issue in _items(before_issues) if _structural(issue)]
    after_structural = [issue for issue in _items(after_issues) if _structural(issue)]
    before_roots = canonical_root_cause_set(before_structural)
    after_roots = canonical_root_cause_set(after_structural)
    removed = tuple(sorted(before_roots - after_roots))
    added = tuple(sorted(after_roots - before_roots))
    before_score = candidate_score(before_result, before_structural)
    after_score = candidate_score(after_result, after_structural)

    before_components = _component_ids(before_result)
    after_components = _component_ids(after_result)
    before_connections = _connection_ids(before_result)
    after_connections = _connection_ids(after_result)
    before_sources = _source_ids(before_result)
    after_sources = _source_ids(after_result)
    before_revision = _design_intent_revision(before_result)
    after_revision = _design_intent_revision(after_result)

    revision_identity_changed = bool(
        before_revision
        and after_revision
        and (
            str(before_revision.get("revision_id") or "") != str(after_revision.get("revision_id") or "")
            or str(before_revision.get("content_hash") or "") != str(after_revision.get("content_hash") or "")
        )
    )
    critical_requirement_loss = after_score.critical_requirement_coverage + 1e-9 < before_score.critical_requirement_coverage
    requirement_loss = after_score.requirement_coverage + 1e-9 < before_score.requirement_coverage
    role_loss = after_score.component_role_completeness + 1e-9 < before_score.component_role_completeness
    destroyed_source = bool(before_sources and not after_sources)
    integrity_failed = not _graph_integrity_ok(after_result, after_structural)
    reference_incompatible = not _source_reference_compatible(before_result, before_structural, after_result, after_structural)
    catastrophic_regression = _catastrophic_contradiction_count(after_structural) > _catastrophic_contradiction_count(before_structural)

    if repair_mode == LOCAL_PATCH:
        allowed_edge_drop = max(2, int(operation_count or 0) * 2)
        missing_components = before_components - after_components
        destructive_graph_loss = bool(missing_components) or len(after_connections) < max(0, len(before_connections) - allowed_edge_drop)
        root_regression = bool(added) or len(after_roots) > len(before_roots)
        finding_explosion = len(after_structural) > max(len(before_structural) + 3, len(before_structural) * 2)
        severity_regression = after_score.structural_severity_score > before_score.structural_severity_score
        made_progress = bool(removed) or len(after_structural) < len(before_structural)
        accepted = not (
            destructive_graph_loss or destroyed_source or root_regression or finding_explosion
            or severity_regression or requirement_loss or revision_identity_changed
            or integrity_failed or catastrophic_regression
        ) and made_progress
        if revision_identity_changed:
            reason = "repair_changed_locked_design_intent_revision"
        elif requirement_loss:
            reason = "repair_lost_requirement_coverage"
        elif destructive_graph_loss:
            reason = "repair_deleted_unrelated_graph_content"
        elif destroyed_source:
            reason = "repair_removed_operating_energy_source"
        elif integrity_failed:
            reason = "repair_failed_graph_integrity"
        elif catastrophic_regression:
            reason = "repair_introduced_catastrophic_contradiction"
        elif root_regression:
            reason = "repair_introduced_new_root_causes"
        elif finding_explosion:
            reason = "repair_multiplied_structural_findings"
        elif severity_regression:
            reason = "repair_increased_structural_severity"
        elif not made_progress:
            reason = "repair_did_not_remove_a_root_cause"
        else:
            reason = "monotonic_root_cause_reduction"
    elif repair_mode == DETERMINISTIC_CLOSURE:
        # Deterministic normalization can legitimately replace a coarse root ID
        # with a more precise one.  Treat the authoritative engine as a bounded
        # closure transaction: preserve locked intent/safety/integrity, but score
        # progress by blocker/severity reduction rather than literal root-ID
        # identity.  This prevents safe 3 -> 1 closure from being rolled back
        # merely because the remaining root was canonicalized differently.
        allowed_edge_drop = max(2, int(operation_count or 0) * 2)
        missing_components = before_components - after_components
        destructive_graph_loss = bool(missing_components) or len(after_connections) < max(0, len(before_connections) - allowed_edge_drop)
        finding_explosion = len(after_structural) > max(len(before_structural) + 3, len(before_structural) * 2)
        blocker_improvement = after_score.structural_blocker_count < before_score.structural_blocker_count
        root_count_improvement = len(after_roots) < len(before_roots)
        severity_improvement = after_score.structural_severity_score < before_score.structural_severity_score
        score_improvement = after_score.ranking_key() > before_score.ranking_key()
        made_progress = blocker_improvement or root_count_improvement or severity_improvement or score_improvement
        severity_regression = after_score.structural_severity_score > before_score.structural_severity_score
        accepted = not (
            destructive_graph_loss or destroyed_source or finding_explosion or severity_regression
            or requirement_loss or revision_identity_changed or integrity_failed
            or catastrophic_regression or critical_requirement_loss
        ) and made_progress
        if revision_identity_changed:
            reason = "deterministic_closure_changed_locked_design_intent_revision"
        elif critical_requirement_loss or requirement_loss:
            reason = "deterministic_closure_lost_requirement_coverage"
        elif destroyed_source:
            reason = "deterministic_closure_removed_operating_energy_source"
        elif destructive_graph_loss:
            reason = "deterministic_closure_deleted_unrelated_graph_content"
        elif integrity_failed:
            reason = "deterministic_closure_failed_graph_integrity"
        elif catastrophic_regression:
            reason = "deterministic_closure_introduced_catastrophic_contradiction"
        elif finding_explosion:
            reason = "deterministic_closure_multiplied_structural_findings"
        elif severity_regression:
            reason = "deterministic_closure_increased_structural_severity"
        elif not made_progress:
            reason = "deterministic_closure_did_not_improve_candidate"
        else:
            reason = "deterministic_closure_improved_candidate"
    else:
        substantial = _graph_completeness(after_result) > 0.0
        blocker_improvement = after_score.structural_blocker_count < before_score.structural_blocker_count
        severity_improvement = after_score.structural_severity_score < before_score.structural_severity_score
        critical_regression = after_score.critical_safety_blocker_count > before_score.critical_safety_blocker_count
        made_progress = blocker_improvement or severity_improvement
        accepted = bool(
            made_progress
            and substantial
            and not destroyed_source
            and not critical_requirement_loss
            and not role_loss
            and not reference_incompatible
            and not integrity_failed
            and not catastrophic_regression
            and not critical_regression
            and not revision_identity_changed
        )
        if revision_identity_changed:
            reason = "replacement_changed_locked_design_intent_revision"
        elif not substantial:
            reason = "replacement_architecture_not_substantial"
        elif destroyed_source:
            reason = "replacement_removed_operating_energy_source"
        elif critical_requirement_loss:
            reason = "replacement_lost_critical_requirement_coverage"
        elif role_loss:
            reason = "replacement_lost_mandatory_role"
        elif reference_incompatible:
            reason = "replacement_violated_source_reference_constraints"
        elif integrity_failed:
            reason = "replacement_failed_graph_integrity"
        elif catastrophic_regression or critical_regression:
            reason = "replacement_introduced_safety_regression"
        elif not made_progress:
            reason = "replacement_did_not_improve_candidate_score"
        else:
            reason = "topology_replacement_improved_candidate_score"

    return RepairAcceptance(
        accepted=accepted,
        reason=reason,
        before_root_causes=len(before_roots),
        after_root_causes=len(after_roots),
        before_findings=len(before_structural),
        after_findings=len(after_structural),
        removed_root_causes=removed,
        added_root_causes=added,
        before_severity_score=before_score.structural_severity_score,
        after_severity_score=after_score.structural_severity_score,
        repair_mode=repair_mode,
        before_score=before_score,
        after_score=after_score,
    )


def acceptance_record(assessment: RepairAcceptance, *, attempt: int) -> dict[str, Any]:
    return {
        "attempt": int(attempt),
        "accepted": assessment.accepted,
        "reason": assessment.reason,
        "before_root_causes": assessment.before_root_causes,
        "after_root_causes": assessment.after_root_causes,
        "before_structural_findings": assessment.before_findings,
        "after_structural_findings": assessment.after_findings,
        "removed_root_causes": list(assessment.removed_root_causes),
        "added_root_causes": list(assessment.added_root_causes),
        "before_severity_score": assessment.before_severity_score,
        "after_severity_score": assessment.after_severity_score,
        "repair_mode": assessment.repair_mode,
        "before_candidate_score": assessment.before_score.as_dict() if assessment.before_score else {},
        "after_candidate_score": assessment.after_score.as_dict() if assessment.after_score else {},
    }


__all__ = [
    "REPAIR_STRATEGIES",
    "REPAIR_MODES",
    "LOCAL_PATCH",
    "DETERMINISTIC_CLOSURE",
    "TOPOLOGY_REPLACEMENT",
    "AUTOMATED_REPAIR_IN_PROGRESS",
    "WAITING_FOR_USER_DECISION",
    "WAITING_FOR_EXTERNAL_EVIDENCE",
    "AUTOMATED_REPAIR_EXHAUSTED",
    "CANONICAL_READY",
    "RECOVERY_STATES",
    "CandidateScore",
    "RepairAcceptance",
    "RecoveryContext",
    "acceptance_record",
    "assess_repair_candidate",
    "canonical_root_cause",
    "canonical_root_cause_set",
    "candidate_score",
    "closure_fixed_point",
    "issue_signature",
    "next_repair_tier_after_rejection",
    "partition_findings_by_strategy",
    "route_repair_strategy",
    "severity_score",
    "structural_signatures",
]
