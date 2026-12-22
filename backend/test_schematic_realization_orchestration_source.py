from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import json

import schematic_generation
from electrical_design.findings import electrical_finding_summary
from electrical_design.realization import build_electrical_design_revision


def _architecture(prefix: str, *, unavailable_last: bool = False):
    components = []
    for index, component_id in enumerate(("a", "b", "c", "d"), start=1):
        component = {
            "id": component_id,
            "name": f"{prefix} Device {component_id.upper()}",
            "type": "external_device",
            "implementation_class": "external_device",
        }
        if not (unavailable_last and component_id == "d"):
            component["exact_part"] = f"{prefix}-P{index}"
        components.append(component)
    architecture = {
        "project_id": f"project:{prefix}",
        "title": f"{prefix} realization fixture",
        "revision": 1,
        "architecture_revision_id": f"arch:{prefix}:1",
        "components": components,
        "connections": [
            {"id": "sig1", "from": "a", "to": "b", "from_pin": "OUT", "to_pin": "IN", "kind": "signal", "protocol": "GPIO"},
            {"id": "sig2", "from": "c", "to": "d", "from_pin": "OUT", "to_pin": "IN", "kind": "signal", "protocol": "GPIO"},
        ],
    }
    architecture["electrical_design"] = build_electrical_design_revision(architecture)
    assert architecture["electrical_design"]["part_resolution_summary"]["resolved_component_count"] == 0
    assert architecture["electrical_design"]["part_resolution_summary"]["required_component_count"] == 4
    return architecture


class FakePartDiscoveryProvider:
    def __init__(self):
        self.calls = []

    def normalize(self, component, query):
        self.calls.append((component.get("id"), query))
        if not query:
            return []
        return [{
            "exact_part": query,
            "product_code": query,
            "implementation_level": component.get("implementation_class"),
            "source_kind": "manufacturer",
        }]


class FakeManufacturerEvidenceProvider:
    def __init__(self, owner):
        self.owner = owner
        self.calls = []

    def resolve(self, candidate):
        identity = str(candidate.get("exact_part") or candidate.get("product_code") or "")
        self.calls.append(identity)
        if not self.owner.product_available(identity):
            return dict(candidate)
        result = dict(candidate)
        result.update({
            "manufacturer": "Fixture Hardware",
            "product_code": identity,
            "implementation_level": "external_device",
            "source_kind": "manufacturer",
            "source_provider": "fake_manufacturer",
            "evidence_revision": f"fixture:{identity}:rev1",
            "evidence_ids": [f"ev:{identity}"],
            "interfaces": ["GPIO"],
            "ratings": {"supply_voltage_min_v": 3.0, "supply_voltage_max_v": 3.6},
        })
        return result


class FakeDatasheetFactsProvider:
    def __init__(self):
        self.calls = []

    def facts(self, identity):
        self.calls.append(identity)
        return {
            "supply_ranges": [{"minimum_v": 3.0, "maximum_v": 3.6, "page": 8}],
            "interfaces": ["GPIO"],
        }


class FakePhysicalTerminalProvider:
    def __init__(self):
        self.calls = []

    def terminals(self, identity):
        self.calls.append(identity)
        return [{
            "pin_number": "1", "pin_name": "OUT", "alternate_functions": ["OUT", "GPIO"],
            "direction": "output", "electrical_type": "signal", "external": True,
            "verification_status": "document_supported", "page": 3,
        }, {
            "pin_number": "2", "pin_name": "IN", "alternate_functions": ["IN", "GPIO"],
            "direction": "input", "electrical_type": "signal", "external": True,
            "verification_status": "document_supported", "page": 3,
        }]


class FakeSupportRequirementsProvider:
    def __init__(self):
        self.calls = []

    def requirements(self, identity):
        self.calls.append(identity)
        # Explicitly empty is authoritative for this external-device fixture;
        # the support stage still executes as a distinct production pass.
        return []


class DeterministicElectricalEvidenceProvider:
    """Provider-level fixture; production realization functions remain real."""

    def __init__(self, prefix: str, *, unavailable_identity: str = ""):
        self.prefix = prefix
        self.unavailable_identity = unavailable_identity
        self.step = 0
        self.actions = []
        self.last_architecture = None
        self.discovery = FakePartDiscoveryProvider()
        self.manufacturer = FakeManufacturerEvidenceProvider(self)
        self.datasheet = FakeDatasheetFactsProvider()
        self.terminals = FakePhysicalTerminalProvider()
        self.support = FakeSupportRequirementsProvider()

    def begin_realization_step(self, *, action, context, architecture):
        self.step += 1
        self.actions.append(action)
        self.last_architecture = architecture

    def product_available(self, identity: str) -> bool:
        if not identity or identity == self.unavailable_identity:
            return False
        first_two = {f"{self.prefix}-P1", f"{self.prefix}-P2"}
        if self.step <= 1:
            return identity in first_two
        return identity in {f"{self.prefix}-P1", f"{self.prefix}-P2", f"{self.prefix}-P3", f"{self.prefix}-P4"}

    def normalize_identity(self, query, *, component=None, constraints=None, source=None):
        return self.discovery.normalize(component or {}, query)

    def search_manufacturer_candidates(self, query, *, component=None, constraints=None, source=None):
        # Manufacturer discovery is deliberately distinct from evidence
        # extraction even though this fixture's exact identity is already known.
        return []

    def search_candidates(self, query, *, component=None, constraints=None, source=None):
        # A permanently unavailable generic role intentionally yields no exact
        # physical product candidate; this creates one genuine part root.
        return []

    def resolve_evidence(self, candidate, force=False):
        result = self.manufacturer.resolve(candidate)
        identity = str(result.get("exact_part") or result.get("product_code") or "")
        if not self.product_available(identity):
            return result
        evidence_id = f"ev:{identity}"
        result["evidence"] = {
            **self.datasheet.facts(identity),
            "external_terminal_labels": self.terminals.terminals(identity),
            "required_support": self.support.requirements(identity),
            "evidence_ids": [evidence_id],
        }
        return result


