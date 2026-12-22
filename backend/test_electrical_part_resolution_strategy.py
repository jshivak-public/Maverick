from __future__ import annotations

from copy import deepcopy

import pytest

import electrical_design.manufacturer_registry as registry_module
from electrical_design.findings import normalize_revision_findings
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService


class StrategyProvider:
    def __init__(self, *, normalized=None, manufacturer=None, proposal=None, search=None, replacement=None):
        self.normalized = deepcopy(normalized or {})
        self.manufacturer = deepcopy(manufacturer or {})
        self.proposal = deepcopy(proposal or {})
        self.search = deepcopy(search or {})
        self.replacement = deepcopy(replacement or {})
        self.calls: list[tuple[str, str, str]] = []
        self.resolve_calls = 0

    @staticmethod
    def _values(mapping, query):
        value = mapping.get(query, [])
        return deepcopy(value if isinstance(value, list) else [value])

    def normalize_identity(self, query, *, component=None, **_kwargs):
        self.calls.append(("normalize_identity", query, (component or {}).get("id", "")))
        return self._values(self.normalized, query)

    def search_manufacturer_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("search_manufacturer_candidates", query, (component or {}).get("id", "")))
        return self._values(self.manufacturer, query)

    def search_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("search_candidates", query, (component or {}).get("id", "")))
        mapping = self.replacement if query in self.replacement else self.search
        values = self._values(mapping, query)
        for value in values:
            value.setdefault("source_kind", "distributor")
            value.setdefault("source_provider", "DigiKey")
        return values

    def propose_product_candidates(self, query, *, component=None, **_kwargs):
        self.calls.append(("propose_product_candidates", query, (component or {}).get("id", "")))
        values = self._values(self.proposal, query)
        for value in values:
            value.setdefault("source_kind", "model")
            value.setdefault("source_provider", "candidate_discovery")
        return values

    def resolve_evidence(self, candidate, *, force=False):
        self.resolve_calls += 1
        return deepcopy(dict(candidate))


class TimeoutThenSuccessProvider(StrategyProvider):
    def __init__(self, candidate):
        super().__init__()
        self.candidate = deepcopy(candidate)
        self.search_attempts = 0

    def search_candidates(self, query, *, component=None, **_kwargs):
        self.search_attempts += 1
        self.calls.append(("search_candidates", query, (component or {}).get("id", "")))
        if self.search_attempts == 1:
            raise TimeoutError("temporary distributor timeout")
        return [deepcopy(self.candidate)]


class ProgressiveProvider(StrategyProvider):
    def __init__(self):
        super().__init__()
        self.per_component_calls: dict[str, int] = {}

    def search_candidates(self, query, *, component=None, **_kwargs):
        component_id = (component or {}).get("id", "")
        count = self.per_component_calls.get(component_id, 0) + 1
        self.per_component_calls[component_id] = count
        self.calls.append(("search_candidates", query, component_id))
        # First convergence pass resolves only p1/p2. The next actual provider
        # attempt resolves p3/p4. Already-resolved p1/p2 never need another search.
        if component_id in {"p1", "p2"} or count >= 2:
            return [_bare_ic(f"ACME-{component_id.upper()}")]
        return []


@pytest.fixture(autouse=True)
def isolated_manufacturer_registry(tmp_path, monkeypatch):
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", registry)
    yield registry
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", None)


def _service(tmp_path, provider):
    return PartResolutionService(
        provider=provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "parts"),
    )


def _part(result, component_id):
    return next(item for item in result["selected_parts"] if item["component_id"] == component_id)


def _bare_ic(mpn, *, voltage=(3.0, 5.5)):
    return {
        "manufacturer": "Texas Instruments",
        "mpn": mpn,
        "exact_part": mpn,
        "part_type": "ic",
        "implementation_level": "bare_ic",
        "datasheet_url": f"https://www.ti.com/lit/ds/{mpn.lower()}.pdf",
        "evidence_ids": [f"datasheet:{mpn}"],
        "specifications": {
            "supply_voltage_min_v": voltage[0],
            "supply_voltage_max_v": voltage[1],
        },
    }


