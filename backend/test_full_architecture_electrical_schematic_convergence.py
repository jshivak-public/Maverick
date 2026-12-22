from __future__ import annotations

from copy import deepcopy
import json
import sys
import types

import pytest


def _install_flask_stub() -> None:
    """Allow route-level orchestration tests in minimal backend test images."""
    if "flask" in sys.modules:
        return
    try:
        __import__("flask")
        return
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


_install_flask_stub()

import schematic_generation  # noqa: E402
from electrical_design.analysis import analyze_electrical_design  # noqa: E402
from electrical_design.findings import electrical_finding_summary, normalize_electrical_findings  # noqa: E402
from electrical_design.part_cache import NormalizedPartEvidenceCache  # noqa: E402
from electrical_design.realization import build_electrical_design_revision  # noqa: E402
from electrical_design.recovery import (  # noqa: E402
    AUTOMATIC_RECOVERY_EXHAUSTED,
    ElectricalRealizationRecoveryContext,
    next_realization_action,
    termination_for_context,
)
from electrical_design.support_synthesis import validate_support_circuits  # noqa: E402
from electrical_design.terminal_cache import NormalizedPhysicalTerminalCache  # noqa: E402
from electrical_design.terminal_resolution import resolve_revision_terminals  # noqa: E402
from schematic_review_regression_fixtures import reviewed_fixture  # noqa: E402


def _logical_plan():
    return {
        "schema_version": "1.0",
        "generation_mode": "logical_projection",
        "parts": [
            {"id": "a", "source_component_ids": ["a"], "symbol_type": "blank_ic"},
            {"id": "b", "source_component_ids": ["b"], "symbol_type": "blank_ic"},
        ],
        "nets": [
            {
                "id": "logical:sig1",
                "label": "SIG1",
                "net_class": "SIGNAL",
                "endpoints": [
                    {"part_id": "a", "pin": "OUT"},
                    {"part_id": "b", "pin": "IN"},
                ],
            }
        ],
        "diagnostics": {"logical_projection_only": True},
    }


def _five_part_architecture(prefix: str) -> dict:
    components = []
    for index, component_id in enumerate(("a", "b", "c", "d"), start=1):
        components.append(
            {
                "id": component_id,
                "name": f"{prefix} Device {component_id.upper()}",
                "type": "external_device",
                "implementation_class": "external_device",
                "manufacturer": "Fixture Devices",
                "exact_part": f"{prefix}-P{index}",
            }
        )
    # This exact commercial board deliberately requires the manufacturer path:
    # the architecture identity is preserved, distributor discovery returns none,
    # and official product evidence supplies only externally wireable terminals.
    components.append(
        {
            "id": "module",
            "name": f"{prefix} Control Board",
            "type": "controller board",
            "implementation_class": "board_module",
            "manufacturer": "Adafruit Industries",
            "model_number": f"{prefix}-MOD5",
            "exact_part": f"{prefix}-MOD5",
        }
    )
    architecture = {
        "project_id": f"project:{prefix}",
        "title": f"{prefix} full convergence fixture",
        "revision": 1,
        "architecture_revision_id": f"arch:{prefix}:1",
        "components": components,
        "connections": [
            {"id": "sig1", "from": "a", "to": "b", "from_pin": "OUT", "to_pin": "IN", "kind": "signal", "protocol": "GPIO"},
            {"id": "sig2", "from": "c", "to": "d", "from_pin": "OUT", "to_pin": "IN", "kind": "signal", "protocol": "GPIO"},
            {"id": "sig3", "from": "b", "to": "module", "from_pin": "OUT", "to_pin": "IN", "kind": "signal", "protocol": "GPIO"},
        ],
        "structural_blockers": [],
    }
    architecture["electrical_design"] = build_electrical_design_revision(architecture)
    summary = architecture["electrical_design"]["part_resolution_summary"]
    assert summary["required_component_count"] == 5
    assert summary["resolved_component_count"] == 0
    return architecture


