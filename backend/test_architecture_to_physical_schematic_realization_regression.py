from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
import re
import sys
import types

import pytest


def _install_flask_stub() -> bool:
    if "flask" in sys.modules:
        return False
    try:
        __import__("flask")
        return False
    except ModuleNotFoundError:
        pass

    flask = types.ModuleType("flask")

    class Blueprint:
        def __init__(self, *args, **kwargs):
            pass

        def post(self, *args, **kwargs):
            return lambda fn: fn

        def route(self, *args, **kwargs):
            return lambda fn: fn

    class Response:
        def __init__(self, iterable=None, *args, **kwargs):
            self.iterable = iterable or []

        def get_data(self, as_text=False):
            data = "".join(self.iterable)
            return data if as_text else data.encode("utf-8")

    flask.Blueprint = Blueprint
    flask.Response = Response
    flask.request = types.SimpleNamespace(get_json=lambda silent=True: {})
    flask.stream_with_context = lambda fn: fn
    flask.jsonify = lambda *args, **kwargs: {}
    flask.current_app = types.SimpleNamespace()
    flask.g = types.SimpleNamespace()
    sys.modules["flask"] = flask
    return True


_FLASK_STUB_INSTALLED = _install_flask_stub()

import schematic_generation  # noqa: E402
from architecture.electronic_engine import run_electronic_engine  # noqa: E402
from architecture.implementation_identity import (  # noqa: E402
    find_composite_implementation_identities,
)
from architecture.service import normalize_architecture_response  # noqa: E402
from electrical_design.findings import electrical_finding_summary  # noqa: E402
from electrical_design.implementation_proof import implementation_identity  # noqa: E402
from electrical_design.part_state import PartProofState, proof_state_rank  # noqa: E402
from electrical_design.realization import build_electrical_design_revision  # noqa: E402
from product_identity import match_manufacturer_document, normalize_part_identity  # noqa: E402

if _FLASK_STUB_INSTALLED:
    # Keep this test module from changing pytest.importorskip("flask") behavior
    # for unrelated legacy tests collected in the same process.
    sys.modules.pop("flask", None)


def _component(
    component_id: str,
    label: str,
    *,
    exact_part: str = "",
    manufacturer: str = "",
    mpn: str = "",
    implementation_class: str = "external_device",
    **extra,
) -> dict:
    item = {
        "id": component_id,
        "label": label,
        "name": label,
        "type": "Other",
        "category": "Other",
        "layer": "compute",
        "role": "generic commercial hardware",
        "part_id": component_id,
        "bom_part_id": component_id,
        "canonical_bom_item_id": component_id,
        "quantity": 1,
        "required": True,
        "implementation_class": implementation_class,
        "implementation_level": implementation_class,
        "supply_voltage_v": 3.3,
    }
    if exact_part:
        item["exact_part"] = exact_part
    if manufacturer:
        item["manufacturer"] = manufacturer
    if mpn:
        item["mpn"] = mpn
    item.update(extra)
    return item


def _material(component: dict) -> dict:
    return {
        "id": component["id"],
        "canonical_bom_item_id": component["id"],
        "name": component["label"],
        "category": "Other",
        "quantity": 1,
        "required": True,
        "exact_part": component.get("exact_part", ""),
        "manufacturer": component.get("manufacturer", ""),
        "mpn": component.get("mpn", ""),
    }