def _board(identity, *, manufacturer="Arduino"):
    domain = "arduino.cc" if manufacturer == "Arduino" else "manufacturer.example"
    return {
        "manufacturer": manufacturer,
        "exact_part": identity,
        "product_code": identity,
        "implementation_level": "board_module",
        "manufacturer_product_url": f"https://{domain}/products/{identity.lower()}",
        "manufacturer_domain_trusted": True,
        "source_kind": "manufacturer",
        "source_provider": "official_manufacturer",
        "evidence_ids": [f"official:{identity}"],
        "evidence": {
            "evidence_ids": [f"official:{identity}"],
            "external_pads": [
                {"name": "VIN", "pin_number": "1"},
                {"name": "GND", "pin_number": "2"},
                {"name": "TX", "pin_number": "3"},
                {"name": "RX", "pin_number": "4"},
            ],
        },
    }


def test_exact_architecture_mpn_resolves_immediately_without_search(tmp_path):
    provider = StrategyProvider()
    source = {
        "project_id": "exact-mpn",
        "components": [{
            "id": "mcu",
            "type": "Microcontroller",
            "component_form": "bare_ic",
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32F405RGT6",
            "datasheet_url": "https://www.st.com/resource/en/datasheet/stm32f405rg.pdf",
            "evidence_ids": ["datasheet:stm32f405rg"],
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "mcu")

    assert result["part_resolution_status"] == "parts_resolved"
    assert part["mpn"] == "STM32F405RGT6"
    assert provider.calls == []
    assert provider.resolve_calls == 0
    assert part["resolution_diagnostics"]["strategies_attempted"] == ["architecture_exact_identity"]


def test_exact_module_absent_from_distributors_resolves_from_manufacturer(tmp_path):
    identity = "Arduino Nano ESP32"
    provider = StrategyProvider(manufacturer={identity: [_board(identity)]})
    source = {
        "project_id": "manufacturer-module",
        "components": [{
            "id": "controller",
            "type": "Development Board",
            "component_form": "board_module",
            "manufacturer": "Arduino",
            "product_name": identity,
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "controller")

    assert result["part_resolution_status"] == "parts_resolved"
    assert part["exact_part"] == identity
    assert any(call[0] == "search_manufacturer_candidates" for call in provider.calls)
    assert not any(call[0] == "search_candidates" for call in provider.calls)


def test_generic_role_resolves_via_candidate_search(tmp_path):
    query = "Regulator"
    candidate = _bare_ic("TPS5430DDA", voltage=(5.5, 36.0))
    provider = StrategyProvider(search={query: [candidate]})
    source = {
        "project_id": "generic-role",
        "components": [{
            "id": "reg",
            "type": query,
            "component_form": "bare_ic",
            "electrical_constraints": {"supply_voltage_v": 12.0},
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)

    assert result["part_resolution_status"] == "parts_resolved"
    assert _part(result, "reg")["mpn"] == "TPS5430DDA"
    assert ("search_candidates", query, "reg") in provider.calls


def test_candidate_is_deterministically_rejected_for_wrong_voltage(tmp_path):
    query = "Regulator"
    provider = StrategyProvider(search={query: [_bare_ic("LOWVIN", voltage=(2.0, 6.0))]})
    source = {
        "project_id": "wrong-voltage",
        "components": [{
            "id": "reg",
            "type": query,
            "component_form": "bare_ic",
            "electrical_constraints": {"supply_voltage_v": 12.0},
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "reg")

    assert result["part_resolution_status"] == "parts_unresolved"
    assert part["mpn"] == ""
    assert any("outside candidate range" in reason for reason in part["resolution_diagnostics"]["rejection_reasons"])


def test_unverified_exact_part_does_not_fall_back_to_compatible_replacement(tmp_path):
    exact = "Legacy Motion Board X1"
    replacement_query = "Motor Controller Board"
    replacement = _board("Motion Board X2")
    provider = StrategyProvider(search={exact: []}, replacement={replacement_query: [replacement]})
    source = {
        "project_id": "replacement",
        "components": [{
            "id": "motor_controller",
            "type": replacement_query,
            "component_form": "board_module",
            "manufacturer": "LegacyCo",
            "exact_part": exact,
            "allow_compatible_alternative": True,
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "motor_controller")

    assert result["part_resolution_status"] == "evidence_incomplete"
    assert part["exact_part"] == exact
    assert not part.get("replacement_of_identity")
    assert "compatible_replacement" not in part["resolution_diagnostics"]["strategies_attempted"]
    assert part["current_strategy"] == "manufacturer_verification"



def test_generic_commercial_module_can_use_untrusted_candidate_discovery_then_require_evidence(tmp_path):
    query = "Generic Microcontroller Board"
    proposed = {
        "manufacturer": "Arduino",
        "exact_part": "Arduino Nano ESP32",
        "product_code": "Arduino Nano ESP32",
        "implementation_level": "board_module",
        "source_kind": "model",
    }
    verified = _board("Arduino Nano ESP32")

    class DiscoveryProvider(StrategyProvider):
        def resolve_evidence(self, candidate, *, force=False):
            self.resolve_calls += 1
            if candidate.get("exact_part") == "Arduino Nano ESP32":
                return deepcopy(verified)
            return deepcopy(dict(candidate))

    provider = DiscoveryProvider(proposal={query: [proposed]})
    source = {
        "project_id": "candidate-discovery",
        "components": [{
            "id": "motion",
            "type": query,
            "component_form": "board_module",
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "motion")

    assert result["part_resolution_status"] == "parts_resolved"
    assert part["exact_part"] == "Arduino Nano ESP32"
    assert "candidate_discovery" in part["resolution_diagnostics"]["strategies_attempted"]
    assert any(call[0] == "propose_product_candidates" for call in provider.calls)
    assert provider.resolve_calls >= 1
    assert part["implementation_proof"]["complete"] is True


def test_candidate_discovery_proposal_without_authoritative_evidence_remains_unresolved(tmp_path):
    query = "Unknown Camera Module"
    provider = StrategyProvider(proposal={query: [{
        "manufacturer": "Imaginary Camera Co",
        "exact_part": "ICAM-1",
        "product_code": "ICAM-1",
        "implementation_level": "board_module",
        "source_kind": "model",
    }]})
    source = {
        "project_id": "unverified-discovery",
        "components": [{
            "id": "camera",
            "type": query,
            "component_form": "board_module",
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "camera")

    assert result["part_resolution_status"] == "evidence_incomplete"
    assert part["selection_status"] != "document_supported"
    assert "candidate_discovery" in part["resolution_diagnostics"]["strategies_attempted"]
    assert part["implementation_proof"]["complete"] is False

def test_provider_timeout_retries_boundedly_then_resolves(tmp_path):
    provider = TimeoutThenSuccessProvider(_bare_ic("TPS62160", voltage=(3.0, 17.0)))
    source = {
        "project_id": "timeout-retry",
        "components": [{
            "id": "reg",
            "type": "Regulator",
            "component_form": "bare_ic",
            "electrical_constraints": {"supply_voltage_v": 5.0},
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "reg")

    assert result["part_resolution_status"] == "parts_resolved"
    assert provider.search_attempts == 2
    errors = part["resolution_diagnostics"]["provider_errors"]
    assert len(errors) == 1
    assert errors[0]["error_type"] == "TimeoutError"
    assert errors[0]["retry_exhausted"] is False


def test_part_without_selected_identity_does_not_become_external_evidence_wait(tmp_path):
    provider = StrategyProvider()
    service = _service(tmp_path, provider)
    source = {
        "project_id": "external-wait",
        "components": [{
            "id": "specialty_module",
            "type": "Industrial Sensor Module",
            "component_form": "board_module",
        }],
        "connections": [],
    }

    revision = None
    for _ in range(3):
        revision = service.resolve(source, existing_revision=revision)

    part = _part(revision, "specialty_module")
    normalized = normalize_revision_findings(revision)
    roots = [item for item in normalized["findings"] if item.get("is_root_cause_representative")]

    assert part["resolution_wait_state"] != "waiting_for_external_evidence"
    assert part["resolution_diagnostics"]["attempt_number"] == 3
    assert part["resolution_diagnostics"]["next_strategy"] == "candidate_discovery"
    assert not any(item["code"] == "PART_RESOLUTION.WAITING_FOR_EXTERNAL_EVIDENCE" for item in roots)


def test_successful_attempts_increase_resolved_count_across_convergence_passes(tmp_path):
    provider = ProgressiveProvider()
    service = _service(tmp_path, provider)
    source = {
        "project_id": "progressive",
        "components": [
            {"id": component_id, "type": "IC", "component_form": "bare_ic"}
            for component_id in ("p1", "p2", "p3", "p4")
        ],
        "connections": [],
    }

    first = service.resolve(source)
    second = service.resolve(source, existing_revision=first)

    assert first["part_resolution_summary"]["resolved_component_count"] == 2
    assert second["part_resolution_summary"]["resolved_component_count"] == 4
    assert second["part_resolution_status"] == "parts_resolved"
    assert _part(second, "p3")["resolution_diagnostics"]["attempt_number"] == 2
    assert _part(second, "p4")["resolution_diagnostics"]["attempt_number"] == 2


def test_model_authored_exact_part_stays_selected_while_identity_proof_is_unknown(tmp_path):
    exact = "Unverifiable Camera X1"
    replacement_query = "Camera Module"
    replacement = _board("Verified Camera X2")
    provider = StrategyProvider(replacement={replacement_query: [replacement]})
    source = {
        "project_id": "auto-replacement",
        "components": [{
            "id": "camera",
            "type": replacement_query,
            "component_form": "board_module",
            "manufacturer": "UnknownCo",
            "exact_part": exact,
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "camera")

    assert result["part_resolution_status"] == "evidence_incomplete"
    assert part["exact_part"] == exact
    assert not part.get("replacement_of_identity")
    assert "compatible_replacement" not in part["resolution_diagnostics"]["strategies_attempted"]
    assert part["current_strategy"] == "manufacturer_verification"


def test_user_locked_exact_part_does_not_auto_replace(tmp_path):
    exact = "User Camera X1"
    replacement_query = "Camera Module"
    provider = StrategyProvider(replacement={replacement_query: [_board("Verified Camera X2")]})
    source = {
        "project_id": "locked-replacement",
        "components": [{
            "id": "camera",
            "type": replacement_query,
            "component_form": "board_module",
            "manufacturer": "UnknownCo",
            "exact_part": exact,
            "exact_part_locked": True,
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "camera")

    assert result["part_resolution_status"] != "parts_resolved"
    assert part["exact_part"] == exact
    assert part["resolution_diagnostics"]["replacement_allowed"] is False
    assert not any(call[0] == "search_compatible_candidates" for call in provider.calls)


def test_brand_plus_spec_role_text_is_search_descriptor_not_locked_product_identity(tmp_path):
    query = "Active Buzzer"
    verified = _board("JHE20B Finder Buzzer", manufacturer="Arduino")
    provider = StrategyProvider(proposal={query: [verified]})
    source = {
        "project_id": "brand-role-descriptor",
        "components": [{
            "id": "buzzer",
            "type": query,
            "component_form": "board_module",
            "manufacturer": "JHEMCU",
            "exact_part": "JHEMCU 5V active buzzer",
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "buzzer")

    assert part["resolution_diagnostics"]["architecture_identity"] == ""
    assert "candidate_discovery" in part["resolution_diagnostics"]["strategies_attempted"]


def test_identical_exact_part_instances_reuse_one_resolution_family(tmp_path):
    identity = "Arduino Nano ESP32"
    provider = StrategyProvider(manufacturer={identity: [_board(identity)]})
    source = {
        "project_id": "family-reuse",
        "components": [
            {
                "id": f"module_{index}",
                "type": "Development Board",
                "component_form": "board_module",
                "manufacturer": "Arduino",
                "product_name": identity,
            }
            for index in range(1, 5)
        ],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)

    assert result["part_resolution_summary"]["resolved_component_count"] == 4
    manufacturer_calls = [call for call in provider.calls if call[0] == "search_manufacturer_candidates"]
    assert len(manufacturer_calls) == 1
    reused = [item for item in result["part_resolution_attempt"]["candidate_audit"] if item.get("family_reused")]
    assert len(reused) == 3


def test_partial_selected_part_facts_survive_revision_rebuild(tmp_path):
    provider = StrategyProvider()
    partial = {
        "manufacturer": "Arduino",
        "exact_part": "Partial Board",
        "product_code": "PARTIAL-BOARD",
        "implementation_level": "board_module",
        "manufacturer_product_url": "https://arduino.cc/products/partial-board",
        "manufacturer_domain_trusted": True,
        "evidence_ids": ["official:partial"],
        "evidence": {"document_hash": "abc", "interfaces": ["UART"]},
        "ratings": {"supply_voltage_min_v": 3.3, "supply_voltage_max_v": 5.0},
        "interfaces": ["UART"],
        "interface_contract": {"UART": {"direction": "bidirectional"}},
    }
    source = {
        "project_id": "partial-persistence",
        "components": [{
            "id": "board",
            "type": "Development Board",
            "component_form": "board_module",
            "part_selection": partial,
        }],
        "connections": [],
    }

    first = _service(tmp_path, provider).resolve(source, allow_provider_search=False)
    part = _part(first, "board")

    assert part["ratings"]["supply_voltage_max_v"] == 5.0
    assert part["interfaces"] == ["UART"]
    assert part["interface_contract"]["UART"]["direction"] == "bidirectional"
    second = _service(tmp_path, provider).resolve(source, existing_revision=first, allow_provider_search=False)
    part2 = _part(second, "board")
    assert part2["ratings"] == part["ratings"]
    assert part2["interfaces"] == part["interfaces"]


def test_partial_architecture_and_manufacturer_records_merge_into_one_stronger_product(tmp_path):
    identity = "Arduino Nano ESP32"
    architecture_partial = {
        "manufacturer": "Arduino",
        "exact_part": identity,
        "product_code": identity,
        "implementation_level": "board_module",
        "source_kind": "architecture",
    }
    manufacturer_partial = {
        "manufacturer": "Arduino",
        "exact_part": identity,
        "product_code": identity,
        "implementation_level": "board_module",
        "manufacturer_product_url": "https://arduino.cc/products/nano-esp32",
        "manufacturer_domain_trusted": True,
        "source_kind": "manufacturer",
        "evidence_ids": ["official:nano"],
        "evidence": {"document_hash": "nano-doc"},
    }
    provider = StrategyProvider(manufacturer={identity: [manufacturer_partial]})
    source = {
        "project_id": "merge-partial-authority",
        "components": [{
            "id": "controller",
            "type": "Development Board",
            "component_form": "board_module",
            "part_selection": architecture_partial,
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "controller")

    assert result["part_resolution_status"] == "parts_resolved"
    assert part["manufacturer"] == "Arduino"
    assert part["manufacturer_domain_trusted"] is True
    assert part["manufacturer_product_url"]
    assert part["evidence_ids"] == ["official:nano"]


def test_trusted_url_without_durable_evidence_does_not_suppress_manufacturer_retry(tmp_path):
    identity = "Arduino Nano ESP32"
    verified = _board(identity)
    provider = StrategyProvider(manufacturer={identity: [verified]})
    source = {
        "project_id": "trusted-url-needs-bytes",
        "components": [{
            "id": "controller",
            "type": "Development Board",
            "component_form": "board_module",
            "manufacturer": "Arduino",
            "exact_part": identity,
            "manufacturer_product_url": f"https://arduino.cc/products/{identity.lower()}",
            "manufacturer_domain_trusted": True,
            # Deliberately no evidence_ids/evidence record. Finding a URL is not
            # the same thing as acquiring durable implementation evidence.
        }],
        "connections": [],
    }

    result = _service(tmp_path, provider).resolve(source)
    part = _part(result, "controller")

    assert result["part_resolution_status"] == "parts_resolved"
    assert part["implementation_proof"]["complete"] is True
    assert any(call[0] == "search_manufacturer_candidates" for call in provider.calls)