class SixPassEvidenceProvider:
    """Deterministic fake evidence services; production realization stays real."""

    def __init__(self, prefix: str):
        self.prefix = prefix
        self.step = 0
        self.actions: list[str] = []
        self.manufacturer_queries: list[str] = []
        self.distributor_queries: list[str] = []
        self.evidence_queries: list[str] = []
        self.terminal_queries: list[str] = []
        self.last_architecture = None

    @property
    def module_identity(self) -> str:
        return f"{self.prefix}-MOD5"

    def begin_realization_step(self, *, action, context, architecture):
        self.step += 1
        self.actions.append(action)
        self.last_architecture = architecture

    def _available(self, identity: str) -> bool:
        first_two = {f"{self.prefix}-P1", f"{self.prefix}-P2"}
        all_five = {f"{self.prefix}-P1", f"{self.prefix}-P2", f"{self.prefix}-P3", f"{self.prefix}-P4", self.module_identity}
        return identity in (first_two if self.step <= 1 else all_five)

    def normalize_identity(self, query, *, component=None, constraints=None, source=None):
        # Force the commercial board through explicit manufacturer resolution;
        # normal exact devices can be normalized directly.
        if str(query) == self.module_identity:
            return []
        if not query:
            return []
        level = str((component or {}).get("implementation_class") or "external_device")
        return [{
            "exact_part": str(query),
            "product_code": str(query),
            "implementation_level": level,
            "source_kind": "manufacturer",
        }]

    def search_manufacturer_candidates(self, query, *, component=None, constraints=None, source=None):
        self.manufacturer_queries.append(str(query))
        if str(query) != self.module_identity or not self._available(str(query)):
            return []
        return [{
            "manufacturer": "Adafruit Industries",
            "exact_part": self.module_identity,
            "product_code": self.module_identity,
            "implementation_level": "board_module",
            "source_kind": "manufacturer",
        }]

    def search_candidates(self, query, *, component=None, constraints=None, source=None):
        self.distributor_queries.append(str(query))
        return []

    def resolve_evidence(self, candidate, force=False):
        result = dict(candidate)
        identity = str(result.get("exact_part") or result.get("product_code") or result.get("mpn") or "")
        self.evidence_queries.append(identity)
        if not identity or not self._available(identity):
            return result

        # The architecture's unverified module proposal is intentionally not
        # enough by itself. It must be rediscovered/verified by manufacturer.
        if identity == self.module_identity and str(result.get("source_kind") or "") != "manufacturer":
            return result

        level = str(result.get("implementation_level") or ("board_module" if identity == self.module_identity else "external_device"))
        result.update({
            "manufacturer": "Adafruit Industries" if identity == self.module_identity else "Fixture Devices",
            "product_code": identity,
            "implementation_level": level,
            "source_kind": "manufacturer",
            "source_provider": "fake_official_manufacturer",
            "manufacturer_product_url": (
                f"https://www.adafruit.com/product/{identity}"
                if identity == self.module_identity
                else f"https://fixture.invalid/products/{identity}"
            ),
            "evidence_revision": f"official:{identity}:rev1",
            "evidence_ids": [f"ev:{identity}"],
            "interfaces": ["GPIO"],
            "ratings": {"supply_voltage_min_v": 3.0, "supply_voltage_max_v": 3.6},
        })
        result["evidence"] = {
            "supply_ranges": [{"minimum_v": 3.0, "maximum_v": 3.6, "page": 8}],
            "interfaces": ["GPIO"],
            "external_terminal_labels": self._terminals(identity),
            "required_support": [],
            "evidence_ids": [f"ev:{identity}"],
        }
        return result

    def _terminals(self, identity: str):
        self.terminal_queries.append(identity)
        return [
            {
                "pin_number": "1",
                "pin_name": "OUT",
                "alternate_functions": ["OUT", "GPIO"],
                "direction": "output",
                "electrical_type": "signal",
                "external": True,
                "verification_status": "document_supported",
                "page": 3,
            },
            {
                "pin_number": "2",
                "pin_name": "IN",
                "alternate_functions": ["IN", "GPIO"],
                "direction": "input",
                "electrical_type": "signal",
                "external": True,
                "verification_status": "document_supported",
                "page": 3,
            },
        ]


class OnePassEvidenceProvider(SixPassEvidenceProvider):
    """Every artifact-critical implementation becomes schematic-ready in one evidence phase."""

    def _available(self, identity: str) -> bool:
        return bool(identity)


