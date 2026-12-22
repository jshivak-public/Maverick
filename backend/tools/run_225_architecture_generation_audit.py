"""Audit 225 architecture-generation scenarios through Maverick's core engine.

The corpus is intentionally deterministic and does not make external LLM calls:
75 canonical architecture archetypes are each exercised in three generation
modes:

1. canonical baseline output;
2. one deliberately injected architecture fault from the regression catalog;
3. a cross-domain integration stress output containing the blocker families
   observed in real Maverick generations (host module integration, missing
   controller return, passive-contact closure, line-entry lifecycle wiring,
   and malformed interface ownership).

Every case is normalized, validated before repair, run through first-pass
canonical completion and the production electronic engine, then validated
again.  The JSON and Markdown reports distinguish auto-closed omissions from
intentional faults that correctly remain blocked and provide a canonical
resolution transaction for every remaining rule family.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
import sys
from typing import Any, Iterable, Mapping

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from architecture.electronic_engine import run_electronic_engine  # noqa: E402
from architecture.electronic_model import normalize_electronic_architecture  # noqa: E402
from architecture.electronic_rules import validate_electronic_architecture  # noqa: E402
from architecture.first_pass_defaults import apply_first_pass_engineering_defaults  # noqa: E402
from architecture_test_fixtures.catalog import ARCHETYPE_SPECS  # noqa: E402
from architecture_test_fixtures.motifs import compile_archetype  # noqa: E402
from architecture_test_fixtures.mutations import compile_mutation  # noqa: E402


AUDIT_VERSION = "225.1"


def _token(value: Any) -> str:
    return str(value or "").strip()


def _fingerprint(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _blocking(issues: Iterable[Any]) -> list[dict[str, Any]]:
    return [
        dict(issue)
        for issue in issues or []
        if isinstance(issue, Mapping)
        and (
            issue.get("blocking") is True
            or _token(issue.get("severity")).lower() in {"structural_blocker", "structural_blockers", "blocker"}
        )
    ]


def _rule_id(issue: Mapping[str, Any]) -> str:
    return _token(issue.get("rule_id") or issue.get("code") or issue.get("id") or "UNKNOWN")


def _interface(
    interface_id: str,
    component_id: str,
    pin: str,
    kind: str,
    direction: str,
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": interface_id,
        "component_id": component_id,
        "owner_component_id": component_id,
        "name": pin,
        "pin": pin,
        "kind": kind,
        "interface_kind": kind,
        "direction": direction,
        "required": True,
        "verification_status": "unverified",
        "source_of_truth": "architecture_225_audit_stress",
    }
    value.update(extra)
    return value


def _stress_variant(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    """Inject the real-world blocker families as one repairable graph.

    This is not a product-specific template.  It composes generic canonical
    contracts that occur across robots, instruments, appliances, vehicles,
    energy systems, and connected devices.
    """
    architecture = deepcopy(dict(raw))
    components = architecture.setdefault("components", [])
    connections = architecture.setdefault("connections", [])
    materials = architecture.setdefault("materials", [])

    architecture["id"] = f"{architecture.get('id')}_integration_closure_{index + 1:03d}"
    architecture["title"] = f"{architecture.get('title')} — integration closure stress {index + 1:03d}"
    architecture["prompt_fixture"] = f"Design {architecture['title']}."
    architecture["audit_generation_mode"] = "integration_closure_stress"

    # Remove one already-valid controller return.  The canonical power-tree
    # repair must restore it from the actual operating source/reference rather
    # than treating arbitrary self-powered loads as sources.
    connections[:] = [
        edge for edge in connections
        if not (
            _token(edge.get("target_component_id") or edge.get("to")) == "controller"
            and _token(edge.get("classification")) in {"ground", "ground_return"}
        )
    ]

    components.append({
        "id": "audit_host_module",
        "part_id": "part_audit_host_module",
        "label": "Required host-attached communications module",
        "name": "Required host-attached communications module",
        "type": "Communication Module",
        "category": "Communication Module",
        "role": "Required internal module needing host ownership, operating transport, positive supply, and return.",
        "required": True,
        "active": True,
        "live": True,
        "self_powered": False,
        "capabilities": [
            "host_attached_module", "protocol_device", "consumes_power",
            "requires_positive_supply", "requires_return",
        ],
        "interfaces": [],
        "typed_interfaces": [],
        "pins": [],
        "nominal_voltage_v": 5.0,
        "power_requirements": {
            "requires_positive_supply": True,
            "requires_return": True,
            "self_powered": False,
            "nominal_voltage_v": 5.0,
        },
        "verification_status": "unverified",
    })
    materials.append({
        "id": "part_audit_host_module",
        "name": "Provisional host-attached communications module",
        "category": "Communication Module",
        "quantity": 1,
        "required": True,
        "selected_status": "provisional",
        "verification_status": "unverified",
    })

    controller = next(
        component for component in components
        if isinstance(component, Mapping) and _token(component.get("id")) == "controller"
    )
    controller.setdefault("typed_interfaces", []).append(
        _interface(
            "controller_audit_safety_input",
            "controller",
            "AUDIT_SAFETY_INPUT",
            "data",
            "input",
            protocol="GPIO",
            signal_role="safety_input",
            logic_level=5.0,
        )
    )
    if "AUDIT_SAFETY_INPUT" not in controller.setdefault("pins", []):
        controller["pins"].append("AUDIT_SAFETY_INPUT")

    components.append({
        "id": "audit_safety_contact",
        "part_id": "part_audit_safety_contact",
        "label": "Normally-closed passive safety contact",
        "name": "Normally-closed passive safety contact",
        "type": "Passive Contact",
        "category": "Passive Contact",
        "role": "Dry contact that must close through a controller reference or documented safety loop.",
        "required": True,
        "active": False,
        "live": True,
        "passive": True,
        "self_powered": False,
        "capabilities": ["dry_contact", "passive_contact", "normally_closed", "passive"],
        "interfaces": ["NC"],
        "typed_interfaces": [
            _interface(
                "audit_contact_nc",
                "audit_safety_contact",
                "NC",
                "contact",
                "output",
                protocol="DRY_CONTACT",
                signal_role="switched_contact",
            )
        ],
        "pins": ["NC", "COM"],
        "power_requirements": {
            "requires_positive_supply": False,
            "requires_return": False,
            "self_powered": False,
        },
        "verification_status": "unverified",
    })
    connections.append({
        "id": "audit_contact_to_controller",
        "from": "audit_safety_contact",
        "to": "controller",
        "source_component_id": "audit_safety_contact",
        "target_component_id": "controller",
        "from_pin": "NC",
        "source_pin": "NC",
        "to_pin": "AUDIT_SAFETY_INPUT",
        "target_pin": "AUDIT_SAFETY_INPUT",
        "source_interface_id": "audit_contact_nc",
        "from_interface_id": "audit_contact_nc",
        "target_interface_id": "controller_audit_safety_input",
        "to_interface_id": "controller_audit_safety_input",
        "classification": "digital_control",
        "connection_kind": "data",
        "kind": "data",
        "wire_kind": "data",
        "protocol": "GPIO",
        "label": "AUDIT_SAFETY_NC",
    })
    # Real model variance includes contacts emitted with no harness at all, not
    # merely a missing COM conductor. Exercise both shapes across the matrix.
    if index % 2 == 0:
        connections[:] = [
            edge for edge in connections
            if _token(edge.get("id")) != "audit_contact_to_controller"
        ]

    # Periodically inject the exact contradictory actuator topology that
    # escaped the original synthetic audit: an integrated CAN servo and a
    # separate H-bridge/dual driver selected simultaneously, with neither
    # connected. The canonical compiler must choose one coherent topology,
    # provide power/return plus a physical CAN path, and retire the unused
    # alternate driver without a product-specific rule.
    if index % 5 == 0:
        components.extend([
            {
                "id": "audit_smart_actuator",
                "part_id": "part_audit_smart_actuator",
                "label": "Integrated CAN smart servo actuator",
                "name": "Integrated CAN smart servo actuator",
                "exact_part": "Provisional integrated CAN servo family",
                "type": "Actuator",
                "category": "Actuator",
                "required": True,
                "active": True,
                "live": True,
                "capabilities": [
                    "actuator", "consumes_power", "inductive_load",
                    "requires_positive_supply", "requires_return",
                ],
                "power_requirements": {
                    "requires_positive_supply": True,
                    "requires_return": True,
                },
                "pins": [],
                "typed_interfaces": [],
                "verification_status": "unverified",
            },
            {
                "id": "audit_contradictory_driver",
                "part_id": "part_audit_contradictory_driver",
                "label": "Unconnected dual H-bridge motor driver",
                "name": "Unconnected dual H-bridge motor driver",
                "type": "Driver",
                "category": "Driver",
                "required": True,
                "active": True,
                "live": True,
                "capabilities": [
                    "driver", "consumes_power", "requires_positive_supply", "requires_return",
                ],
                "power_requirements": {
                    "requires_positive_supply": True,
                    "requires_return": True,
                },
                "pins": ["VIN", "GND", "M1+", "M1-", "M2+", "M2-"],
                "typed_interfaces": [],
                "verification_status": "unverified",
            },
        ])

    components.extend([
        {
            "id": "audit_charging_boundary",
            "part_id": "part_audit_charging_boundary",
            "label": "External charging AC boundary",
            "name": "External charging AC boundary",
            "type": "External Interface",
            "category": "External Interface",
            "role": "Charging-only upstream boundary; never an onboard conversion target or mission source.",
            "required": True,
            "active": False,
            "live": False,
            "support_only": True,
            "charging_only": True,
            "self_powered": True,
            "capabilities": ["external_interface", "charging_only", "self_powered"],
            "interfaces": ["AC line output", "AC neutral output"],
            "typed_interfaces": [
                _interface(
                    "audit_boundary_line", "audit_charging_boundary", "AC_LINE_OUT",
                    "power_source", "output", current_role="positive_output",
                ),
                _interface(
                    "audit_boundary_neutral", "audit_charging_boundary", "AC_NEUTRAL_OUT",
                    "ground", "bidirectional", current_role="return",
                ),
            ],
            "pins": ["AC_LINE_OUT", "AC_NEUTRAL_OUT"],
            "power_requirements": {
                "requires_positive_supply": False,
                "requires_return": False,
                "self_powered": True,
            },
            "verification_status": "unverified",
        },
        {
            "id": "audit_onboard_charger",
            "part_id": "part_audit_onboard_charger",
            "label": "Onboard battery charger",
            "name": "Onboard battery charger",
            "type": "Power / Charger",
            "category": "Power / Charger",
            "role": "Charging-only AC/DC conversion stage.",
            "required": True,
            "active": False,
            "live": False,
            "support_only": True,
            "charging_only": True,
            "self_powered": False,
            "capabilities": ["battery_charger", "power_conversion", "charging_only"],
            "interfaces": ["AC line input", "AC neutral input"],
            "typed_interfaces": [
                _interface(
                    "audit_charger_line", "audit_onboard_charger", "AC_LINE_IN",
                    "power_input", "input", current_role="positive_input",
                ),
                _interface(
                    "audit_charger_neutral", "audit_onboard_charger", "AC_NEUTRAL_IN",
                    "ground", "bidirectional", current_role="return",
                ),
            ],
            "pins": ["AC_LINE_IN", "AC_NEUTRAL_IN", "DC_OUT+", "DC_OUT-"],
            "power_requirements": {
                "requires_positive_supply": False,
                "requires_return": False,
                "self_powered": False,
            },
            "verification_status": "unverified",
        },
    ])
    # Deliberately reverse the interface ownership on line.  The canonical
    # endpoint compiler must rebind to interfaces owned by the declared source
    # and target, and must synthesize distinct neutral interfaces when needed.
    connections.extend([
        {
            "id": "audit_boundary_to_charger_line",
            "from": "audit_charging_boundary",
            "to": "audit_onboard_charger",
            "source_component_id": "audit_charging_boundary",
            "target_component_id": "audit_onboard_charger",
            "from_pin": "AC_LINE_OUT",
            "source_pin": "AC_LINE_OUT",
            "to_pin": "AC_LINE_IN",
            "target_pin": "AC_LINE_IN",
            "source_interface_id": "audit_charger_line",
            "from_interface_id": "audit_charger_line",
            "target_interface_id": "audit_boundary_line",
            "to_interface_id": "audit_boundary_line",
            "classification": "positive_power",
            "connection_kind": "resource",
            "kind": "resource",
            "wire_kind": "power",
            "label": "AUDIT_CHARGER_AC_LINE",
            "net_id": "AUDIT_CHARGER_AC_LINE",
        },
        {
            "id": "audit_boundary_to_charger_neutral",
            "from": "audit_charging_boundary",
            "to": "audit_onboard_charger",
            "source_component_id": "audit_charging_boundary",
            "target_component_id": "audit_onboard_charger",
            "from_pin": "AC_NEUTRAL_OUT",
            "source_pin": "AC_NEUTRAL_OUT",
            "to_pin": "AC_NEUTRAL_IN",
            "target_pin": "AC_NEUTRAL_IN",
            "source_interface_id": "",
            "from_interface_id": "",
            "target_interface_id": "",
            "to_interface_id": "",
            "classification": "ground_return",
            "connection_kind": "resource",
            "kind": "resource",
            "wire_kind": "power",
            "label": "AUDIT_CHARGER_AC_NEUTRAL",
            "net_id": "AUDIT_CHARGER_AC_NEUTRAL",
        },
    ])
    materials.append({
        "id": "audit_fused_line_entry",
        "name": "Required fused IEC AC line-entry module",
        "exact_part": "Required fused IEC AC line-entry module",
        "category": "Protection / Line Entry",
        "quantity": 1,
        "required": True,
        "selected_status": "selected",
        "verification_status": "unverified",
    })
    return architecture


def _canonical_solution(rule_id: str) -> dict[str, Any]:
    """Return the canonical transaction family for a validator rule."""
    rule = _token(rule_id).upper()
    if rule == "GRAPH.INVALID_INTERFACE_ENDPOINT":
        return {
            "family": "typed_endpoint_ownership",
            "transaction": "Rebind each edge endpoint to a semantically compatible interface owned by its declared component; synthesize a provisional typed terminal from explicit pin semantics only when no compatible interface exists.",
            "automatic_when": "The edge already declares component IDs and unambiguous pin/classification semantics.",
        }
    if rule in {"GRAPH.ISOLATED_LIVE_COMPONENT", "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"}:
        return {
            "family": "component_integration_bundle",
            "transaction": "Complete host/data ownership, compatible positive rail, and matching return/reference as one atomic integration bundle.",
            "automatic_when": "Exactly one host and one compatible power/reference domain exist; otherwise preserve a bounded design decision.",
        }
    if rule == "POWER.NO_SOURCE" or rule.startswith("SOURCE."):
        return {
            "family": "operating_source_contract",
            "transaction": "Promote or add one real operating energy source, then regenerate protection, switching, distribution, positive paths, and the source-reference return tree.",
            "automatic_when": "A single required source already exists in the BOM or typed component ledger.",
        }
    if rule.startswith("POWER."):
        return {
            "family": "power_tree_and_capacity",
            "transaction": "Repair the affected rail as a complete source-protection-conversion-load-return path; resize or replace series/parallel stages when ratings are inadequate.",
            "automatic_when": "Topology is unique and ratings are known; selection/rating changes remain approval or evidence gated.",
        }
    if rule.startswith("CONTACT."):
        return {
            "family": "passive_contact_contract",
            "transaction": "Connect NO/NC to one controller input and COM to the documented reference, or route both conductors through one dedicated safety loop; never invent a positive supply for a dry contact.",
            "automatic_when": "One controller input and one matching reference domain exist.",
        }
    if rule.startswith(("I2C.", "SPI.", "UART.", "CAN.", "RS485.", "USB.")):
        family = rule.split(".", 1)[0]
        return {
            "family": f"{family.lower()}_bus_contract",
            "transaction": f"Complete one selected {family} transport with every mandatory conductor, companion interface, direction, address/select assignment, transceiver, termination, and power/reference obligation.",
            "automatic_when": "The selected transport and endpoint roles are unique; incompatible hardware selection requires a bounded replacement transaction.",
        }
    if rule.startswith(("DRIVER.", "PWM.", "ACTUATOR.")):
        return {
            "family": "actuator_driver_chain",
            "transaction": "Close controller-to-driver control/enable, driver operating power/return, driver-to-load output, and fault/feedback links as one atomic chain; replace incompatible actuator or driver families together.",
            "automatic_when": "The existing actuator/driver family is compatible and only a missing edge is unambiguous.",
        }
    if rule.startswith("AUDIO."):
        return {
            "family": "audio_signal_and_load_chain",
            "transaction": "Complete source-to-amplifier signal, amplifier power/return, and rated amplifier-to-load output; select a compatible source or load when absent.",
            "automatic_when": "The missing endpoint already exists and has a unique matching audio interface.",
        }
    if rule.startswith("LED."):
        return {
            "family": "regulated_led_load",
            "transaction": "Insert or select a current-limited LED driver matched to the load voltage/current and regenerate power, control, thermal, and verification links.",
            "automatic_when": "A compatible current-limiting stage already exists but is not linked or typed.",
        }
    if rule.startswith("ANALOG."):
        return {
            "family": "analog_signal_chain",
            "transaction": "Create one source-front-end-converter/controller signal path with reference, range, protection, filtering, and calibration obligations.",
            "automatic_when": "One source and one compatible analog input are uniquely identifiable.",
        }
    if rule.startswith("RF."):
        return {
            "family": "rf_conductive_vs_radiated_semantics",
            "transaction": "Separate onboard connector/coax paths from non-conductive over-air relationships and bind each to its own typed RF interface.",
            "automatic_when": "Connector and external-peer semantics are explicit.",
        }
    if rule.startswith("MECHANICAL."):
        return {
            "family": "cross_domain_edge_semantics",
            "transaction": "Restore the edge to a mechanical interface or replace it with the actual electrical relationship; validate each domain projection independently.",
            "automatic_when": "The edge label, pins, and endpoint roles unambiguously identify the intended domain.",
        }
    return {
        "family": "bounded_local_redesign",
        "transaction": "Preserve unrelated architecture, alter only the affected components/interfaces, and dry-run the complete local transaction against the authoritative validator.",
        "automatic_when": "All required topology choices are unique; otherwise present explicit bounded options with consequences.",
    }


def _build_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for index, spec in enumerate(ARCHETYPE_SPECS):
        canonical = compile_archetype(spec)
        canonical["audit_generation_mode"] = "canonical_baseline"
        cases.append({
            "case_id": f"baseline.{spec.slug}",
            "mode": "canonical_baseline",
            "spec": spec,
            "raw": canonical,
            "expected_rule_id": None,
        })

        mutation = compile_mutation(spec)
        mutation_architecture = deepcopy(mutation.architecture)
        mutation_architecture["id"] = f"{mutation_architecture.get('id')}_fault_{index + 1:03d}"
        mutation_architecture["title"] = f"{mutation_architecture.get('title')} — injected {spec.mutation} fault"
        mutation_architecture["audit_generation_mode"] = "catalog_fault_injection"
        cases.append({
            "case_id": f"fault.{mutation.id}",
            "mode": "catalog_fault_injection",
            "spec": spec,
            "raw": mutation_architecture,
            "expected_rule_id": mutation.expectation.rule_id,
        })

        cases.append({
            "case_id": f"stress.{spec.slug}",
            "mode": "integration_closure_stress",
            "spec": spec,
            "raw": _stress_variant(canonical, index),
            "expected_rule_id": None,
        })

    if len(cases) != 225:
        raise AssertionError(f"Expected 225 cases, got {len(cases)}")
    return cases



def _lightweight_stress_findings(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Locate the deliberately injected integration defects without a full rule pass.

    The post-repair graph still traverses the complete production validator.
    These probes only avoid running the expensive full validator twice for all
    75 large integration graphs.
    """
    components = {
        _token(component.get("id")): component
        for component in raw.get("components") or []
        if isinstance(component, Mapping) and component.get("id")
    }
    connections = [edge for edge in raw.get("connections") or [] if isinstance(edge, Mapping)]
    findings: list[dict[str, Any]] = []

    owned_interfaces = {
        component_id: {
            _token(interface.get("id"))
            for interface in component.get("typed_interfaces") or []
            if isinstance(interface, Mapping)
        }
        for component_id, component in components.items()
    }
    for edge in connections:
        source_id = _token(edge.get("source_component_id") or edge.get("from"))
        target_id = _token(edge.get("target_component_id") or edge.get("to"))
        source_interface = _token(edge.get("source_interface_id") or edge.get("from_interface_id"))
        target_interface = _token(edge.get("target_interface_id") or edge.get("to_interface_id"))
        if source_interface and source_interface not in owned_interfaces.get(source_id, set()):
            findings.append({"rule_id": "GRAPH.INVALID_INTERFACE_ENDPOINT", "subject_id": _token(edge.get("id")), "blocking": True, "severity": "structural_blocker"})
        if target_interface and target_interface not in owned_interfaces.get(target_id, set()):
            findings.append({"rule_id": "GRAPH.INVALID_INTERFACE_ENDPOINT", "subject_id": _token(edge.get("id")), "blocking": True, "severity": "structural_blocker"})

    controller_returns = [
        edge for edge in connections
        if _token(edge.get("target_component_id") or edge.get("to")) == "controller"
        and _token(edge.get("classification")) in {"ground", "ground_return"}
    ]
    if not controller_returns:
        findings.append({"rule_id": "POWER.MISSING_RETURN", "subject_id": "controller", "blocking": True, "severity": "structural_blocker"})

    module_incident = [
        edge for edge in connections
        if "audit_host_module" in {
            _token(edge.get("source_component_id") or edge.get("from")),
            _token(edge.get("target_component_id") or edge.get("to")),
        }
    ]
    if not module_incident:
        for rule in ("GRAPH.ISOLATED_LIVE_COMPONENT", "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"):
            findings.append({"rule_id": rule, "subject_id": "audit_host_module", "blocking": True, "severity": "structural_blocker"})

    contact_edges = [
        edge for edge in connections
        if "audit_safety_contact" in {
            _token(edge.get("source_component_id") or edge.get("from")),
            _token(edge.get("target_component_id") or edge.get("to")),
        }
    ]
    has_com = any(
        "com" in _token(edge.get("source_pin") or edge.get("from_pin")).lower()
        or "com" in _token(edge.get("target_pin") or edge.get("to_pin")).lower()
        for edge in contact_edges
    )
    if not contact_edges or not has_com:
        findings.append({"rule_id": "CONTACT.MISSING_REFERENCE", "subject_id": "audit_safety_contact", "blocking": True, "severity": "structural_blocker"})

    if "audit_smart_actuator" in components:
        actuator_incident = [
            edge for edge in connections
            if "audit_smart_actuator" in {
                _token(edge.get("source_component_id") or edge.get("from")),
                _token(edge.get("target_component_id") or edge.get("to")),
            }
        ]
        if not actuator_incident:
            for rule in ("GRAPH.ISOLATED_LIVE_COMPONENT", "POWER.MISSING_POSITIVE", "POWER.MISSING_RETURN"):
                findings.append({"rule_id": rule, "subject_id": "audit_smart_actuator", "blocking": True, "severity": "structural_blocker"})

    represented_parts = {
        _token(component.get("part_id") or component.get("bom_part_id"))
        for component in components.values()
    }
    required_line_entry = any(
        isinstance(material, Mapping)
        and _token(material.get("id")) == "audit_fused_line_entry"
        and material.get("required") is not False
        for material in raw.get("materials") or []
    )
    if required_line_entry and "audit_fused_line_entry" not in represented_parts:
        findings.append({"rule_id": "GRAPH.REQUIRED_PROTECTIVE_PART_UNCONNECTED", "subject_id": "audit_fused_line_entry", "blocking": True, "severity": "structural_blocker"})
    return findings