def _logical_plan():
    return {
        "schema_version": "1.0",
        "generation_mode": "logical_projection",
        "parts": [{"id": "a", "source_component_ids": ["a"], "symbol_type": "blank_ic"}, {"id": "b", "source_component_ids": ["b"], "symbol_type": "blank_ic"}],
        "nets": [{"id": "logical:sig1", "label": "SIG1", "net_class": "SIGNAL", "endpoints": [{"part_id": "a", "pin": "OUT"}, {"part_id": "b", "pin": "IN"}]}],
        "diagnostics": {"logical_projection_only": True},
    }


def _install_endpoint(monkeypatch, tmp_path, provider, compile_counter):
    import electrical_design.part_cache as part_cache
    import electrical_design.terminal_cache as terminal_cache
    import schematic_compiler

    monkeypatch.setattr(part_cache, "DEFAULT_CACHE_ROOT", tmp_path / "part_cache")
    monkeypatch.setattr(terminal_cache, "DEFAULT_TERMINAL_CACHE_ROOT", tmp_path / "terminal_cache")
    monkeypatch.setattr(schematic_generation, "downstream_conversion_projection", lambda source, allow_working_architecture=False: (deepcopy(source), "canonical_architecture"))
    monkeypatch.setattr(schematic_generation, "recover_missing_connection_components", lambda architecture: (architecture, []))
    monkeypatch.setattr(schematic_generation, "_logical_projection_schematic_plan", lambda architecture, electrical_design: deepcopy(_logical_plan()))
    monkeypatch.setattr(schematic_generation, "architecture_blockers_for_schematic", lambda architecture: [])
    monkeypatch.setattr(schematic_generation, "_electrical_realization_provider", lambda: provider)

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
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_ITERATIONS", "8")
    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_MAX_IDENTICAL_STATES", "2")


def _post(monkeypatch, architecture):
    class FakeRequest:
        @staticmethod
        def get_json(silent=True):
            return {"architecture": deepcopy(architecture), "user_request": "Create schematic"}

    monkeypatch.setattr(schematic_generation, "request", FakeRequest())
    monkeypatch.setattr(schematic_generation, "stream_with_context", lambda function: function)
    response = schematic_generation.schematic_generate_stream()
    raw = response.get_data(as_text=True) if hasattr(response, "get_data") else "".join(response.iterable)
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def test_real_endpoint_uses_production_realization_stages_for_six_pass_release(monkeypatch, tmp_path):
    prefix = "RUNTIME6"
    architecture = _architecture(prefix)
    provider = DeterministicElectricalEvidenceProvider(prefix)
    compile_counter = {"calls": 0}
    _install_endpoint(monkeypatch, tmp_path, provider, compile_counter)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    recovery_candidates = [packet["data"] for packet in packets if packet.get("type") == "candidate" and packet["data"].get("electrical_realization_recovery")]

    assert provider.actions == [
        "resolve_evidence", "resolve_evidence", "hydrate_physical_terminals",
        "synthesize_support_circuits", "rebuild_local_semantic_netlist", "run_local_erc",
    ]
    assert recovery_candidates[0]["progress"]["primary_parts"] == {"completed": 2, "total": 4}
    assert recovery_candidates[1]["progress"]["primary_parts"] == {"completed": 4, "total": 4}
    assert recovery_candidates[1]["progress"]["pins_verified"]["completed"] == 0
    assert recovery_candidates[2]["progress"]["pins_verified"]["completed"] > 0
    assert recovery_candidates[3]["progress"]["support_circuits"]["completed"] == recovery_candidates[3]["progress"]["support_circuits"]["total"]
    assert recovery_candidates[4]["progress"]["physical_netlist_authoritative"] is True
    assert final["status"] == "complete_reviewable"
    assert final["canonical"] is True and final["can_commit"] is True
    assert [stage["stage"] for stage in final["progress"]["realization_stages"]] == [
        "PART_SELECTION",
        "PART_EVIDENCE",
        "PHYSICAL_TERMINALS",
        "SUPPORT_SYNTHESIS",
        "SEMANTIC_NETLIST",
        "ELECTRICAL_ANALYSIS",
        "ERC_REPAIR",
        "COMPLETE_REVIEWABLE",
    ]
    assert all(stage["status"] == "complete" for stage in final["progress"]["realization_stages"])
    for stage in final["progress"]["realization_stages"]:
        assert set(stage) >= {
            "status",
            "required_count",
            "resolved_count",
            "unresolved_ids",
            "pending_dependency_count",
            "blocking_root_ids",
            "next_action",
        }
    progress_messages = [
        packet.get("event", {}).get("message", "")
        for packet in packets
        if packet.get("type") == "progress"
    ]
    assert "Resolving primary parts — 0/4" in progress_messages
    assert "Resolving primary parts — 2/4" in progress_messages
    assert "Resolving primary parts — 4/4" in progress_messages
    assert any(message.startswith("Resolving physical terminals — 0/") for message in progress_messages)
    assert any(message.startswith("Resolving physical terminals — ") and not message.startswith("Resolving physical terminals — 0/") for message in progress_messages)
    assert "Synthesizing support circuits" in "\n".join(progress_messages)
    assert "Compiling physical netlist" in progress_messages
    assert "Running electrical checks" in progress_messages
    assert compile_counter["calls"] == 1
    assert provider.discovery.calls and provider.manufacturer.calls
    assert provider.datasheet.calls and provider.terminals.calls and provider.support.calls