def _raw_architecture_fixture() -> dict:
    components = [
        _component(
            "html_module",
            "Orbit Control Module",
            exact_part="Orbit Control C1",
            manufacturer="Orbit Systems",
            mpn="OC-C1",
            implementation_class="board_module",
        ),
        _component(
            "family_ic",
            "Northstar Timing IC",
            exact_part="NS4310DR",
            manufacturer="Northstar Semiconductor",
            mpn="NS4310DR",
            product_family="NS4310",
            implementation_class="bare_ic",
        ),
        _component(
            "gnss",
            "Navicore GNSS Module",
            exact_part="NMX-10B",
            manufacturer="Navicore",
            mpn="NMX-10B",
            product_family="NMX-10",
            implementation_class="prebuilt_module",
        ),
        _component(
            "locked",
            "Locked Position Sensor",
            exact_part="LS-100",
            manufacturer="LockSense",
            mpn="LS-100",
            implementation_class="external_device",
            exact_part_locked=True,
        ),
        _component(
            "replaceable",
            "Replaceable Telemetry Module",
            exact_part="OLD-LINK-1",
            manufacturer="LinkCore",
            mpn="OLD-LINK-1",
            implementation_class="external_device",
            allow_replacement=True,
        ),
    ]
    for index in range(1, 5):
        components.append(
            _component(
                f"act{index}",
                f"Actuator {index}",
                exact_part="AX-12",
                manufacturer="ServoWorks",
                mpn="AX-12",
                implementation_class="external_device",
                part_family_id="actuator_ax12",
            )
        )

    composite = _component(
        "combo",
        "Watchdog + reset supervisor",
        exact_part="Acme CW100 plus external reset supervisor",
        manufacturer="Acme",
        mpn="CW100",
        implementation_class="bare_ic",
    )
    composite.update({
        "role": "watchdog and reset supervisor",
        "description": "programmable watchdog and external reset supervisor",
        "typed_interfaces": [
            {"id": "combo_wdi", "name": "watchdog WDI", "kind": "signal"},
            {"id": "combo_reset", "name": "reset supervisor RESET_N output", "kind": "signal"},
            {"id": "combo_reset_vdd", "name": "external reset supervisor VDD", "kind": "power"},
            {"id": "combo_reset_gnd", "name": "external reset supervisor GND", "kind": "ground"},
        ],
    })
    components.append(composite)

    connections = [
        {
            "id": "watchdog_wdi",
            "from": "html_module",
            "to": "combo",
            "from_pin": "WDI_OUT",
            "to_pin": "WDI",
            "to_interface_id": "combo_wdi",
            "label": "watchdog WDI control",
            "wire_kind": "data",
            "protocol": "GPIO",
        },
        {
            "id": "reset_output",
            "from": "combo",
            "to": "html_module",
            "from_pin": "RESET_N",
            "to_pin": "RESET_IN",
            "from_interface_id": "combo_reset",
            "label": "reset supervisor RESET_N",
            "wire_kind": "data",
            "protocol": "GPIO",
        },
        {
            "id": "reset_supply",
            "from": "html_module",
            "to": "combo",
            "from_pin": "SUPPLY_OUT",
            "to_pin": "VDD",
            "to_interface_id": "combo_reset_vdd",
            "label": "external reset supervisor supply",
            "wire_kind": "power",
            "protocol": "POWER",
        },
        {
            "id": "reset_return",
            "from": "html_module",
            "to": "combo",
            "from_pin": "GROUND_OUT",
            "to_pin": "GND",
            "to_interface_id": "combo_reset_gnd",
            "label": "external reset supervisor ground return",
            "wire_kind": "ground",
            "protocol": "GROUND",
        },
    ]
    chain = ["html_module", "family_ic", "gnss", "locked", "replaceable"]
    for index, (source, target) in enumerate(zip(chain, chain[1:]), start=1):
        connections.append({
            "id": f"sig{index}",
            "from": source,
            "to": target,
            "from_pin": "DATA_OUT",
            "to_pin": "DATA_IN",
            "label": "GPIO signal",
            "wire_kind": "data",
            "protocol": "GPIO",
        })
    # Four identical actuators share one product/evidence family, but each has a
    # distinct physical control channel. Explicitly declaring all four prevents
    # architecture replication from inventing duplicate ownership of one pin.
    for index in range(1, 5):
        connections.append({
            "id": f"act_sig{index}",
            "from": "replaceable",
            "to": f"act{index}",
            "from_pin": f"ACT{index}_OUT",
            "to_pin": "DATA_IN",
            "label": f"actuator {index} GPIO",
            "wire_kind": "data",
            "protocol": "GPIO",
        })

    for connection in connections:
        # The architecture contract has one connection-level direction field,
        # not independent endpoint directions. Bidirectional keeps physical pin
        # direction checking delegated to the verified terminal catalog.
        connection["direction"] = "bidirectional"

    return {
        "project_id": "broad-realization-regression",
        "title": "Broad architecture to physical schematic regression",
        "architecture_revision_id": "arch:broad-realization:1",
        "revision": 1,
        "materials": [_material(item) for item in components],
        "components": components,
        "connections": connections,
        "structural_blockers": [],
    }


def _normalized_zero_blocker_architecture() -> dict:
    raw = _raw_architecture_fixture()
    assert find_composite_implementation_identities(raw)

    # This is the production compatibility normalizer invoked inside
    # ask_llm_for_architecture(), the core used by /api/architecture/chat/stream.
    normalized = normalize_architecture_response({"mode": "architecture", "architecture": raw})
    architecture = normalized["architecture"]
    engine = run_electronic_engine(architecture)
    assert engine["structural_blockers"] == []
    architecture = engine["architecture"]
    architecture["structural_blockers"] = []
    architecture["architecture_revision_id"] = "arch:broad-realization:1"
    return architecture


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")




def _install_trusted_manufacturer_registry(monkeypatch, tmp_path) -> None:
    import electrical_design.manufacturer_registry as registry_module

    registry = registry_module.ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    for manufacturer in (
        "Orbit Systems",
        "Northstar Semiconductor",
        "Navicore",
        "LockSense",
        "LinkCore",
        "ServoWorks",
        "Acme",
        "Support Logic",
    ):
        registry.register_verified(
            manufacturer,
            f"{_slug(manufacturer)}.example",
            trust_basis="verified_official_domain",
            persist=False,
        )
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", registry)