def _install_route(monkeypatch, tmp_path, provider: SixPassEvidenceProvider, compile_counter: dict):
    import electrical_design.part_cache as part_cache
    import electrical_design.terminal_cache as terminal_cache
    import schematic_compiler

    monkeypatch.setattr(part_cache, "DEFAULT_CACHE_ROOT", tmp_path / "part_cache")
    monkeypatch.setattr(terminal_cache, "DEFAULT_TERMINAL_CACHE_ROOT", tmp_path / "terminal_cache")
    monkeypatch.setattr(
        schematic_generation,
        "downstream_conversion_projection",
        lambda source, allow_working_architecture=False: (deepcopy(source), "canonical_architecture"),
    )
    monkeypatch.setattr(schematic_generation, "recover_missing_connection_components", lambda architecture: (architecture, []))
    monkeypatch.setattr(schematic_generation, "_logical_projection_schematic_plan", lambda architecture, electrical_design: deepcopy(_logical_plan()))
    monkeypatch.setattr(schematic_generation, "architecture_blockers_for_schematic", lambda architecture: [])
    monkeypatch.setattr(schematic_generation, "_electrical_realization_provider", lambda: provider)

    # Geometry compilation is outside this regression's evidence/recovery scope;
    # the route still reaches the real canonical promotion boundary exactly once.
    def compile_fake(architecture, user_request):
        compile_counter["calls"] += 1
        return {
            **deepcopy(_logical_plan()),
            "generation_mode": "deterministic_architecture_compiler",
            "compiled_architecture": deepcopy(architecture),
            "architecture_change_proposals": [],
        }

    monkeypatch.setattr(schematic_compiler, "compile_architecture_schematic", compile_fake)
    monkeypatch.setattr(schematic_compiler, "compiler_issues", lambda plan, architecture: [])
    monkeypatch.setenv("SCHEMATIC_COMPILER_INDEPENDENT_REVIEW", "false")
    monkeypatch.setenv("SCHEMATIC_AUTO_PART_PROVIDER_SEARCH", "true")
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_OPERATIONS", "12")
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_IDENTICAL_STATES", "2")


