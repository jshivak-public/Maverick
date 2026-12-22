"""Deterministic candidate-completeness gate for generated architectures.

The electronic validator answers whether a represented graph is electrically
coherent.  This module answers the earlier question: did the model represent a
complete enough graph to validate at all?  It deliberately avoids product
specific starter templates.  Obligations are derived from component
capabilities, connection semantics, workflow references, and the latest user
request.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Set, Tuple

from .multidisciplinary_rules import validate_multidisciplinary_architecture
from domain.system_model import migrate_architecture_to_system_model

from .capabilities import (
    infer_capabilities,
    is_safety_control_component,
    normalize_category,
    token,
)
from .model_contract import evaluate_model_contract
from .semantic_contracts import is_root_operating_energy_source


GROUND_RE = re.compile(r"\b(?:gnd|ground|return|0v|negative|bat-|battery -|vss)\b", re.I)
POSITIVE_RE = re.compile(r"\b(?:vbat|bat\+|battery \+|vcc|vdd|vin|vout|[0-9.]+v|positive|supply|rail|power)\b", re.I)
SIGNAL_RE = re.compile(
    r"\b(?:data|signal|control|uart|serial|tx|rx|crsf|i2c|sda|scl|spi|mosi|miso|sck|cs|"
    r"canh|canl|txcan|rxcan|pwm|dshot|analog|audio|video|gpio|rf|wireless|bluetooth|wifi)\b",
    re.I,
)
MECHANICAL_RE = re.compile(r"\b(?:mechanical|mount|shaft|hub|frame|chassis|enclosure|bracket|structure)\b", re.I)

OUTPUT_CAPS = {"actuator", "display", "storage", "audio_amplifier", "rf_transceiver"}
PROCESSING_CAPS = {
    "controller", "protocol_host", "protocol_device", "communication_controller",
    "physical_transceiver", "driver", "sensor", "audio_amplifier", "rf_transceiver",
}
NON_GRAPH_CAPS = {"bench_tool", "assembly_support"}

RETRYABLE_VALIDATION_RULES = {
    "GRAPH.REQUIRED_PROTECTIVE_PART_MISSING",
    "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED",
    "GRAPH.INVALID_INTERFACE_ENDPOINT",
    "GRAPH.ISOLATED_LIVE_COMPONENT",
    "POWER.MISSING_POSITIVE",
    "POWER.MISSING_RETURN",
    "DRIVER.MISSING_CONTROL",
    "DRIVER.MISSING_OUTPUT",
    "POWER.NO_SOURCE",
    "I2C.MISSING_SDA",
    "I2C.MISSING_SCL",
    "SPI.MISSING_SCK",
    "SPI.MISSING_MOSI",
    "SPI.MISSING_MISO",
    "SPI.MISSING_CS",
    "UART.MISSING_TX_RX",
    "CAN.MISSING_CONTROLLER_TRANSCEIVER",
    "CAN.MISSING_TX",
    "CAN.MISSING_RX",
    "CAN.MISSING_CANH",
    "CAN.MISSING_CANL",
}


PROMPT_ANCHOR_RULES = (
    ("BLUETOOTH", re.compile(r"\bbluetooth\b", re.I), re.compile(r"\bbluetooth\b", re.I)),
    ("USB_C", re.compile(r"\b(?:usb[-\s]?c|usbc|type[-\s]?c)\b", re.I), re.compile(r"\b(?:usb[-\s]?c|usbc|type[-\s]?c)\b", re.I)),
    # Never match the ordinary English verb "can".  Only explicit Controller
    # Area Network language creates a CAN obligation.
    ("CAN", re.compile(r"\b(?:can\s+bus|canh|canl|controller\s+area\s+network|twai|can\s+(?:interface|transceiver|controller))\b", re.I), re.compile(r"\b(?:canh|canl|can\s+transceiver|can\s+bus|controller\s+area\s+network|twai)\b", re.I)),
    ("I2C", re.compile(r"\bi2c\b", re.I), re.compile(r"\b(?:i2c|sda|scl)\b", re.I)),
    ("SPI", re.compile(r"\bspi\b", re.I), re.compile(r"\b(?:spi|mosi|miso|sck|chip\s+select|\bcs\b)\b", re.I)),
    ("UART", re.compile(r"\b(?:uart|serial)\b", re.I), re.compile(r"\b(?:uart|serial|tx|rx)\b", re.I)),
    ("WIFI", re.compile(r"\bwi[ -]?fi\b", re.I), re.compile(r"\bwi[ -]?fi\b", re.I)),
    ("GPS", re.compile(r"\b(?:gps|gnss)\b", re.I), re.compile(r"\b(?:gps|gnss)\b", re.I)),
    ("FPV_VIDEO", re.compile(r"\b(?:fpv|video)\b", re.I), re.compile(r"\b(?:fpv|camera|video|vtx)\b", re.I)),
)

USER_REQUIREMENTS_BLOCK_RE = re.compile(
    r"BEGIN_MAVERICK_USER_REQUIREMENTS\s*(.*?)\s*END_MAVERICK_USER_REQUIREMENTS",
    re.I | re.S,
)
LABELED_USER_MESSAGE_RE = re.compile(
    r"(?:^|\n)USER:\s*(.*?)(?=(?:\n(?:USER|IDEA ASSISTANT):)|\Z)",
    re.I | re.S,
)
NEGATED_REQUIREMENT_RE = re.compile(
    r"\b(?:no|not|without|exclude(?:d|s|ing)?|omit(?:ted|s|ting)?|skip(?:ped|s|ping)?|"
    r"do\s+not|don't|doesn't|isn't|aren't|outside\s+(?:the\s+)?scope|not\s+required|"
    r"not\s+needed|unnecessary)\b",
    re.I,
)
DEFERRED_REQUIREMENT_RE = re.compile(
    r"\b(?:optional|maybe|possibly|later|future|eventually|nice\s+to\s+have|"
    r"could\s+(?:add|include)|might\s+(?:add|include)|upgrade)\b",
    re.I,
)
QUESTION_ONLY_RE = re.compile(
    r"^\s*(?:what|why|how|does|do\s+i|should\s+i|could\s+i|can\s+(?:i|the|this)|"
    r"tell\s+me|explain|compare)\b",
    re.I,
)
STRONG_REQUIREMENT_RE = re.compile(
    r"\b(?:must|need(?:s|ed)?|require(?:d|s)?|include|add|want|build|make|support|with)\b",
    re.I,
)


def _prompt_requirement_scope(user_prompt: str) -> str:
    """Return only user-authored requirement text from an idea handoff.

    Idea-chat handoffs intentionally include assistant recommendations so the
    architecture model has context.  Those recommendations must not be promoted
    into hard user requirements by the deterministic quality gate.
    """
    raw = str(user_prompt or "")
    block = USER_REQUIREMENTS_BLOCK_RE.search(raw)
    if block:
        return block.group(1).strip()

    labeled = [item.strip() for item in LABELED_USER_MESSAGE_RE.findall(raw) if item.strip()]
    if labeled:
        return "\n".join(labeled)
    return raw


def _prompt_clauses(text: str) -> List[str]:
    return [
        clause.strip(" \t-*•")
        for clause in re.split(r"[\r\n]+|(?<=[.!?;])\s+", str(text or ""))
        if clause.strip(" \t-*•")
    ]


def _anchor_is_explicitly_requested(prompt: str, pattern: re.Pattern[str]) -> bool:
    """True only for present-tense, positive user requirements.

    This prevents phrases such as "no GPS", "GPS later", "what is GPS?",
    and assistant-authored option lists from forcing expensive regeneration.
    """
    for clause in _prompt_clauses(prompt):
        match = pattern.search(clause)
        if not match:
            continue

        nearby = clause[max(0, match.start() - 80): min(len(clause), match.end() + 80)]
        if NEGATED_REQUIREMENT_RE.search(nearby):
            continue
        if DEFERRED_REQUIREMENT_RE.search(nearby) and not re.search(
            r"\b(?:must|need(?:s|ed)?|require(?:d|s)?|mandatory)\b", nearby, re.I
        ):
            continue
        if QUESTION_ONLY_RE.search(clause) and not re.search(
            r"\b(?:please\s+)?(?:include|add)\b|\bi\s+want\b|\bmust\b|\brequired\b",
            clause,
            re.I,
        ):
            continue
        return True
    return False


def _architecture_evidence_text(architecture: Mapping[str, Any]) -> str:
    """Return operational architecture evidence, excluding incidental review prose.

    Notes and assumptions often mention a requested interface only to explain
    that it is *not* present (for example, "a USB-C-only phone needs an
    adapter").  Prompt fidelity therefore uses selected parts, live blocks,
    pins/interfaces, connections, and build operations rather than all prose.
    """
    values: List[str] = [
        str(architecture.get("title") or ""),
        str(architecture.get("summary") or ""),
    ]
    field_sets = {
        "materials": ("id", "name", "category", "exact_part", "selected_status"),
        "components": ("id", "label", "type", "role", "interfaces", "pins", "description"),
        "connections": ("id", "label", "interface", "wire_kind", "kind", "protocol", "from_pin", "to_pin", "description"),
        "workflow_steps": ("title", "goal", "description", "connections_to_make"),
    }
    for collection, fields in field_sets.items():
        for item in _as_list(architecture.get(collection)):
            if isinstance(item, Mapping):
                values.extend(str(item.get(field) or "") for field in fields)
    return token(" ".join(values))


def _hardware_evidence_text(architecture: Mapping[str, Any]) -> str:
    values: List[str] = [str(architecture.get("title") or ""), str(architecture.get("summary") or "")]
    for item in _as_list(architecture.get("materials")):
        if isinstance(item, Mapping):
            values.extend(str(item.get(field) or "") for field in ("id", "name", "category", "exact_part"))
    for item in _as_list(architecture.get("components")):
        if isinstance(item, Mapping):
            values.extend(str(item.get(field) or "") for field in ("id", "label", "type", "role", "interfaces", "pins"))
    return token(" ".join(values))


def _prompt_obligation_failures(user_prompt: str, architecture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    prompt = token(_prompt_requirement_scope(user_prompt))
    evidence = _architecture_evidence_text(architecture)
    hardware_evidence = _hardware_evidence_text(architecture)
    failures: List[Dict[str, Any]] = []

    for name, prompt_pattern, evidence_pattern in PROMPT_ANCHOR_RULES:
        anchor_evidence = hardware_evidence if name == "USB_C" else evidence
        if _anchor_is_explicitly_requested(prompt, prompt_pattern) and not evidence_pattern.search(anchor_evidence):
            failures.append(_failure(
                f"QUALITY.PROMPT_{name}_MISSING",
                f"The candidate does not preserve the user's explicit {name.replace('_', ' ').lower()} requirement.",
                evidence={"required_anchor": name.lower()},
            ))

    # "six months on one battery charge" specifies endurance, not an onboard
    # charging subsystem. Require explicit rechargeable/charger/charging intent
    # before enforcing a charger-to-storage topology.
    charging_requested = _anchor_is_explicitly_requested(
        prompt,
        re.compile(
            r"\b(?:recharg(?:e|ed|ing|eable)|charger|charging|charge\s+controller|"
            r"charge\s+via|usb[- ]c\s+charg(?:e|ing)|onboard\s+charg(?:e|ing))\b",
            re.I,
        ),
    )
    if charging_requested:
        has_charger = bool(re.search(r"\b(?:charger|charging|charge controller|power bank|powerpath|power path)\b", evidence, re.I))
        has_storage = bool(re.search(r"\b(?:battery|cell|lipo|li ion|liion|18650)\b", evidence, re.I))
        if not has_charger or not has_storage:
            failures.append(_failure(
                "QUALITY.PROMPT_CHARGING_PATH_MISSING",
                "The user requested a rechargeable/charging design, but the candidate lacks a represented charger-to-storage power path.",
                evidence={"has_charger": has_charger, "has_energy_storage": has_storage},
            ))

    if re.search(r"\blogger\b", prompt, re.I) and not re.search(r"\b(?:storage|micro\s*sd|sd card|flash|log file|logging card)\b", evidence, re.I):
        failures.append(_failure(
            "QUALITY.PROMPT_STORAGE_MISSING",
            "The user requested a logger, but the candidate has no represented storage/logging destination.",
        ))

    if re.search(r"\bline[ -]?follow", prompt, re.I):
        has_sensor = bool(re.search(r"\b(?:line sensor|reflectance|reflective sensor|qtr)\b", evidence, re.I))
        has_drive = bool(re.search(r"\b(?:motor driver|h bridge|h-bridge|gearmotor|drive motor)\b", evidence, re.I))
        if not (has_sensor and has_drive):
            failures.append(_failure(
                "QUALITY.PROMPT_LINE_FOLLOWING_CHAIN_MISSING",
                "The line-following request requires both a line-sensing path and a motor-drive path.",
                evidence={"has_line_sensor": has_sensor, "has_drive_path": has_drive},
            ))

    return failures


def _issue_is_structural(issue: Any) -> bool:
    if isinstance(issue, Mapping):
        return bool(issue.get("blocking") is True or str(issue.get("severity") or "") == "structural_blocker")
    text = str(issue or "").lower()
    return any(term in text for term in (
        "structural blocker", "unresolved bom choice", "missing positive", "missing return",
        "required electrical protection", "required live component", "does not terminate on a valid interface",
    ))


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _text(*values: Any) -> str:
    flattened: List[str] = []
    for value in values:
        if isinstance(value, Mapping):
            flattened.extend(str(item or "") for item in value.values())
        elif isinstance(value, (list, tuple, set)):
            flattened.extend(str(item or "") for item in value)
        else:
            flattened.append(str(value or ""))
    return token(" ".join(flattened))


def _component_caps(component: Mapping[str, Any]) -> Set[str]:
    raw = component.get("capabilities")
    if isinstance(raw, list) and raw and all(isinstance(item, str) for item in raw):
        return {str(item) for item in raw}
    return set(infer_capabilities(component))


def _component_live(component: Mapping[str, Any]) -> bool:
    caps = _component_caps(component)
    if component.get("required") is False or component.get("optional") is True:
        return False
    if component.get("render_in_graph") is False or component.get("live") is False:
        return False
    return not bool(caps & NON_GRAPH_CAPS)


def _edge_endpoints(edge: Mapping[str, Any]) -> Tuple[str, str]:
    return (
        str(edge.get("from") or edge.get("source_component_id") or edge.get("from_component_id") or ""),
        str(edge.get("to") or edge.get("target_component_id") or edge.get("to_component_id") or ""),
    )


def _edge_text(edge: Mapping[str, Any]) -> str:
    return _text(
        edge.get("label"), edge.get("interface"), edge.get("wire_kind"), edge.get("kind"),
        edge.get("classification"), edge.get("protocol"), edge.get("from_pin"), edge.get("to_pin"),
        edge.get("source_pin"), edge.get("target_pin"), edge.get("description"), edge.get("member_wires"),
    )


def _edge_kind(edge: Mapping[str, Any]) -> str:
    text = _edge_text(edge)
    raw_kind = token(edge.get("wire_kind") or edge.get("classification") or edge.get("kind"))
    conductors = {token(value) for value in edge.get("power_conductors") or []}
    if raw_kind in {"mechanical", "spatial", "structural"} or MECHANICAL_RE.search(text):
        return "mechanical"
    # Explicit signal/control semantics win over incidental words inside
    # generated harness metadata.  A BTL speaker pair, for example, may carry
    # a member conductor named "negative" without being a system-ground edge.
    if raw_kind in {"data", "signal", "control", "software api"}:
        return "signal"
    # Keep AC field-power edges useful to generic completeness checks without
    # erasing their canonical conductor identity.  AC line behaves as a load
    # power path; AC common/neutral behaves as the associated return path.
    if raw_kind in {"ac power", "ac line", "switched ac"} or conductors & {"ac line", "ac hot"}:
        return "positive"
    if raw_kind in {"ac return", "ac common", "ac neutral"} or conductors & {"ac return", "ac common", "ac neutral"}:
        return "ground"
    identity_text = _text(
        edge.get("label"), edge.get("interface"), edge.get("from_pin"), edge.get("to_pin"),
        edge.get("source_pin"), edge.get("target_pin"), edge.get("wire_role"),
    )
    if GROUND_RE.search(identity_text):
        return "ground"
    if SIGNAL_RE.search(text):
        return "signal"
    if raw_kind in {"power", "resource", "material"} or POSITIVE_RE.search(text):
        return "positive"
    return "unknown"


def _issue_rule_id(issue: Any) -> str:
    if isinstance(issue, Mapping):
        return str(issue.get("rule_id") or issue.get("code") or issue.get("id") or "")
    text = str(issue or "")
    match = re.search(r"\b([A-Z][A-Z0-9_]+(?:\.[A-Z0-9_]+)+)\b", text)
    return match.group(1) if match else ""


def _issue_message(issue: Any) -> str:
    if isinstance(issue, Mapping):
        return str(issue.get("message") or issue.get("problem") or issue.get("reason") or _issue_rule_id(issue))
    return str(issue or "")


def _failure(code: str, message: str, *, evidence: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "evidence": dict(evidence or {}),
    }


def evaluate_candidate_quality(
    result_or_architecture: Mapping[str, Any],
    user_prompt: str = "",
    issues: Sequence[Any] | None = None,
    model_contract: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Return a stable completeness report for one generated candidate.

    A report failure is a generation-quality failure, not automatically a
    hardware safety blocker.  The caller may regenerate once and then run the
    authoritative electronic validator on the selected candidate.
    """
    if "architecture" in result_or_architecture:
        architecture = result_or_architecture.get("architecture") or {}
    else:
        architecture = result_or_architecture or {}

    components = [item for item in _as_list(architecture.get("components")) if isinstance(item, Mapping)]
    connections = [item for item in _as_list(architecture.get("connections")) if isinstance(item, Mapping)]
    materials = [item for item in _as_list(architecture.get("materials")) if isinstance(item, Mapping)]
    workflow = [item for item in _as_list(architecture.get("workflow_steps")) if isinstance(item, Mapping)]
    component_map = {str(item.get("id") or ""): item for item in components if item.get("id")}
    component_ids = set(component_map)

    live_components = [item for item in components if _component_live(item)]
    caps_by_id = {str(item.get("id")): _component_caps(item) for item in live_components}
    category_by_id = {str(item.get("id")): normalize_category(item) for item in live_components}

    edge_kinds = {str(edge.get("id") or index): _edge_kind(edge) for index, edge in enumerate(connections)}
    kind_counts = {
        kind: sum(1 for value in edge_kinds.values() if value == kind)
        for kind in ("positive", "ground", "signal", "mechanical", "unknown")
    }
    invalid_endpoints = []
    incident: Dict[str, List[Mapping[str, Any]]] = {component_id: [] for component_id in component_ids}
    for edge in connections:
        source, target = _edge_endpoints(edge)
        if source not in component_ids or target not in component_ids:
            invalid_endpoints.append(str(edge.get("id") or f"{source}->{target}"))
        if source in incident:
            incident[source].append(edge)
        if target in incident:
            incident[target].append(edge)

    # Candidate completeness uses the same hardened operating-source contract
    # as electrical validation. Capability text alone is insufficient: a root
    # source must have a valid physical source role, a real power-output
    # interface, and compatible voltage-domain information.
    source_ids = {
        str(component.get("id"))
        for component in live_components
        if is_root_operating_energy_source(component)
    }
    powered_ids = {
        component_id for component_id, caps in caps_by_id.items()
        if caps & {"requires_positive_supply", "requires_return", "consumes_power"}
        and not caps & {"self_powered", "passive", "external_interface"}
    }
    driver_ids = {
        component_id for component_id, caps in caps_by_id.items()
        if caps & {"driver", "audio_amplifier"}
    }
    output_ids = {
        component_id for component_id, caps in caps_by_id.items()
        if caps & OUTPUT_CAPS
    }
    processing_ids = {
        component_id for component_id, caps in caps_by_id.items()
        if caps & PROCESSING_CAPS
    }

    failures: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    failures.extend(_prompt_obligation_failures(user_prompt, architecture))

    contract_metrics: Dict[str, Any] = {"contract_present": False, "warnings": []}
    if model_contract:
        contract_failures, contract_metrics = evaluate_model_contract(architecture, model_contract)
        failures.extend(contract_failures)
        warnings.extend(
            item for item in _as_list(contract_metrics.get("warnings"))
            if isinstance(item, Mapping)
        )

    multidisciplinary_issues: List[Dict[str, Any]] = []
    multidisciplinary_metrics: Dict[str, Any] = {
        "issue_count": 0,
        "blocker_count": 0,
        "critical_count": 0,
        "major_count": 0,
        "minor_count": 0,
        "informational_count": 0,
        "by_score_category": {},
    }
    try:
        canonical_model, _ = migrate_architecture_to_system_model(dict(architecture))
        multidisciplinary_issues = validate_multidisciplinary_architecture(
            canonical_model,
            context={
                "architecture_id": architecture.get("id") or architecture.get("project_id") or "",
                "system_category": architecture.get("system_category") or "",
                "complexity_level": architecture.get("complexity_level"),
            },
        )
    except Exception as multidisciplinary_error:
        warnings.append(_failure(
            "QUALITY.MULTIDISCIPLINARY_VALIDATION_FAILED",
            "The multidisciplinary validator could not evaluate this candidate.",
            evidence={"error": str(multidisciplinary_error)[:240]},
        ))

    for item in multidisciplinary_issues:
        severity = str(item.get("severity") or "major")
        category = str(item.get("score_category") or "cross_domain_consistency")
        multidisciplinary_metrics["issue_count"] += 1
        count_key = f"{severity}_count"
        if count_key in multidisciplinary_metrics:
            multidisciplinary_metrics[count_key] += 1
        multidisciplinary_metrics["by_score_category"][category] = (
            multidisciplinary_metrics["by_score_category"].get(category, 0) + 1
        )
        quality_item = _failure(
            str(item.get("code") or "QUALITY.MULTIDISCIPLINARY_ISSUE"),
            str(item.get("description") or item.get("failure_type") or "Multidisciplinary architecture issue."),
            evidence={
                "severity": severity,
                "affected_subsystem": item.get("affected_subsystem"),
                "affected_component_or_interface": item.get("affected_component_or_interface"),
                "expected_behavior": item.get("expected_behavior"),
                "recommended_correction": item.get("recommended_correction"),
            },
        )
        if severity in {"blocker", "critical"}:
            failures.append(quality_item)
        elif severity == "major":
            warnings.append(quality_item)

    if not components:
        failures.append(_failure("QUALITY.NO_COMPONENTS", "Candidate contains no architecture components."))
    if len(components) > 1 and not connections:
        failures.append(_failure("QUALITY.NO_CONNECTIONS", "Candidate contains parts but no live relationships."))
    if invalid_endpoints:
        failures.append(_failure(
            "QUALITY.INVALID_ENDPOINTS",
            "One or more connections reference endpoints outside the component graph.",
            evidence={"connection_ids": invalid_endpoints[:12]},
        ))
    if not materials:
        failures.append(_failure("QUALITY.NO_BOM", "Candidate has no bill of materials."))
    if not workflow:
        failures.append(_failure("QUALITY.NO_WORKFLOW", "Candidate has no concrete build workflow."))

    electrical_edge_count = kind_counts["positive"] + kind_counts["ground"] + kind_counts["signal"]
    if (
        len(live_components) >= 2
        and electrical_edge_count > 0
        and kind_counts["ground"] == electrical_edge_count
    ):
        failures.append(_failure(
            "QUALITY.GROUND_ONLY_GRAPH",
            "The live electrical graph is ground-only; positive power and functional conductors are missing.",
            evidence={"edge_counts": kind_counts},
        ))

    if len(live_components) >= 3 and processing_ids and output_ids:
        if kind_counts["signal"] == 0:
            failures.append(_failure(
                "QUALITY.NO_FUNCTIONAL_SIGNAL_PATH",
                "The graph has processing/driver and output blocks but no signal, control, data, audio, video, or communication path.",
                evidence={"processing_ids": sorted(processing_ids), "output_ids": sorted(output_ids)},
            ))

    if powered_ids and not source_ids and kind_counts["positive"] == 0:
        failures.append(_failure(
            "QUALITY.NO_OPERATING_SOURCE",
            "Powered modules are present but the candidate has no operating power source or positive supply path.",
            evidence={"powered_ids": sorted(powered_ids)},
        ))

    for driver_id in sorted(driver_ids):
        edges = incident.get(driver_id, [])
        driver = component_map.get(driver_id, {})
        if is_safety_control_component(driver):
            # Safety interlocks switch permission, a contactor coil, or an
            # entire protected power rail. They are validated by power-path
            # and safety rules, not by the ordinary actuator-driver invariant.
            continue
        driver_text = _text(driver)
        self_contained = bool(re.search(r"\b(?:self contained|self-contained|thermostat|standalone controller|built-in control)\b", driver_text))
        has_input = self_contained
        driver_interfaces = [item for item in driver.get("typed_interfaces") or [] if isinstance(item, Mapping)]
        has_declared_output = any(
            token(item.get("direction")) in {"output", "bidirectional", "passive"}
            and re.search(
                r"\b(?:out|sw out|output|load|contact|phase|switched|zone|motor|speaker|gate drive)\b",
                _text(item.get("id"), item.get("name"), item.get("pin"), item.get("interface_role")),
            )
            for item in driver_interfaces
        )
        # A declared output bank plus an explicit load elsewhere is enough to
        # defer this check to deterministic graph closure. The authoritative
        # driver validator still blocks release if the output relationship
        # cannot actually be completed.
        has_output = bool(has_declared_output and output_ids)
        for edge in edges:
            source, target = _edge_endpoints(edge)
            peer_id = target if source == driver_id else source
            peer_caps = caps_by_id.get(peer_id, set())
            edge_kind = _edge_kind(edge)
            if edge_kind == "signal" and target == driver_id:
                has_input = True
            if edge_kind in {"positive", "signal"} and peer_caps & {"actuator", "display", "audio_source"}:
                has_output = True
            if edge_kind in {"positive", "signal"} and peer_id in output_ids and peer_id != driver_id:
                has_output = True
            peer_text = _text(component_map.get(peer_id, {}))
            if edge_kind in {"positive", "signal"} and re.search(
                r"\b(?:solenoid|valve|zone load|irrigation zone|motor|actuator|speaker|lamp|heater)\b",
                peer_text,
            ):
                has_output = True
        if not has_input:
            failures.append(_failure(
                "QUALITY.DRIVER_INPUT_MISSING",
                f"Driver {driver.get('label') or driver_id} has no represented control/input path.",
                evidence={"component_id": driver_id},
            ))
        if not has_output:
            failures.append(_failure(
                "QUALITY.DRIVER_OUTPUT_MISSING",
                f"Driver {driver.get('label') or driver_id} has no represented output/load path.",
                evidence={"component_id": driver_id},
            ))

    # Required workflow references must resolve to the same graph/BOM that the
    # user sees.  This catches text-only build steps that mention missing parts.
    material_ids = {str(item.get("id")) for item in materials if item.get("id")}
    connection_ids = {str(item.get("id")) for item in connections if item.get("id")}
    bad_workflow_refs: List[str] = []
    for step in workflow:
        step_name = str(step.get("title") or step.get("order") or "step")
        # Component/material references may legitimately point to support or
        # external items pruned from the live display graph.  The hard contract
        # is that explicit connection IDs remain real; missing support refs are
        # surfaced by the ordinary BOM/workflow validators instead.
        for ref in _as_list(step.get("connections_to_make")):
            # Normalization may expand an ID into a readable conductor summary
            # (for example ``GND_COMMON: battery -> controller``).  Only strict
            # identifier-shaped values are expected to resolve as connection IDs.
            ref_text = str(ref or "").strip()
            if (
                ref_text
                and re.fullmatch(r"[a-z][a-z0-9_]{1,100}", ref_text, flags=re.IGNORECASE)
                and ref_text not in connection_ids
            ):
                bad_workflow_refs.append(f"{step_name}:connection:{ref_text}")
    if bad_workflow_refs:
        warnings.append(_failure(
            "QUALITY.WORKFLOW_GRAPH_DRIFT",
            "The workflow references connection IDs that were rewritten or removed during normalization; verify equivalent live edges remain.",
            evidence={"references": bad_workflow_refs[:16]},
        ))

    retry_issue_messages: List[str] = []
    structural_issue_messages: List[str] = []
    repairable_structural_issue_messages: List[str] = []
    hard_structural_issue_messages: List[str] = []
    generation_critical_structural_issue_messages: List[str] = []
    repairable_modes = {
        "deterministic", "constrained_llm", "topology_regeneration", "repairable_by_llm",
        "safe_patch", "bounded_patch", "autofix",
    }
    for issue in _as_list(issues):
        rule_id = _issue_rule_id(issue)
        message = _issue_message(issue)
        if rule_id in RETRYABLE_VALIDATION_RULES:
            retry_issue_messages.append(message)
        if _issue_is_structural(issue):
            structural_issue_messages.append(message)
            repairability = ""
            if isinstance(issue, Mapping):
                repairability = str(issue.get("repairability") or issue.get("repair_mode") or "").strip().lower().replace("-", "_").replace(" ", "_")
            if repairability in repairable_modes:
                repairable_structural_issue_messages.append(message)
            else:
                hard_structural_issue_messages.append(message)
                # Only topology/transport failures justify throwing away the
                # model output and paying for a fresh generation. Procurement,
                # evidence, exact-part, and review-only selection gaps belong in
                # the visible audit on the existing graph.
                if (
                    rule_id in RETRYABLE_VALIDATION_RULES
                    or rule_id.startswith("GRAPH.")
                    or bool(re.search(
                        r"\b(?:no represented|missing (?:source|positive|return|ground|control|output|load|connection)|"
                        r"invalid (?:endpoint|interface)|ground-only|no operating source)\b",
                        message,
                        flags=re.IGNORECASE,
                    ))
                ):
                    generation_critical_structural_issue_messages.append(message)
    retryable_validation_issues = list(dict.fromkeys(retry_issue_messages + structural_issue_messages))
    repairable_structural_issue_messages = list(dict.fromkeys(repairable_structural_issue_messages))
    hard_structural_issue_messages = list(dict.fromkeys(hard_structural_issue_messages))
    generation_critical_structural_issue_messages = list(dict.fromkeys(generation_critical_structural_issue_messages))

    # Prompt-level sanity check.  This is intentionally broad: named input or
    # communication requests should not collapse into a pure power/mechanical graph.
    prompt_text = token(_prompt_requirement_scope(user_prompt))
    prompt_implies_signal = bool(re.search(
        r"\b(?:connect|communicat|bluetooth|wifi|wireless|can bus|uart|i2c|spi|sensor|monitor|logger|control|audio|video|fpv|radio)\b",
        prompt_text,
    ))
    if prompt_implies_signal and len(live_components) >= 3 and kind_counts["signal"] == 0:
        failures.append(_failure(
            "QUALITY.PROMPT_SIGNAL_PATH_MISSING",
            "The user request implies communication, sensing, control, audio, or data, but the candidate has no functional signal path.",
        ))

    # Warnings influence candidate ranking without forcing a retry by themselves.
    isolated_live = [
        component_id for component_id in caps_by_id
        if not incident.get(component_id)
        and not caps_by_id[component_id] & {"external_interface", "self_powered", "mechanical_structure", "passive"}
    ]
    if isolated_live:
        warnings.append(_failure(
            "QUALITY.ISOLATED_LIVE_COMPONENTS",
            "Some live components are isolated.",
            evidence={"component_ids": sorted(isolated_live)},
        ))

    # Stable score used only for candidate comparison.  Hard failures dominate.
    score = 100
    score -= 18 * len(failures)
    score -= 4 * len(warnings)
    score -= min(multidisciplinary_metrics.get("minor_count", 0), 8)
    score -= min(len(retryable_validation_issues) * 8, 24)
    score -= min(len(invalid_endpoints) * 3, 15)
    # The score starts at 100, so adding graph-size points after penalties can
    # erase real failures and produce contradictory diagnostics such as
    # ``score=100 disposition=reject``.  Connectivity is already represented
    # by explicit failures and ranking metrics; penalties must remain visible.
    score = max(0, min(100, score))

    # Deduplicate identical failure codes/messages caused by overlapping checks.
    deduped_failures: List[Dict[str, Any]] = []
    seen = set()
    for item in failures:
        key = (item["code"], item["message"])
        if key not in seen:
            seen.add(key)
            deduped_failures.append(item)
    failures = deduped_failures

    complete = not failures and not retryable_validation_issues and score >= 72
    retry_recommended = bool(failures) or bool(retryable_validation_issues) or score < 72

    # Generation retry is reserved for candidates whose architecture is absent
    # or fundamentally unusable. Repairable structural findings continue into
    # the bounded repair/final-design-gate path. Hard structural findings still
    # fail the build-release gate; the service layer preserves any substantial
    # graph so the user can review it instead of receiving an empty artifact.
    all_connections_invalid = bool(connections) and len(invalid_endpoints) >= len(connections)
    substantial_graph = bool(components) and (
        len(components) == 1 or bool(connections)
    ) and not all_connections_invalid
    generation_retry_recommended = (
        not components
        or (len(components) > 1 and not connections)
        or all_connections_invalid
        or bool(generation_critical_structural_issue_messages)
        or score == 0
    )
    # A graph containing a build-breaking structural finding is never a
    # releasable architecture. It may remain as an inspectable blocked
    # candidate, but only a structurally clear graph can cross the commit gate.
    structural_clear = not structural_issue_messages
    release_allowed = (
        bool(components)
        and substantial_graph
        and structural_clear
        and not generation_critical_structural_issue_messages
        and score > 0
    )
    if complete:
        disposition = "accept"
    elif release_allowed:
        disposition = "buildable_unverified"
    elif substantial_graph:
        disposition = "blocked_candidate"
    else:
        disposition = "reject"

    return {
        "version": 2,
        "score": score,
        "complete": complete,
        "retry_recommended": retry_recommended,
        "generation_retry_recommended": generation_retry_recommended,
        "release_allowed": release_allowed,
        "disposition": disposition,
        "failures": failures,
        "warnings": warnings,
        "retryable_validation_issues": retryable_validation_issues[:16],
        "metrics": {
            "component_count": len(components),
            "live_component_count": len(live_components),
            "connection_count": len(connections),
            "material_count": len(materials),
            "workflow_step_count": len(workflow),
            "edge_kind_counts": kind_counts,
            "source_ids": sorted(source_ids),
            "powered_ids": sorted(powered_ids),
            "driver_ids": sorted(driver_ids),
            "output_ids": sorted(output_ids),
            "processing_ids": sorted(processing_ids),
            "invalid_endpoint_ids": invalid_endpoints,
            "structural_blocker_count": len(structural_issue_messages),
            "repairable_structural_blocker_count": len(repairable_structural_issue_messages),
            "hard_structural_blocker_count": len(hard_structural_issue_messages),
            "generation_critical_structural_blocker_count": len(generation_critical_structural_issue_messages),
            "substantial_graph": substantial_graph,
            "model_contract": contract_metrics,
            "multidisciplinary": multidisciplinary_metrics,
        },
    }


def candidate_rank(report: Mapping[str, Any], issues: Sequence[Any] | None = None) -> Tuple[int, int, int, int, int]:
    structural = 0
    for issue in _as_list(issues):
        if isinstance(issue, Mapping):
            if issue.get("blocking") is True or issue.get("severity") == "structural_blocker":
                structural += 1
        elif "block" in str(issue).lower() or _issue_rule_id(issue):
            structural += 1
    metrics = report.get("metrics") or {}
    edge_diversity = sum(1 for count in (metrics.get("edge_kind_counts") or {}).values() if count)
    structural = max(structural, int(metrics.get("structural_blocker_count") or 0))
    return (
        1 if report.get("complete") else 0,
        -structural,
        -len(report.get("failures") or []),
        int(report.get("score") or 0),
        edge_diversity,
    )


def retry_instruction(report: Mapping[str, Any]) -> str:
    failures = report.get("failures") or []
    lines = [
        "The previous candidate failed the deterministic architecture-completeness gate.",
        "Return a fresh complete architecture JSON, not a prose explanation and not a partial patch.",
        "Satisfy every missing obligation below while preserving the user's latest request:",
    ]
    for index, item in enumerate(failures, start=1):
        lines.append(f"{index}. {item.get('code')}: {item.get('message')}")
    retryable = report.get("retryable_validation_issues") or []
    if retryable:
        lines.append("The validator also found these concrete issues:")
        for index, message in enumerate(retryable, start=1):
            lines.append(f"V{index}. {message}")
    lines.extend([
        "Every live powered module needs explicit positive and return conductors unless it is self-powered or receives multiphase/bridge drive from a driver.",
        "Every controller/driver/output chain needs explicit signal/control and output/load relationships.",
        "Every required inline or across-net protection/passive named in the BOM or workflow must be a graph component with all terminals connected.",
        "Every required material exact_part must name exactly one selected purchasable part; never write A or B, alternatives, or slash-separated choices in exact_part.",
        "All workflow component_ids, material_ids, and connections_to_make must exist in the returned JSON.",
        "Do not claim that blockers are fixed; the backend will decide that after validation.",
    ])
    return "\n".join(lines)