def _record_for_candidate(candidate: dict, *, source_type: str, family: str = "") -> tuple[dict, dict, dict]:
    manufacturer = str(candidate.get("manufacturer") or "Fixture Manufacturer")
    exact = str(candidate.get("mpn") or candidate.get("product_code") or candidate.get("exact_part") or "")
    domain = f"{_slug(manufacturer)}.example"
    source_url = (
        f"https://{domain}/products/{_slug(exact)}"
        if source_type == "manufacturer_product_page"
        else f"https://{domain}/docs/{_slug(family or exact)}.pdf"
    )
    content_hash = "sha256:" + hashlib.sha256(f"{manufacturer}|{exact}|{source_url}".encode()).hexdigest()
    normalized_identity = normalize_part_identity({
        "manufacturer": manufacturer,
        "mpn": exact,
        "exact_part": exact,
        "product_family": family,
        "implementation_level": candidate.get("implementation_level"),
    })
    family_relationship = {}
    binding = "exact_product"
    match_strength = "exact_product"
    if family:
        result = match_manufacturer_document(
            normalized_identity,
            material={"manufacturer": manufacturer, "mpn": exact, "exact_part": exact},
            documentation={
                "manufacturer": manufacturer,
                "product_family": family,
                "orderable_variants": [{"mpn": exact, "table_context": True}],
            },
            pages=[{
                "page": 1,
                "text": f"{family} product family documentation. Ordering Information: {exact} orderable variant.",
            }],
        )
        assert result["accepted"] is True
        binding = result["binding"]
        match_strength = result["match_strength"]
        family_relationship = {
            "proven": True,
            "product_family": family,
            "orderable_variant": exact,
            "evidence_id": f"official:{_slug(manufacturer)}:{_slug(exact)}",
            "content_hash": content_hash,
            "match_strength": match_strength,
        }
        normalized_identity["product_family"] = family
        normalized_identity["orderable_variant"] = exact

    evidence_id = f"official:{_slug(manufacturer)}:{_slug(exact)}"
    record = {
        "evidence_id": evidence_id,
        "source_type": source_type,
        "source_url": source_url,
        "source_domain": domain,
        "authority": "manufacturer",
        "manufacturer": manufacturer,
        "product_family": family,
        "exact_product": exact,
        "mpn": exact,
        "document_title": f"{family or exact} official {'product page' if source_type == 'manufacturer_product_page' else 'datasheet'}",
        "verified_domain": True,
        "identity_binding": binding,
        "match_strength": match_strength,
        "extracted_fact_types": ["product_identity"],
        "retrieval_timestamp": "2026-08-09T23:00:00Z",
        "content_hash": content_hash,
        "family_relationship": deepcopy(family_relationship),
    }
    return record, normalized_identity, family_relationship