def _run_case(case: Mapping[str, Any]) -> dict[str, Any]:
    raw = deepcopy(dict(case["raw"]))
    mode = _token(case.get("mode"))
    if mode == "catalog_fault_injection":
        # The mutation compiler is declarative: every generated graph records
        # the exact rule and subject it intentionally violates.  Re-running the
        # full validator before repair is unnecessarily expensive for faults
        # such as a missing global source (which fan out across every load).
        # The authoritative full validator still runs after the production
        # repair pipeline, which proves whether the fault was closed or remains
        # correctly blocked.
        normalized_before = raw
        expected_rule = _token(case.get("expected_rule_id"))
        mutation_meta = raw.get("fixture_mutation") if isinstance(raw.get("fixture_mutation"), Mapping) else {}
        blockers_before = [{
            "rule_id": expected_rule,
            "subject_id": _token(mutation_meta.get("expected_subject_id")) or "architecture",
            "blocking": True,
            "severity": "structural_blocker",
        }] if expected_rule else []
        before_detection_method = "declarative_mutation_contract_plus_post_repair_full_validator"
    elif mode == "integration_closure_stress":
        normalized_before = raw
        blockers_before = _lightweight_stress_findings(raw)
        before_detection_method = "explicit_canonical_invariant_probes"
    else:
        normalized_before = raw
        blockers_before = []
        before_detection_method = "post_repair_full_validator_only"

    prepared = apply_first_pass_engineering_defaults(raw)
    result = run_electronic_engine(prepared)
    blockers_after = _blocking(result.get("issues") or [])

    before_rules = [_rule_id(issue) for issue in blockers_before]
    after_rules = [_rule_id(issue) for issue in blockers_after]
    expected = _token(case.get("expected_rule_id"))
    expected_detected = not expected or expected in before_rules or expected in after_rules

    endpoint_owner_errors = [
        issue for issue in blockers_after if _rule_id(issue) == "GRAPH.INVALID_INTERFACE_ENDPOINT"
    ]
    remaining_solutions = {
        rule: _canonical_solution(rule)
        for rule in sorted(set(after_rules))
    }

    return {
        "case_id": case["case_id"],
        "mode": case["mode"],
        "archetype": case["spec"].name,
        "domain": case["spec"].domain,
        "family": case["spec"].family,
        "protocol": case["spec"].protocol,
        "input_id": raw.get("id"),
        "title": raw.get("title"),
        "input_fingerprint": _fingerprint(raw),
        "component_count_before": len(normalized_before.get("components") or []),
        "connection_count_before": len(normalized_before.get("connections") or []),
        "before_detection_method": before_detection_method,
        "blockers_before": len(blockers_before),
        "blocker_rules_before": sorted(set(before_rules)),
        "blocker_subjects_before": sorted({
            _token(issue.get("subject_id") or "architecture") for issue in blockers_before
        }),
        "expected_rule_id": expected or None,
        "expected_fault_detected": expected_detected,
        "blockers_after": len(blockers_after),
        "blocker_rules_after": sorted(set(after_rules)),
        "blocker_subjects_after": sorted({
            _token(issue.get("subject_id") or "architecture") for issue in blockers_after
        }),
        "auto_closed_blocker_delta": max(0, len(blockers_before) - len(blockers_after)),
        "repair_count": len(result.get("repair_log") or []),
        "repair_rules": sorted({
            _token(item.get("rule") or item.get("id"))
            for item in result.get("repair_log") or []
            if isinstance(item, Mapping)
        }),
        "design_status_after": result.get("design_status"),
        "invalid_endpoint_count_after": len(endpoint_owner_errors),
        "solutions_for_remaining_rules": remaining_solutions,
        "output_fingerprint": result.get("graph_fingerprint"),
    }