def _post(monkeypatch, architecture):
    class FakeRequest:
        @staticmethod
        def get_json(silent=True):
            return {"architecture": deepcopy(architecture), "user_request": "Create schematic"}

    monkeypatch.setattr(schematic_generation, "request", FakeRequest())
    monkeypatch.setattr(schematic_generation, "stream_with_context", lambda fn: fn)
    response = schematic_generation.schematic_generate_stream()
    raw = response.get_data(as_text=True) if hasattr(response, "get_data") else "".join(response.iterable)
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def test_full_route_progressively_converges_0_of_5_to_complete_reviewable(monkeypatch, tmp_path):
    architecture = _five_part_architecture("FULL5")
    provider = SixPassEvidenceProvider("FULL5")
    compile_counter = {"calls": 0}
    _install_route(monkeypatch, tmp_path, provider, compile_counter)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    recovery_candidates = [
        packet["data"] for packet in packets
        if packet.get("type") == "candidate" and packet.get("data", {}).get("electrical_realization_recovery")
    ]

    # Production orchestration is intentionally component-scoped. Do not lock
    # this regression to one mocked action ordering: small terminal/evidence
    # batches may interleave as independent subgraphs become ready. Assert the
    # release-relevant phases and progressive milestones instead.
    assert provider.actions[0] == "resolve_evidence"
    for required_action in (
        "resolve_evidence",
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ):
        assert required_action in provider.actions
    assert provider.actions.count("resolve_evidence") >= 2

    # Network-backed part work checkpoints one implementation at a time. The
    # first committed recovery candidate must therefore show the first 1/5
    # milestone instead of depending on an obsolete two-part batch size.
    assert recovery_candidates[0]["progress"]["primary_parts"] == {"completed": 1, "total": 5}
    assert any(candidate["progress"]["pins_verified"]["completed"] > 0 for candidate in recovery_candidates)
    assert any(candidate["progress"]["primary_parts"] == {"completed": 5, "total": 5} for candidate in recovery_candidates)
    assert any(
        candidate["compiled_architecture"]["electrical_design"].get("support_synthesis_status") == "support_resolved"
        for candidate in recovery_candidates
    )
    assert any(
        candidate["compiled_architecture"]["electrical_design"].get("semantic_netlist_status") == "netlist_resolved"
        for candidate in recovery_candidates
    )

    assert final["status"] == "complete_reviewable"
    assert final["canonical"] is True
    assert final["can_commit"] is True
    assert final["progress"]["blocking_roots"] == 0
    assert compile_counter["calls"] == 1

    realization = final["compiled_architecture"]["electrical_design"]
    part_summary = realization["part_resolution_summary"]
    terminal_summary = realization["terminal_resolution_summary"]
    support_summary = realization["support_synthesis_summary"]
    semantic_summary = realization["semantic_netlist_summary"]
    assert realization["complete_reviewable"] is True
    assert realization["parts_ready"] is True
    assert part_summary["resolved_component_count"] == part_summary["required_component_count"] == 5
    assert realization["terminal_resolution_status"] == "terminals_resolved"
    assert terminal_summary["unresolved_endpoint_ids"] == []
    assert terminal_summary["decision_endpoint_ids"] == []
    assert terminal_summary["resolved_endpoint_count"] > 0
    assert realization["support_synthesis_status"] == "support_resolved"
    assert support_summary["unresolved_component_ids"] == []
    assert realization["semantic_netlist_status"] == "netlist_resolved"
    assert semantic_summary["resolved_net_count"] >= 3
    assert realization["wiring_ready"] is True
    assert realization["erc_status"] in {"pass", "complete_reviewable"}
    assert all(gate.get("status") == "pass" for gate in realization["deterministic_gates"])

    # A connected logical draft remains available at every intermediate stage,
    # but no intermediate candidate can acquire canonical authority.
    all_candidates = [packet["data"] for packet in packets if packet.get("type") == "candidate"]
    assert len(all_candidates) >= 13  # initial logical projection + progressive recovery snapshots
    assert all(candidate.get("schematic_plan") for candidate in all_candidates)
    assert all(candidate.get("canonical") is False and candidate.get("can_commit") is False for candidate in all_candidates)
    assert all(candidate.get("preview_only") is True for candidate in all_candidates)

    messages = [
        str(packet.get("event", {}).get("message") or "")
        for packet in packets
        if packet.get("type") == "progress"
    ]
    expected_fragments = [
            "Selecting primary parts",
        "Resolving evidence",
        "Resolving physical terminals",
        "Synthesizing support circuits",
        "Compiling physical netlist",
        "Running electrical checks",
        "Complete reviewable",
    ]
    positions = []
    for fragment in expected_fragments:
        position = next((index for index, message in enumerate(messages) if fragment in message), None)
        assert position is not None, (fragment, messages)
        positions.append(position)
    assert positions == sorted(positions)

    # Exact commercial module succeeds without a distributor hit becoming a
    # practical gateway: official manufacturer evidence and external terminal
    # documentation are sufficient.
    assert provider.module_identity in provider.manufacturer_queries
    # Once trusted manufacturer documentation is already known, the evidence
    # fast path must consume it before spending time on distributor discovery.
    assert provider.module_identity not in provider.distributor_queries
    assert provider.module_identity in provider.evidence_queries
    assert provider.module_identity in provider.terminal_queries