class BroadDeterministicEvidenceProvider:
    """Deterministic provider at the production PartResolutionService boundary."""

    def __init__(self):
        self.step = 0
        self.actions: list[str] = []
        self.last_architecture: dict | None = None
        self.calls: Counter = Counter()
        self.calls_by_identity: Counter = Counter()
        self.evidence_calls_by_component: Counter = Counter()
        self.normalize_calls_by_query: Counter = Counter()
        self.manufacturer_calls_by_query: Counter = Counter()
        self.terminal_calls_by_identity: Counter = Counter()
        self.state_snapshots: list[dict[str, str]] = []
        self.architecture_snapshots: list[dict] = []

    def begin_realization_step(self, *, action, context, architecture):
        self.step += 1
        self.actions.append(action)
        self.last_architecture = architecture
        self.architecture_snapshots.append(deepcopy(architecture))
        design = architecture.get("electrical_design") or {}
        self.state_snapshots.append({
            str(item.get("component_id")): str(item.get("proof_state") or item.get("part_resolution_state") or "")
            for item in design.get("selected_parts", [])
            if isinstance(item, dict)
        })

    @staticmethod
    def _candidate_from_component(component: dict, query: str) -> dict:
        identity = str(component.get("mpn") or component.get("exact_part") or query)
        return {
            "manufacturer": str(component.get("manufacturer") or ""),
            "mpn": str(component.get("mpn") or identity),
            "exact_part": identity,
            "product_code": identity,
            "product_family": str(component.get("product_family") or ""),
            "implementation_level": str(component.get("implementation_class") or "external_device"),
            "source_kind": "manufacturer",
        }

    def normalize_identity(self, query, *, component=None, constraints=None, source=None):
        self.calls["normalize_identity"] += 1
        self.normalize_calls_by_query[str(query)] += 1
        component = dict(component or {})
        if not query:
            return []
        return [self._candidate_from_component(component, str(query))]

    def search_manufacturer_candidates(self, query, *, component=None, constraints=None, source=None):
        self.calls["search_manufacturer_candidates"] += 1
        self.manufacturer_calls_by_query[str(query)] += 1
        component = dict(component or {})
        candidate = self._candidate_from_component(component, str(query))
        candidate["source_authority_verified"] = True
        candidate["source_kind"] = "manufacturer"
        return [candidate]

    def propose_product_candidates(self, query, *, component=None, constraints=None, source=None):
        self.calls["propose_product_candidates"] += 1
        component = dict(component or {})
        role_text = " ".join(str(component.get(key) or "") for key in ("id", "label", "role", "description")).casefold()
        if component.get("implementation_unresolved") is True and "reset supervisor" in role_text:
            return [{
                "manufacturer": "Support Logic",
                "mpn": "RS-100",
                "exact_part": "RS-100",
                "product_code": "RS-100",
                "implementation_level": "bare_ic",
                "source_kind": "manufacturer",
                "source_authority_verified": True,
                "interfaces": [
                    "reset_supervisor_reset_n_output", "power",
                    "external_reset_supervisor_gnd",
                ],
            }]
        return []

    def search_candidates(self, query, *, component=None, constraints=None, source=None):
        self.calls["search_candidates"] += 1
        return []

    def search_compatible_candidates(self, query, *, component=None, constraints=None, source=None):
        self.calls["search_compatible_candidates"] += 1
        component = dict(component or {})
        if str(component.get("id")) != "replaceable":
            return []
        return [{
            "manufacturer": "LinkCore",
            "mpn": "GOOD-LINK-2",
            "exact_part": "GOOD-LINK-2",
            "product_code": "GOOD-LINK-2",
            "implementation_level": "external_device",
            "source_kind": "manufacturer",
            "source_authority_verified": True,
            "interfaces": [
                "GPIO", "DATA_IN", "DATA_OUT", "Unspecified interface",
                "ACT1_OUT", "ACT2_OUT", "ACT3_OUT", "ACT4_OUT",
            ],
        }]

    def _family_for(self, identity: str) -> str:
        if identity == "NS4310DR":
            return "NS4310"
        if identity == "NMX-10B":
            return "NMX-10"
        return ""

    def _source_type_for(self, identity: str) -> str:
        if identity == "OC-C1":
            return "manufacturer_product_page"
        return "manufacturer_datasheet"

    def _full_verified(self, candidate: dict, *, include_ratings_interfaces: bool) -> dict:
        result = deepcopy(candidate)
        identity = implementation_identity(result)
        family = self._family_for(identity)
        record, normalized_identity, family_relationship = _record_for_candidate(
            result,
            source_type=self._source_type_for(identity),
            family=family,
        )
        source_url = record["source_url"]
        result.update({
            "manufacturer_domain": record["source_domain"],
            "manufacturer_domain_trusted": True,
            "manufacturer_trust_basis": "deterministic_fake_verified_official_domain",
            "source_kind": "manufacturer",
            "source_authority_verified": True,
            "source_provider": "broad_deterministic_official_provider",
            "evidence_revision": record["content_hash"],
            "evidence_ids": [record["evidence_id"]],
            "evidence_records": [record],
            "normalized_identity": normalized_identity,
            "family_relationship": family_relationship,
        })
        if record["source_type"] == "manufacturer_product_page":
            result["manufacturer_product_url"] = source_url
            result["official_product_url"] = source_url
        else:
            result["datasheet_url"] = source_url
        if not include_ratings_interfaces:
            # A documentation-only pass must not inherit rating/interface proof
            # from a prior architecture proposal. The next production recovery
            # pass therefore has a real unresolved sub-proof to extract.
            for key in (
                "ratings", "key_ratings", "specifications",
                "electrical_characteristics", "verified_ratings",
                "interfaces", "interface_contract", "electrical_interface",
            ):
                result.pop(key, None)
        result["evidence"] = {
            "document_hash": record["content_hash"],
            "evidence_ids": [record["evidence_id"]],
            "evidence_records": [deepcopy(record)],
            "normalized_identity": deepcopy(normalized_identity),
            "family_relationship": deepcopy(family_relationship),
            "required_support": [],
        }
        # The unresolved support IC carries an explicit manufacturer support
        # fact.  In this fixture the orderable device integrates the required
        # local bypassing, so production CircuitBlock synthesis can close the
        # support obligation without inventing an unverified external capacitor.
        if identity == "RS-100":
            result["evidence"]["required_support"] = [{
                "statement": "Local high-frequency decoupling is integrated in this orderable device.",
                "fact_key": "integrated_decoupling",
                "value": True,
                "unit": "",
                "page": 5,
                "evidence_id": record["evidence_id"],
                "source_authority": "manufacturer_reference",
            }]
            result["evidence_records"][0]["extracted_fact_types"] = [
                "product_identity", "support_recommendations",
            ]
            result["evidence"]["evidence_records"] = deepcopy(result["evidence_records"])
        if include_ratings_interfaces:
            result["ratings"] = {"supply_voltage_min_v": 3.0, "supply_voltage_max_v": 3.6}
            result["interfaces"] = [
                "GPIO", "DATA_IN", "DATA_OUT", "WDI", "WDI_OUT",
                "RESET_IN", "RESET_N", "SUPPLY_OUT", "GROUND_OUT", "VDD", "GND",
                "Unspecified interface", "reset supervisor RESET_N output",
                "reset_supervisor_reset_n_output", "power",
                "external reset supervisor VDD", "external reset supervisor GND",
                "external_reset_supervisor_gnd",
                "ACT1_OUT", "ACT2_OUT", "ACT3_OUT", "ACT4_OUT",
            ]
            result["interface_contract"] = {"protocol": "GPIO", "logic_voltage_v": 3.3}
            result["evidence"]["supply_ranges"] = [{"minimum_v": 3.0, "maximum_v": 3.6, "page": 2}]
            result["evidence"]["interfaces"] = ["GPIO"]
            fact_types = ["product_identity", "voltage_rating", "electrical_interface"]
            if identity == "RS-100":
                fact_types.append("support_recommendations")
            result["evidence_records"][0]["extracted_fact_types"] = fact_types
            result["evidence"]["evidence_records"] = deepcopy(result["evidence_records"])
        return result

    def resolve_evidence(self, candidate, force=False):
        result = deepcopy(dict(candidate))
        identity = implementation_identity(result)
        self.calls["resolve_evidence"] += 1
        self.calls_by_identity[identity] += 1
        self.evidence_calls_by_component[str(result.get("component_id") or "")] += 1
        if not identity:
            return result

        if identity == "OLD-LINK-1":
            return result

        # The compatible replacement is allowed to become fully verified as soon
        # as the bounded exact-product strategies prove the proposal unverifiable.
        if identity == "GOOD-LINK-2":
            return self._full_verified(result, include_ratings_interfaces=True)

        if self.step <= 1:
            result["source_kind"] = "manufacturer"
            result["source_authority_verified"] = True
            return result
        if self.step == 2:
            return self._full_verified(result, include_ratings_interfaces=True)

        return self._full_verified(result, include_ratings_interfaces=True)

    @staticmethod
    def _terminal_rows(identity: str) -> list[dict]:
        names = [
            ("DATA_IN", "input", "signal"),
            ("DATA_OUT", "output", "signal"),
            ("WDI", "input", "signal"),
            ("WDI_OUT", "output", "signal"),
            ("RESET_IN", "input", "signal"),
            ("RESET_N", "output", "signal"),
            ("ACT1_OUT", "output", "signal"),
            ("ACT2_OUT", "output", "signal"),
            ("ACT3_OUT", "output", "signal"),
            ("ACT4_OUT", "output", "signal"),
        ]
        if identity == "OC-C1":
            names.extend([
                ("SUPPLY_OUT", "output", "power"),
                ("GROUND_OUT", "output", "ground"),
            ])
        if identity == "RS-100":
            names.extend([
                ("VDD", "input", "power"),
                ("GND", "input", "ground"),
            ])
        rows = []
        for index, (name, direction, electrical_type) in enumerate(names, start=1):
            row = {
                "pin_number": str(index),
                "pin_name": name,
                "alternate_functions": [name],
                "direction": direction,
                "electrical_type": electrical_type,
                "external": True,
                "verification_status": "document_supported",
                "authority": "manufacturer",
                "page": 4,
            }
            if electrical_type == "power":
                row["power_domain"] = "3.3 V"
            elif electrical_type == "ground":
                row["power_domain"] = "0 V"
            rows.append(row)
        return rows

    def resolve_terminal_evidence(self, candidate, *, force=False, required_fields=None, unresolved_surfaces=None):
        result = deepcopy(dict(candidate))
        identity = implementation_identity(result)
        self.calls["resolve_terminal_evidence"] += 1
        self.terminal_calls_by_identity[identity] += 1
        evidence = deepcopy(result.get("evidence") or {})
        level = str(result.get("implementation_level") or "")
        if level in {"bare_ic", "discrete_component"}:
            evidence["package_pins"] = self._terminal_rows(identity)
        else:
            evidence["external_terminal_labels"] = self._terminal_rows(identity)
        result["evidence"] = evidence
        return result