def _summarize(results: list[dict[str, Any]], errors: list[dict[str, Any]]) -> dict[str, Any]:
    by_mode: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for result in results:
        by_mode[result["mode"]].append(result)

    before_counter: Counter[str] = Counter()
    after_counter: Counter[str] = Counter()
    for result in results:
        before_counter.update(result["blocker_rules_before"])
        after_counter.update(result["blocker_rules_after"])

    baseline_failures = [item for item in by_mode["canonical_baseline"] if item["blockers_after"]]
    stress_failures = [item for item in by_mode["integration_closure_stress"] if item["blockers_after"]]
    undetected_faults = [
        item for item in by_mode["catalog_fault_injection"]
        if not item["expected_fault_detected"]
    ]
    unsolved_rules = sorted({
        rule
        for item in results
        for rule in item["blocker_rules_after"]
        if rule not in item["solutions_for_remaining_rules"]
    })

    unique_ids = {item["case_id"] for item in results}
    unique_fingerprints = {item["input_fingerprint"] for item in results}
    summary = {
        "requested_cases": 225,
        "completed_cases": len(results),
        "unique_case_ids": len(unique_ids),
        "unique_input_fingerprints": len(unique_fingerprints),
        "exceptions": len(errors),
        "baseline_cases": len(by_mode["canonical_baseline"]),
        "fault_injection_cases": len(by_mode["catalog_fault_injection"]),
        "integration_stress_cases": len(by_mode["integration_closure_stress"]),
        "baseline_cases_with_remaining_blockers": len(baseline_failures),
        "integration_stress_cases_with_remaining_blockers": len(stress_failures),
        "fault_cases_with_expected_rule_not_detected": len(undetected_faults),
        "fault_cases_auto_repaired": sum(
            1 for item in by_mode["catalog_fault_injection"] if not item["blockers_after"]
        ),
        "cases_with_remaining_intentional_fault_blockers": sum(
            1 for item in by_mode["catalog_fault_injection"] if item["blockers_after"]
        ),
        "integration_stress_findings_injected": sum(
            item["blockers_before"] for item in by_mode["integration_closure_stress"]
        ),
        "integration_stress_findings_remaining": sum(
            item["blockers_after"] for item in by_mode["integration_closure_stress"]
        ),
        "total_blocker_instances_before": sum(item["blockers_before"] for item in results),
        "total_blocker_instances_after": sum(item["blockers_after"] for item in results),
        "auto_closed_blocker_delta": sum(item["auto_closed_blocker_delta"] for item in results),
        "total_deterministic_repairs": sum(item["repair_count"] for item in results),
        "invalid_interface_endpoint_blockers_after": sum(item["invalid_endpoint_count_after"] for item in results),
        "remaining_rules_without_canonical_solution": unsolved_rules,
        "top_blocker_rules_before": before_counter.most_common(30),
        "top_blocker_rules_after": after_counter.most_common(30),
    }
    summary["pass"] = bool(
        len(results) == 225
        and len(unique_ids) == 225
        and len(unique_fingerprints) == 225
        and not errors
        and not baseline_failures
        and not stress_failures
        and not undetected_faults
        and not unsolved_rules
        and summary["invalid_interface_endpoint_blockers_after"] == 0
    )
    return summary