def test_full_route_releases_through_actual_deterministic_schematic_compiler(monkeypatch, tmp_path):
    """Prove the same converged realization can cross the real schematic compiler boundary."""
    import schematic_compiler

    actual_compile = schematic_compiler.compile_architecture_schematic
    actual_issues = schematic_compiler.compiler_issues
    architecture = _five_part_architecture("FULLCOMP")
    provider = OnePassEvidenceProvider("FULLCOMP")
    compile_counter = {"calls": 0}
    _install_route(monkeypatch, tmp_path, provider, compile_counter)

    # _install_route isolates external services. Restore the real deterministic
    # compiler but wrap it with a spy so the production stream boundary proves
    # exactly-once invocation for the successful final candidate.
    actual_compile_counter = {"calls": 0}

    def compile_spy(architecture, user_request):
        actual_compile_counter["calls"] += 1
        return actual_compile(architecture, user_request)

    monkeypatch.setattr(schematic_compiler, "compile_architecture_schematic", compile_spy)
    monkeypatch.setattr(schematic_compiler, "compiler_issues", actual_issues)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    recovery_candidates = [
        packet["data"] for packet in packets
        if packet.get("type") == "candidate" and packet.get("data", {}).get("electrical_realization_recovery")
    ]

    assert provider.actions[0] == "resolve_evidence"
    for required_action in (
        "resolve_evidence",
        "hydrate_physical_terminals",
        "synthesize_support_circuits",
        "rebuild_local_semantic_netlist",
        "review_implementation_compatibility",
        "run_local_erc",
    ):
        assert required_action in provider.actions
    assert any(candidate["progress"]["primary_parts"] == {"completed": 5, "total": 5} for candidate in recovery_candidates)
    assert any(
        candidate["compiled_architecture"]["electrical_design"]["terminal_resolution_status"] == "terminals_resolved"
        for candidate in recovery_candidates
    )
    assert any(
        candidate["compiled_architecture"]["electrical_design"]["support_synthesis_status"] == "support_resolved"
        for candidate in recovery_candidates
    )
    assert any(
        candidate["compiled_architecture"]["electrical_design"]["semantic_netlist_status"] == "netlist_resolved"
        for candidate in recovery_candidates
    )
    assert recovery_candidates[-1]["progress"]["blocking_roots"] == 0
    assert final["status"] == "complete_reviewable"
    assert final["canonical"] is True
    assert final["can_commit"] is True
    assert final["blockers"] == []
    assert final["compiled_architecture"]["electrical_design"]["complete_reviewable"] is True
    assert actual_compile_counter["calls"] == 1
    assert final["schematic_plan"]["diagnostics"]["compiler_invocation_count"] == 1
    assert len(final["schematic_plan"]["parts"]) == 5
    assert len(final["schematic_plan"]["nets"]) >= 3
    assert final["schematic_plan"]["generation_mode"] == "semantic_netlist_projection"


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
        "implementation_level": "bare_ic",
        "selection_status": "document_supported" if resolved else "unresolved",
    }


def _terminal(component_id: str, index: int, *, resolved: bool = False) -> dict:
    return {
        "id": f"term:{component_id}:{index}",
        "component_id": component_id,
        "part_id": f"part:{component_id}",
        "terminal": f"P{index}",
        "physical_pin_number": str(index) if resolved else "",
        "pin_name": f"P{index}",
        "status": "document_supported" if resolved else "unresolved",
    }


def _finding(code: str, subject_type: str, subject_id: str, **extra) -> dict:
    return {
        "code": code,
        "severity": "blocker",
        "subject_type": subject_type,
        "subject_id": subject_id,
        "message": f"fixture {code} {subject_id}",
        **extra,
    }