def _logical_plan_from_architecture(architecture: dict) -> dict:
    design = architecture.get("electrical_design") or {}
    parts = []
    for selected in design.get("selected_parts", []):
        if not isinstance(selected, dict):
            continue
        component_id = str(selected.get("component_id") or "")
        pins = [
            {
                "number": str(item.get("physical_pin_number") or item.get("pad_number") or item.get("pin_number") or ""),
                "label": str(item.get("pin_name") or item.get("terminal") or ""),
            }
            for item in design.get("physical_terminals", [])
            if isinstance(item, dict) and str(item.get("component_id") or "") == component_id
        ]
        parts.append({
            "id": component_id,
            "source_component_ids": [component_id],
            "symbol_type": "blank_ic",
            "pins": pins,
        })
    nets = []
    for net in design.get("semantic_nets", []):
        if not isinstance(net, dict):
            continue
        nets.append({
            "id": str(net.get("id") or ""),
            "label": str(net.get("name") or net.get("label") or net.get("id") or ""),
            "net_class": str(net.get("net_class") or "SIGNAL"),
            "endpoints": [deepcopy(item) for item in net.get("endpoints", []) if isinstance(item, dict)],
        })
    return {
        "schema_version": "1.0",
        "generation_mode": "deterministic_architecture_compiler",
        "parts": parts,
        "nets": nets,
        "compiled_architecture": deepcopy(architecture),
        "architecture_change_proposals": [],
        "diagnostics": {"physical_semantic_netlist_consumed": True},
    }