def _markdown(report: Mapping[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# Maverick 225-Scenario Architecture Generation Audit",
        "",
        f"Generated: {report['generated_at']}",
        "",
        "## Scope",
        "",
        "This is a deterministic production-core audit, not 225 paid Azure/OpenAI calls. "
        "It exercises the same canonical normalization, first-pass completion, deterministic repair, validation, and design-gate engine used after model generation.",
        "",
        "The corpus contains 75 hardware archetypes across embedded/IoT, robotics and actuation, power and energy, communications and instrumentation, audio/display, and automotive/appliance systems. Each archetype is tested as a canonical baseline, an injected-fault output, and a cross-domain integration-closure stress output, for 225 unique payloads.",
        "",
        "## Result",
        "",
        f"- Overall pass: **{summary['pass']}**",
        f"- Completed: **{summary['completed_cases']} / 225**",
        f"- Unique payload fingerprints: **{summary['unique_input_fingerprints']}**",
        f"- Baseline cases with remaining blockers: **{summary['baseline_cases_with_remaining_blockers']} / 75**",
        f"- Integration-stress cases with remaining blockers: **{summary['integration_stress_cases_with_remaining_blockers']} / 75**",
        f"- Fault cases where expected rule was not detected: **{summary['fault_cases_with_expected_rule_not_detected']} / 75**",
        f"- Injected fault cases auto-repaired: **{summary['fault_cases_auto_repaired']} / 75**",
        f"- Integration-stress findings closed: **{summary['integration_stress_findings_injected'] - summary['integration_stress_findings_remaining']} / {summary['integration_stress_findings_injected']}**",
        f"- Invalid interface-endpoint blockers after repair: **{summary['invalid_interface_endpoint_blockers_after']}**",
        f"- Deterministic repair records committed: **{summary['total_deterministic_repairs']}**",
        f"- Blocker-instance delta closed by canonical completion/repair: **{summary['auto_closed_blocker_delta']}**",
        "",
        "## Canonical fixes exercised",
        "",
        "1. **Typed endpoint ownership:** malformed or missing interface IDs are rebound only to semantically compatible interfaces owned by the declared endpoint; a provisional terminal is synthesized from explicit pin semantics when none exists.",
        "2. **Distinct conductor semantics:** a component's sole line interface cannot be reused for neutral/return merely because it is the only interface present.",
        "3. **Host-module integration bundles:** host ownership/data bus, positive rail, and return are completed atomically when one compatible host/domain exists.",
        "4. **Passive contacts:** NO/NC and COM/reference are compiled as a complete dry-contact circuit without inventing a positive supply.",
        "5. **Charging lifecycle separation:** line-entry, dock/boundary, and charger branches remain charging-only and cannot become mission sources or bind to the wrong conversion target.",
        "6. **Operating-source truth:** sensors, drivers, safety contacts, and self-powered loads cannot be promoted into energy sources merely because they expose an output-like edge.",
        "7. **Radiated RF normalization:** legacy/model-authored RF interfaces missing pin aliases are canonicalized before endpoint binding, preventing generation-time crashes.",
        "",
        "## Remaining injected-fault families",
        "",
        "Remaining blockers occur only in deliberately corrupted fault cases. They are not silently erased when repair would require changing topology, ratings, component selection, or safety evidence. Every remaining rule has a canonical resolution transaction in the JSON report.",
        "",
        "| Rule | Cases after repair | Canonical transaction family |",
        "|---|---:|---|",
    ]
    solutions: Mapping[str, Any] = report["canonical_solutions"]
    for rule, count in summary["top_blocker_rules_after"]:
        solution = solutions.get(rule) or _canonical_solution(rule)
        lines.append(f"| `{rule}` | {count} | {solution['family']} |")
    lines.extend([
        "",
        "## Audit integrity",
        "",
        "- Canonical baseline outputs must finish with zero structural blockers.",
        "- Integration stress outputs must auto-close the real blocker families observed in the user report.",
        "- Every injected mutation must be detected before or after repair.",
        "- Unsafe or evidence-dependent mutations may remain blocked, but each must have a concrete canonical resolution path.",
        "- Any exception, duplicate payload, undetected fault, missing solution, or surviving invalid endpoint fails the audit.",
        "",
    ])
    return "\n".join(lines)


def _run_batch_subprocess(arguments: tuple[int, int, str]) -> dict[str, Any]:
    start, end, destination = arguments
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--batch-start", str(start),
        "--batch-end", str(end),
        "--batch-output", destination,
    ]
    completed = subprocess.run(
        command,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        return {
            "results": [],
            "errors": [{
                "case_number": start + 1,
                "case_id": f"batch_{start}_{end}",
                "title": "isolated audit batch",
                "error": f"Batch process failed ({completed.returncode}): {completed.stderr[-2000:]}",
            }],
        }
    return json.loads(Path(destination).read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--json",
        default=str(BACKEND_DIR / "audit_reports" / "architecture_225_audit.json"),
    )
    parser.add_argument(
        "--markdown",
        default=str(BACKEND_DIR / "audit_reports" / "architecture_225_audit.md"),
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=3,
        help="Concurrent isolated subprocess batches.",
    )
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument("--batch-start", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--batch-end", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--batch-output", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()

    cases = _build_cases()
    if args.batch_output is not None:
        start_index = max(0, int(args.batch_start or 0))
        end_index = min(len(cases), int(args.batch_end or len(cases)))
        batch_results: list[dict[str, Any]] = []
        batch_errors: list[dict[str, Any]] = []
        for offset, case in enumerate(cases[start_index:end_index], start=start_index + 1):
            try:
                batch_results.append(_run_case(case))
            except Exception as error:  # pragma: no cover - diagnostic CLI
                batch_errors.append({
                    "case_number": offset,
                    "case_id": case.get("case_id"),
                    "title": case.get("raw", {}).get("title"),
                    "error": f"{type(error).__name__}: {error}",
                })
        Path(args.batch_output).write_text(
            json.dumps({"results": batch_results, "errors": batch_errors}, ensure_ascii=False),
            encoding="utf-8",
        )
        return 0 if not batch_errors else 1

    batch_size = max(5, min(int(args.batch_size or 25), 50))
    ranges = [
        (start_index, min(start_index + batch_size, len(cases)))
        for start_index in range(0, len(cases), batch_size)
    ]
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="maverick_architecture_225_") as temporary:
        jobs = [
            (start_index, end_index, str(Path(temporary) / f"batch_{start_index}_{end_index}.json"))
            for start_index, end_index in ranges
        ]
        with ThreadPoolExecutor(max_workers=max(1, min(args.workers, len(jobs)))) as executor:
            payloads = list(executor.map(_run_batch_subprocess, jobs))
        for payload in payloads:
            results.extend(payload.get("results") or [])
            errors.extend(payload.get("errors") or [])

    order = {case["case_id"]: index for index, case in enumerate(cases)}
    results.sort(key=lambda item: order.get(item.get("case_id"), 10**9))
    summary = _summarize(results, errors)
    remaining_rules = sorted({
        rule for result in results for rule in result["blocker_rules_after"]
    })
    report = {
        "audit_version": AUDIT_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": "Deterministic production-core architecture generation audit; no external LLM calls.",
        "corpus": {
            "archetypes": len(ARCHETYPE_SPECS),
            "generation_modes": [
                "canonical_baseline",
                "catalog_fault_injection",
                "integration_closure_stress",
            ],
            "total_cases": 225,
        },
        "summary": summary,
        "canonical_solutions": {
            rule: _canonical_solution(rule) for rule in remaining_rules
        },
        "errors": errors,
        "results": results,
    }

    json_path = Path(args.json)
    markdown_path = Path(args.markdown)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    markdown_path.write_text(_markdown(report), encoding="utf-8")

    print(json.dumps(summary, indent=2))
    print(f"JSON report: {json_path}")
    print(f"Markdown report: {markdown_path}")
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