def test_eleven_unresolved_required_parts_cannot_be_zero_root_exhaustion():
    component_ids = [f"part{i}" for i in range(11)]
    terminals = []
    raw_findings = []
    for index in range(125):
        component_id = component_ids[index % len(component_ids)]
        terminal = _terminal(component_id, index + 1)
        terminals.append(terminal)
        raw_findings.append(_finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", terminal["id"]))

    design = {
        "implementation_roles": [_role(component_id) for component_id in component_ids],
        "selected_parts": [_part(component_id, resolved=False) for component_id in component_ids],
        "part_resolution_status": "parts_unresolved",
        "parts_ready": False,
        "part_resolution_summary": {
            "required_component_count": 11,
            "resolved_component_count": 0,
            "required_component_ids": component_ids,
            "unresolved_component_ids": component_ids,
        },
        "physical_terminals": terminals,
        "semantic_nets": [],
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": raw_findings,
    }
    normalized = normalize_electrical_findings(design)
    design["findings"] = normalized
    summary = electrical_finding_summary(normalized)
    assert summary["blocking_root_count"] == 11
    assert summary["pending_dependency_count"] == 125

    context = ElectricalRealizationRecoveryContext(max_global_operations=8)
    context.record_state(design, normalized, action="initial", diagnostics={})
    stop = termination_for_context(design, normalized, context)
    assert stop is None or stop[0] != AUTOMATIC_RECOVERY_EXHAUSTED
    assert context.operation_count == 0
    assert next_realization_action(design, context, normalized) in {"resolve_primary_parts", "resolve_evidence"}


def test_one_unresolved_part_collapses_20_terminals_10_nets_and_8_erc_checks_to_one_root():
    component_id = "mcu"
    peer_id = "peer"
    terminals = [_terminal(component_id, index) for index in range(1, 21)]
    semantic_nets = []
    findings = [
        _finding("PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED", "physical_terminal", terminal["id"])
        for terminal in terminals
    ]
    for index in range(10):
        net_id = f"net:{index}"
        semantic_nets.append({
            "id": net_id,
            "endpoints": [
                {"component_id": component_id, "part_id": f"part:{component_id}", "resolved": False},
                {"component_id": peer_id, "part_id": f"part:{peer_id}", "resolved": True},
            ],
        })
        findings.append(_finding("SEMANTIC_NETLIST.MISSING_PHYSICAL_ENDPOINT", "semantic_net", net_id))
    for index in range(8):
        net_id = f"net:{index}"
        findings.append(_finding("ERC.MISSING_RETURN", "semantic_net", net_id, metadata={"affected_nets": [net_id]}))

    design = {
        "implementation_roles": [_role(component_id), _role(peer_id)],
        "selected_parts": [_part(component_id, resolved=False), _part(peer_id, resolved=True)],
        "part_resolution_summary": {
            "required_component_count": 2,
            "resolved_component_count": 1,
            "required_component_ids": [component_id, peer_id],
            "resolved_component_ids": [peer_id],
            "unresolved_component_ids": [component_id],
        },
        "physical_terminals": terminals,
        "semantic_nets": semantic_nets,
        "interface_intents": [],
        "circuit_blocks": [],
        "circuit_components": [],
        "findings": findings,
    }
    normalized = normalize_electrical_findings(design)
    summary = electrical_finding_summary(normalized)
    root = next(item for item in normalized if item.get("code") == "PART_RESOLUTION.UNRESOLVED")
    assert summary["blocking_root_count"] == 1
    assert summary["pending_dependency_count"] == 38
    assert root["affected_dependent_counts"] == {
        "physical_terminal_count": 20,
        "semantic_net_count": 10,
        "support_check_count": 0,
        "erc_check_count": 8,
        "other_count": 0,
        "total": 38,
    }

    # Once the part prerequisite is real, the terminal obligations stop hiding
    # behind part resolution and become active electrical checks.
    resolved = deepcopy(design)
    resolved["selected_parts"][0] = _part(component_id, resolved=True)
    resolved["part_resolution_summary"] = {
        "required_component_count": 2,
        "resolved_component_count": 2,
        "required_component_ids": [component_id, peer_id],
        "resolved_component_ids": [component_id, peer_id],
        "unresolved_component_ids": [],
    }
    activated = normalize_electrical_findings(resolved)
    terminal_findings = [item for item in activated if item.get("code") == "PHYSICAL_TERMINAL.MANDATORY_POWER_OMITTED"]
    assert len(terminal_findings) == 20
    assert all(item.get("classification") == "blocker" for item in terminal_findings)
    assert not any(item.get("dependency_root_id") for item in terminal_findings)


def _evaluate_reviewed(design: dict) -> dict:
    body = deepcopy(design)
    support_findings = validate_support_circuits(body)
    body["findings"] = support_findings
    if any(str(item.get("severity") or "").lower() == "blocker" for item in support_findings):
        body["support_ready"] = False
    return analyze_electrical_design(body)


def _remove_ground(design):
    design["semantic_nets"] = [net for net in design["semantic_nets"] if net["id"] != "net:gnd"]


def _remove_decoupling(design):
    design["circuit_components"] = [item for item in design["circuit_components"] if "decoupling" not in item["id"]]


def _remove_i2c_pullup(design):
    design["circuit_components"] = [item for item in design["circuit_components"] if "pullup" not in item["id"]]


def _overvoltage(design):
    next(item for item in design["physical_terminals"] if item["id"] == "term:load:VCC")["recommended_operating_range"] = {"voltage_max": 2.5, "unit": "V"}


def _underrated_current(design):
    next(item for item in design["datasheet_facts"] if item["fact_key"] == "source_continuous_current_capacity")["value"] = 0.25


@pytest.mark.parametrize(
    "fixture_name,mutator,expected_code",
    [
        ("esp32_module_system", _overvoltage, "ERC.OVERVOLTAGE"),
        ("battery_powered_sensor", _remove_ground, "ERC.MISSING_RETURN"),
        ("i2c_mixed_voltage_sensor_node", _remove_i2c_pullup, "SUPPORT.MISSING_COMPONENT"),
        ("stm32_bare_mcu_board", _remove_decoupling, "SUPPORT.MISSING_COMPONENT"),
        ("battery_powered_sensor", _underrated_current, "ERC.INSUFFICIENT_CURRENT_CAPACITY"),
    ],
    ids=["overvoltage", "missing-ground", "missing-pullup", "missing-decoupling", "insufficient-current"],
)
def test_complete_reviewable_designs_reopen_as_real_blockers_after_deterministic_safety_mutation(fixture_name, mutator, expected_code):
    baseline = _evaluate_reviewed(reviewed_fixture(fixture_name))
    assert baseline["complete_reviewable"] is True
    assert all(gate.get("status") == "pass" for gate in baseline["deterministic_gates"])

    mutated = reviewed_fixture(fixture_name)
    mutator(mutated)
    result = _evaluate_reviewed(mutated)
    blocker_codes = {
        str(item.get("code") or "")
        for item in result.get("findings", [])
        if str(item.get("classification") or item.get("severity") or "").lower() == "blocker"
        and item.get("is_root_cause_representative") is True
    }
    assert expected_code in blocker_codes
    assert result["complete_reviewable"] is False


def test_complete_design_duplicate_pin_allocation_is_a_real_terminal_blocker(tmp_path):
    def selected(component_id, level="bare_ic"):
        return {
            "id": f"part:{component_id}",
            "component_id": component_id,
            "manufacturer": "Fixture",
            "mpn": component_id.upper(),
            "implementation_level": level,
            "selection_status": "document_supported",
            "evidence_revision": "revA",
            "evidence_ids": ["ev:pin"],
        }

    def endpoint(component_id, role, direction, protocol, hint):
        return {
            "component_id": component_id,
            "logical_role": role,
            "direction": direction,
            "protocol": protocol,
            "voltage_domain": "3.3V",
            "physical_terminal": hint,
            "physical_terminal_status": "proposed",
        }

    revision = {
        "architecture_revision_id": "arch:dup:full-pipeline",
        "parts_ready": True,
        "findings": [],
        "electrical_requirements": [],
        "selected_parts": [selected("mcu"), selected("uart", "prebuilt_module"), selected("pwm", "prebuilt_module")],
        "implementation_roles": [
            _role("mcu", "bare_ic"),
            _role("uart", "prebuilt_module"),
            _role("pwm", "prebuilt_module"),
        ],
        "interface_intents": [
            {
                "id": "intent:uart",
                "architecture_interface_id": "uart",
                "protocol": "UART",
                "source": endpoint("mcu", "UART_TX", "output", "UART", "PA9"),
                "target": endpoint("uart", "UART_RX", "input", "UART", "RX"),
            },
            {
                "id": "intent:pwm",
                "architecture_interface_id": "pwm",
                "protocol": "PWM",
                "source": endpoint("mcu", "PWM", "output", "PWM", "PA9"),
                "target": endpoint("pwm", "PWM", "input", "PWM", "IN"),
            },
        ],
    }
    components = [
        {
            "id": "mcu",
            "verified_physical_terminals": [
                {
                    "physical_pin_number": "42",
                    "pin_name": "PA9",
                    "alternate_functions": ["USART1_TX", "PWM"],
                    "electrical_type": "signal",
                    "direction": "output",
                    "verification_status": "document_supported",
                    "evidence_id": "ev:pin",
                    "exclusive": True,
                }
            ],
        },
        {
            "id": "uart",
            "verified_physical_terminals": [
                {
                    "physical_pin_number": "1",
                    "pin_name": "RX",
                    "alternate_functions": ["UART_RX"],
                    "electrical_type": "signal",
                    "direction": "input",
                    "verification_status": "document_supported",
                    "evidence_id": "ev:pin",
                }
            ],
        },
        {
            "id": "pwm",
            "verified_physical_terminals": [
                {
                    "physical_pin_number": "1",
                    "pin_name": "IN",
                    "alternate_functions": ["PWM"],
                    "electrical_type": "signal",
                    "direction": "input",
                    "verification_status": "document_supported",
                    "evidence_id": "ev:pin",
                }
            ],
        },
    ]
    result = resolve_revision_terminals(
        revision,
        components=components,
        part_cache=NormalizedPartEvidenceCache(tmp_path / "parts"),
        terminal_cache=NormalizedPhysicalTerminalCache(tmp_path / "terminals"),
    )
    duplicate = [item for item in result["findings"] if item.get("code") == "PHYSICAL_TERMINAL.DUPLICATE_OWNERSHIP"]
    assert duplicate
    assert any(str(item.get("classification") or item.get("severity") or "").lower() == "blocker" for item in duplicate)
    assert result["wiring_ready"] is False