def _install_schematic_route(monkeypatch, tmp_path, provider, compile_counter):
    import electrical_design.part_cache as part_cache
    import electrical_design.terminal_cache as terminal_cache
    import schematic_compiler

    _install_trusted_manufacturer_registry(monkeypatch, tmp_path)
    monkeypatch.setattr(part_cache, "DEFAULT_CACHE_ROOT", tmp_path / "part_cache")
    monkeypatch.setattr(terminal_cache, "DEFAULT_TERMINAL_CACHE_ROOT", tmp_path / "terminal_cache")
    monkeypatch.setattr(
        schematic_generation,
        "downstream_conversion_projection",
        lambda source, allow_working_architecture=False: (deepcopy(source), "canonical_architecture"),
    )
    monkeypatch.setattr(schematic_generation, "recover_missing_connection_components", lambda architecture: (architecture, []))
    monkeypatch.setattr(schematic_generation, "_electrical_realization_provider", lambda: provider)

    def compile_fake(architecture, user_request):
        compile_counter["calls"] += 1
        return _logical_plan_from_architecture(architecture)

    monkeypatch.setattr(schematic_compiler, "compile_architecture_schematic", compile_fake)
    monkeypatch.setattr(schematic_compiler, "compiler_issues", lambda plan, architecture: [])
    monkeypatch.setenv("SCHEMATIC_COMPILER_INDEPENDENT_REVIEW", "false")
    monkeypatch.setenv("SCHEMATIC_AUTO_PART_PROVIDER_SEARCH", "true")
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_OPERATIONS", "16")
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_IDENTICAL_STATES", "3")
    monkeypatch.setenv("ELECTRICAL_PART_PROVIDER_RETRY_ATTEMPTS", "1")


def _post_schematic(monkeypatch, architecture):
    class FakeRequest:
        @staticmethod
        def get_json(silent=True):
            return {"architecture": deepcopy(architecture), "user_request": "Create physical schematic"}

    monkeypatch.setattr(schematic_generation, "request", FakeRequest())
    monkeypatch.setattr(schematic_generation, "stream_with_context", lambda function: function)
    response = schematic_generation.schematic_generate_stream()
    raw = response.get_data(as_text=True) if hasattr(response, "get_data") else "".join(response.iterable)
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def _part(design: dict, component_id: str) -> dict:
    return next(item for item in design["selected_parts"] if item.get("component_id") == component_id)


def test_architecture_normalization_closure_splits_composite_before_electrical_realization():
    architecture = _normalized_zero_blocker_architecture()
    assert find_composite_implementation_identities(architecture) == []
    assert run_electronic_engine(architecture)["structural_blockers"] == []

    combo = next(item for item in architecture["components"] if item.get("id") == "combo")
    split = next(item for item in architecture["components"] if item.get("id") == "combo_reset_supervisor")
    assert combo["mpn"] == "CW100"
    assert combo["exact_part"] == "Acme CW100"
    assert "plus" not in combo["exact_part"].casefold()
    assert split.get("implementation_unresolved") is True
    assert not split.get("exact_part")
    assert "reset supervisor" in str(split.get("role") or "").casefold()

    revision = build_electrical_design_revision(architecture, advance_downstream=False)
    exact_strings = [str(item.get("exact_part") or "") for item in revision["selected_parts"]]
    assert not any(" plus " in value.casefold() for value in exact_strings)
    assert _part(revision, "combo")["mpn"] == "CW100"
    unresolved_split = _part(revision, "combo_reset_supervisor")
    assert not unresolved_split.get("mpn")
    assert not unresolved_split.get("manufacturer")
    assert not unresolved_split.get("exact_part")