def test_permanently_unavailable_product_stalls_with_one_root_and_preserves_working_candidate(monkeypatch, tmp_path):
    prefix = "STALL1"
    architecture = _architecture(prefix, unavailable_last=True)
    architecture["canonical_schematic"] = {"id": "canonical:previous", "content_hash": "previous-safe"}
    original_canonical = deepcopy(architecture["canonical_schematic"])
    provider = DeterministicElectricalEvidenceProvider(prefix, unavailable_identity=f"{prefix}-P4")
    compile_counter = {"calls": 0}
    _install_endpoint(monkeypatch, tmp_path, provider, compile_counter)

    packets = _post(monkeypatch, architecture)
    final = next(packet["data"] for packet in reversed(packets) if packet.get("type") == "final")
    candidates = [packet["data"] for packet in packets if packet.get("type") == "candidate"]
    design = provider.last_architecture["electrical_design"]
    summary = electrical_finding_summary(design["findings"])

    assert final["canonical"] is False and final["can_commit"] is False
    assert final["working_candidate"] is True and final["schematic_plan"]["nets"]
    assert "did not converge" in final["message"].lower()
    assert final["automatic_stop"]["category"] in {
        "AUTOMATIC_RECOVERY_EXHAUSTED",
        "WAITING_FOR_EXTERNAL_EVIDENCE",
    }
    assert final["automatic_stop"]["reason"] in {
        "provider_failures_exhausted",
        "manufacturer_or_document_evidence_unavailable",
        "no_measurable_progress_after_real_actions",
        "identical_real_action_state_repeated",
        "identical_meaningful_revision_repeated",
        "global_operation_budget_exhausted",
    }
    assert compile_counter["calls"] == 0
    assert architecture["canonical_schematic"] == original_canonical
    representative_roots = [
        item for item in design["findings"]
        if item.get("is_root_cause_representative") is True
        and item.get("code") in {
            "PART_RESOLUTION.UNRESOLVED",
            "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE",
        }
    ]
    assert len(representative_roots) == 1
    assert summary["blocking_root_count"] == (1 if representative_roots[0]["code"] == "PART_RESOLUTION.UNRESOLVED" else 0)
    assert summary["pending_dependency_count"] > 0
    root_id = representative_roots[0]["root_cause_id"]
    pending = [item for item in design["findings"] if item.get("classification") == "pending_dependency"]
    assert any(item.get("code") == "ELECTRICAL_REALIZATION.PHYSICAL_TERMINAL_UNRESOLVED" and item.get("dependency_root_id") == root_id for item in pending)
    assert any(item.get("code") == "SEMANTIC_NETLIST.PENDING_DEPENDENCY" and item.get("subject_id") == "sig2" and item.get("dependency_root_id") == root_id for item in pending)
    assert design["semantic_netlist_status"] == "netlist_pending_dependency"
    assert design["semantic_netlist_drafts"]
    assert [item["subject_id"] for item in representative_roots] == ["d"]
    assert all(candidate.get("canonical") is False for candidate in candidates)


# Static contract coverage remains useful for unrelated API/UI wiring, but is
# intentionally not used as evidence that realization convergence works.
def test_schematic_auditor_compact_payload_contract_remains_present():
    root = Path(__file__).resolve().parent.parent
    api_contract = (root / "backend" / "api_contract.py").read_text(encoding="utf-8")
    app = (root / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "compactSchematicStateForApi" in app
    assert '"/api/schematic/auditor/run"' in api_contract