def test_production_schematic_orchestration_converges_all_identity_evidence_terminal_and_erc_invariants(monkeypatch, tmp_path):
    architecture = _normalized_zero_blocker_architecture()
    architecture["electrical_design"] = build_electrical_design_revision(architecture, advance_downstream=False)
    initial = architecture["electrical_design"]
    assert initial["complete_reviewable"] is False
    assert initial["part_resolution_summary"]["resolved_component_count"] == 0

    provider = BroadDeterministicEvidenceProvider()
    compile_counter = {"calls": 0}
    _install_schematic_route(monkeypatch, tmp_path, provider, compile_counter)
    packets = _post_schematic(monkeypatch, architecture)

    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    assert "compiled_architecture" in final, final
    design = final["compiled_architecture"]["electrical_design"]
    summary = electrical_finding_summary(design.get("findings") or [])

    assert final["status"] == "complete_reviewable"
    assert final["canonical"] is True and final["can_commit"] is True
    assert design["complete_reviewable"] is True
    assert design["parts_ready"] is True
    assert design["terminal_resolution_status"] == "terminals_resolved"
    assert design["support_synthesis_status"] == "support_resolved"
    assert design["support_synthesis_summary"]["circuit_block_count"] > 0
    assert design["semantic_netlist_status"] == "netlist_resolved"
    assert design["semantic_netlist_summary"]["resolved_net_count"] > 0
    assert design["erc_status"] in {"pass", "complete_reviewable"}
    assert all(gate.get("status") in {"pass", "not_applicable"} for gate in design["deterministic_gates"])
    assert summary["blocking_root_count"] == 0
    assert compile_counter["calls"] == 1

    # Primary evidence research runs in bounded component-scoped batches and is
    # exhausted before deterministic downstream stages. This is the production
    # pass structure: first pass / unresolved-only retry, then compatibility and
    # physical realization without repeatedly rebuilding downstream artifacts.
    evidence_indexes = [index for index, action in enumerate(provider.actions) if action == "resolve_evidence"]
    assert evidence_indexes
    first_downstream_index = next(
        index for index, action in enumerate(provider.actions)
        if action in {"hydrate_physical_terminals", "synthesize_support_circuits", "rebuild_local_semantic_netlist"}
    )
    assert max(evidence_indexes) < first_downstream_index
    for required_action in (
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ):
        assert required_action in provider.actions
    assert provider.state_snapshots[0]
    evidence_action_index = evidence_indexes[-1]
    after_evidence_snapshot = provider.state_snapshots[evidence_action_index + 1]
    for component_id in ("html_module", "family_ic", "gnss", "locked", "act1"):
        assert proof_state_rank(after_evidence_snapshot[component_id]) >= proof_state_rank(PartProofState.OFFICIAL_DOCUMENT_FOUND.value)

    post_evidence_terminal_index = next(
        index for index, action in enumerate(provider.actions)
        if index > evidence_action_index and action == "hydrate_physical_terminals"
    )
    before_terminals = provider.architecture_snapshots[post_evidence_terminal_index]["electrical_design"]
    for component_id in ("html_module", "gnss", "locked", "act1"):
        staged = _part(before_terminals, component_id)
        assert staged.get("evidence_records")
        assert staged.get("ratings")
        assert staged.get("interfaces")

    html_part = _part(design, "html_module")
    html_proof = html_part["implementation_proof"]
    assert html_proof["complete"] is True
    assert not html_proof.get("missing")
    assert not html_part.get("datasheet_url")
    assert html_part.get("manufacturer_product_url")
    html_record = html_part["evidence_records"][0]
    assert html_record["source_type"] == "manufacturer_product_page"
    assert html_record["authority"] == "manufacturer"
    assert html_record["verified_domain"] is True

    family_ic = _part(design, "family_ic")
    assert family_ic["mpn"] == "NS4310DR"
    assert family_ic["product_family"] == "NS4310"
    assert family_ic["family_relationship"]["proven"] is True
    assert family_ic["evidence_records"][0]["identity_binding"] == "product_family_variant"

    gnss = _part(design, "gnss")
    assert gnss["mpn"] == "NMX-10B"
    assert gnss["product_family"] == "NMX-10"
    assert gnss["family_relationship"]["proven"] is True

    split_support = _part(design, "combo_reset_supervisor")
    assert split_support["mpn"] == "RS-100"
    assert split_support["proof_state"] == "FULLY_RESOLVED"

    replacement = _part(design, "replaceable")
    assert replacement["mpn"] == "GOOD-LINK-2"
    assert replacement.get("replacement_of_identity") == "OLD-LINK-1"
    assert replacement["proof_state"] == "FULLY_RESOLVED"

    locked = _part(design, "locked")
    assert locked["mpn"] == "LS-100"
    assert not locked.get("replacement_of_identity")
    assert locked["proof_state"] == "FULLY_RESOLVED"

    actuators = [_part(design, f"act{index}") for index in range(1, 5)]
    assert [item["mpn"] for item in actuators] == ["AX-12"] * 4
    assert all(item["proof_state"] == "FULLY_RESOLVED" for item in actuators)
    assert any(item.get("resolution_diagnostics", {}).get("family_reused") is True for item in actuators[1:])
    # One product/evidence family and one terminal catalog hydrate all four
    # instances; the four bindings do not trigger four independent discovery
    # or evidence-extraction cycles.
    assert provider.manufacturer_calls_by_query["AX-12"] <= 1
    resolved_actuator_components = [
        component_id for component_id in ("act1", "act2", "act3", "act4")
        if provider.evidence_calls_by_component[component_id] > 0
    ]
    # Component-scoped evidence batches may independently enter the provider
    # before the first family proof is durable, but at least one later identical
    # instance must reuse the established family rather than performing four
    # independent evidence cycles.
    assert resolved_actuator_components[0] == "act1"
    assert len(resolved_actuator_components) < 4
    assert provider.terminal_calls_by_identity["AX-12"] == 1

    # No composite implementation string crossed the architecture/electrical
    # boundary and every required implementation has durable evidence.
    assert all(" plus " not in str(item.get("exact_part") or "").casefold() for item in design["selected_parts"])
    assert all(item.get("evidence_ids") for item in design["selected_parts"])
    assert design["terminal_resolution_summary"]["unresolved_endpoint_ids"] == []
    assert design["terminal_resolution_summary"]["decision_endpoint_ids"] == []
    assert all(
        str(item.get("status") or item.get("verification_status") or "") in {
            "resolved", "document_supported", "deterministically_checked", "verified",
        }
        for item in design.get("physical_terminals", [])
        if item.get("required") is not False
    )


def test_official_document_progress_survives_provider_timeout_without_false_external_evidence_root(monkeypatch, tmp_path):
    from electrical_design.part_cache import NormalizedPartEvidenceCache
    from electrical_design.part_resolution import PartResolutionService

    architecture = _normalized_zero_blocker_architecture()
    component = next(item for item in architecture["components"] if item.get("id") == "locked")
    source = {
        "project_id": "timeout-monotonic-regression",
        "architecture_revision_id": "arch:timeout:1",
        "components": [deepcopy(component)],
        "connections": [],
    }
    _install_trusted_manufacturer_registry(monkeypatch, tmp_path)
    cache = NormalizedPartEvidenceCache(tmp_path / "timeout_parts")
    class DocumentationOnlyProvider(BroadDeterministicEvidenceProvider):
        def resolve_evidence(self, candidate, force=False):
            result = deepcopy(dict(candidate))
            identity = implementation_identity(result)
            if not identity:
                return result
            return self._full_verified(result, include_ratings_interfaces=False)

    provider = DocumentationOnlyProvider()
    provider.step = 3
    service = PartResolutionService(provider=provider, cache=cache)
    first = service.resolve(source, force=True)
    first_part = _part(first, "locked")
    assert proof_state_rank(first_part["proof_state"]) >= proof_state_rank(PartProofState.OFFICIAL_DOCUMENT_FOUND.value)
    first_state = first_part["proof_state"]
    first_evidence_ids = list(first_part["evidence_ids"])

    class TimeoutAfterDocs(BroadDeterministicEvidenceProvider):
        def resolve_evidence(self, candidate, force=False):
            raise TimeoutError("deterministic provider timeout after official docs")

    timeout_provider = TimeoutAfterDocs()
    timeout_provider.step = 4
    second = PartResolutionService(provider=timeout_provider, cache=cache).resolve(
        source,
        existing_revision=first,
        force=True,
    )
    second_part = _part(second, "locked")
    assert proof_state_rank(second_part["proof_state"]) >= proof_state_rank(first_state)
    assert second_part["evidence_ids"] == first_evidence_ids
    assert second_part["part_resolution_state"] != "UNRESOLVED_ROLE"
    assert second_part["current_strategy"] in {
        "rating_evidence_retrieval",
        "interface_evidence_retrieval",
        "terminal_evidence_retrieval",
        "external_evidence_or_user_supplied_contract",
    }
    assert second_part["current_strategy"] != "compatible_replacement"
    roots = [
        item for item in second.get("findings", [])
        if item.get("is_root_cause_representative") is True
    ]
    assert len(roots) <= 1
    if roots:
        assert roots[0].get("code") in {
            "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE",
            "PART_RESOLUTION.UNRESOLVED",
        }
        assert "official" not in str(roots[0].get("message") or "").casefold() or "missing" not in str(roots[0].get("message") or "").casefold()
