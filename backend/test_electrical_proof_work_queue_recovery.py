from __future__ import annotations

from copy import deepcopy

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from electrical_design.proof_work_queue import (
    EXTRACT_INTERFACE,
    EXTRACT_RATINGS,
    SELECT_EXACT_PRODUCT,
    FETCH_DOCUMENT,
    BIND_DOCUMENT_IDENTITY,
)


def _official(candidate, *, identity=None, ratings=False, interfaces=False):
    result = deepcopy(dict(candidate))
    identity = identity or str(result.get("mpn") or result.get("product_code") or result.get("exact_part") or "")
    result.update({
        "manufacturer": str(result.get("manufacturer") or "VIFLY"),
        "exact_part": identity,
        "product_code": identity,
        "implementation_level": "external_device",
        "source_kind": "manufacturer",
        "source_provider": "official_manufacturer",
        "manufacturer_domain_trusted": True,
        "manufacturer_product_url": f"https://docs.example.invalid/{identity.lower().replace(' ', '-')}",
    })
    fact_types = ["manufacturer", "product_model"]
    if ratings:
        result["specifications"] = {"supply_voltage_min_v": 5.0, "supply_voltage_max_v": 26.0}
        fact_types.append("voltage_rating")
    if interfaces:
        result["interfaces"] = ["power", "buzzer_control"]
        fact_types.append("electrical_interface")
    record = {
        "evidence_id": f"official:{identity}",
        "authority": "manufacturer",
        "verified_domain": True,
        "source_url": result["manufacturer_product_url"],
        "content_hash": f"sha256:{identity}",
        "identity_binding": "exact_product",
        "extracted_fact_types": fact_types,
    }
    result["evidence_records"] = [record]
    result["evidence_ids"] = [record["evidence_id"]]
    result["evidence"] = {
        "evidence_records": deepcopy(result["evidence_records"]),
        "evidence_ids": deepcopy(result["evidence_ids"]),
    }
    return result


class ProofQueueProvider:
    def __init__(self):
        self.calls = []
        self.discovery_calls = []

    def resolve_evidence(self, candidate, *, force=False, escalation=""):
        identity = str(candidate.get("product_code") or candidate.get("exact_part") or candidate.get("mpn") or "")
        self.calls.append(("resolve_evidence", identity, escalation))
        return _official(candidate, identity=identity, ratings=False, interfaces=False)

    def resolve_rating_evidence(self, candidate, *, force=False, escalation=""):
        identity = str(candidate.get("product_code") or candidate.get("exact_part") or candidate.get("mpn") or "")
        self.calls.append(("resolve_rating_evidence", identity, escalation))
        return _official(candidate, identity=identity, ratings=True, interfaces=bool(candidate.get("interfaces")))

    def resolve_interface_evidence(self, candidate, *, force=False, escalation=""):
        identity = str(candidate.get("product_code") or candidate.get("exact_part") or candidate.get("mpn") or "")
        self.calls.append(("resolve_interface_evidence", identity, escalation))
        return _official(candidate, identity=identity, ratings=True, interfaces=True)

    def normalize_identity(self, query, **kwargs):
        self.discovery_calls.append(("normalize_identity", query, (kwargs.get("component") or {}).get("id")))
        return []

    def search_manufacturer_candidates(self, query, **kwargs):
        self.discovery_calls.append(("search_manufacturer_candidates", query, (kwargs.get("component") or {}).get("id")))
        return []

    def propose_product_candidates(self, query, **kwargs):
        self.discovery_calls.append(("propose_product_candidates", query, (kwargs.get("component") or {}).get("id")))
        return []

    def search_candidates(self, query, **kwargs):
        self.discovery_calls.append(("search_candidates", query, (kwargs.get("component") or {}).get("id")))
        return []

    def search_compatible_candidates(self, query, **kwargs):
        self.discovery_calls.append(("search_compatible_candidates", query, (kwargs.get("component") or {}).get("id")))
        return []


class NoChangeProvider:
    def __init__(self):
        self.calls = []

    def resolve_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append((str(candidate.get("component_id") or ""), escalation))
        return deepcopy(dict(candidate))


class PriorityProvider:
    def __init__(self):
        self.calls = []
        self.second_pass = False

    def resolve_evidence(self, candidate, *, force=False, escalation=""):
        cid = str(candidate.get("component_id") or "")
        identity = str(candidate.get("product_code") or candidate.get("exact_part") or candidate.get("mpn") or "")
        self.calls.append(("resolve_evidence", cid))
        if cid == "far":
            # Manufacturer only: deliberately much larger remaining proof gap.
            result = deepcopy(dict(candidate))
            result.update({"manufacturer": "FarCo", "source_kind": "manufacturer", "manufacturer_domain_trusted": True})
            return result
        return _official(candidate, identity=identity, ratings=True, interfaces=False)

    def resolve_interface_evidence(self, candidate, *, force=False, escalation=""):
        cid = str(candidate.get("component_id") or "")
        self.calls.append(("resolve_interface_evidence", cid))
        # Keep the same gap during the priority assertion; this is about ordering.
        return deepcopy(dict(candidate))

    def normalize_identity(self, query, **kwargs):
        return []

    def search_manufacturer_candidates(self, query, **kwargs):
        return []

    def propose_product_candidates(self, query, **kwargs):
        return []

    def search_candidates(self, query, **kwargs):
        return []

    def search_compatible_candidates(self, query, **kwargs):
        return []


def _service(tmp_path, provider, name="parts"):
    return PartResolutionService(provider=provider, cache=NormalizedPartEvidenceCache(tmp_path / name))


def _part(revision, component_id):
    return next(item for item in revision["selected_parts"] if item.get("component_id") == component_id)


def _exact_source(component_id="finder", identity="VIFLY Finder 2"):
    return {
        "project_id": "proof-queue",
        "system_revision_id": "proof-queue:architecture:1",
        "components": [{
            "id": component_id,
            "type": "External Device",
            "component_form": "external_device",
            "manufacturer": "VIFLY",
            "exact_part": identity,
            "allow_compatible_alternative": True,
        }],
        "connections": [],
    }


def test_vifly_retry_extracts_missing_ratings_and_interface_without_product_rediscovery(tmp_path, monkeypatch):
    provider = ProofQueueProvider()
    source = _exact_source()

    # Bounded first visit discovers/promotes the official source and checkpoints it.
    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "1")
    first = _service(tmp_path, provider).resolve(source)
    first_part = _part(first, "finder")
    assert first_part["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert {task["task_type"] for task in first_part["proof_work_queue"]} == {EXTRACT_RATINGS, EXTRACT_INTERFACE}

    discovery_before = len(provider.discovery_calls)
    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "6")
    second = _service(tmp_path, provider).resolve(source, existing_revision=first)
    second_actions = second["part_resolution_summary"]["proof_action_history_this_attempt"]

    assert [item["task_type"] for item in second_actions] == [EXTRACT_RATINGS, EXTRACT_INTERFACE]
    assert [call[0] for call in provider.calls[-2:]] == ["resolve_rating_evidence", "resolve_interface_evidence"]
    assert len(provider.discovery_calls) == discovery_before
    assert not any(call[0] == "propose_product_candidates" for call in provider.discovery_calls[discovery_before:])
    assert _part(second, "finder")["implementation_proof"]["complete"] is True


def test_identical_no_change_action_escalates_then_stops_repeating(tmp_path):
    provider = NoChangeProvider()
    source = _exact_source(identity="Locked Exact Module")
    source["components"][0]["identity_lock"] = "user"

    first = _service(tmp_path, provider).resolve(source, allow_provider_search=False)
    second = _service(tmp_path, provider).resolve(source, existing_revision=first, allow_provider_search=False)
    calls_after_second = len(provider.calls)
    third = _service(tmp_path, provider).resolve(source, existing_revision=second, allow_provider_search=False)

    assert provider.calls[0][1] == ""
    assert provider.calls[1][1] == "alternate_evidence_lane"
    assert len(provider.calls) == calls_after_second
    actions = _part(third, "finder")["proof_action_history"]
    assert actions[-1]["status"] == "skipped_duplicate"
    assert actions[-1]["escalation"] == "external_wait"
    assert "replacement" not in actions[-1]["escalation"]


def test_generic_requirement_exposes_select_exact_product_task(tmp_path):
    class EmptyProvider(NoChangeProvider):
        def propose_product_candidates(self, query, **kwargs):
            return []
        def search_candidates(self, query, **kwargs):
            return []

    provider = EmptyProvider()
    source = {
        "project_id": "generic-selection-queue",
        "components": [{
            "id": "battery",
            "type": "Battery Pack",
            "component_form": "prebuilt_module",
            "implementation_requirement": "4S LiPo battery pack",
            "part_search_query": "4S LiPo battery pack",
        }],
        "connections": [],
    }
    result = _service(tmp_path, provider).resolve(source)
    assert _part(result, "battery")["proof_work_queue"][0]["task_type"] == SELECT_EXACT_PRODUCT


def test_second_pass_actions_prioritize_gap_then_fanout(tmp_path, monkeypatch):
    provider = PriorityProvider()
    source = {
        "project_id": "proof-priority",
        "system_revision_id": "proof-priority:architecture:1",
        "components": [
            {"id": "near_low", "type": "External Device", "component_form": "external_device", "manufacturer": "NearLow", "exact_part": "NEAR-LOW"},
            {"id": "near_high", "type": "External Device", "component_form": "external_device", "manufacturer": "NearHigh", "exact_part": "NEAR-HIGH"},
            {"id": "far", "type": "External Device", "component_form": "external_device", "manufacturer": "FarCo", "exact_part": "FAR-1"},
        ],
        "connections": [
            {"from_component_id": "near_low", "to_component_id": "sink-1"},
            {"from_component_id": "near_high", "to_component_id": "sink-1"},
            {"from_component_id": "near_high", "to_component_id": "sink-2"},
            {"from_component_id": "near_high", "to_component_id": "sink-3"},
            {"from_component_id": "far", "to_component_id": "sink-1"},
            {"from_component_id": "far", "to_component_id": "sink-2"},
            {"from_component_id": "far", "to_component_id": "sink-3"},
            {"from_component_id": "far", "to_component_id": "sink-4"},
        ],
    }
    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "1")
    first = _service(tmp_path, provider, "priority").resolve(source, allow_provider_search=False)

    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "6")
    second = _service(tmp_path, provider, "priority").resolve(source, existing_revision=first, allow_provider_search=False)
    actions = second["part_resolution_summary"]["proof_action_history_this_attempt"]

    first_action_order = []
    for item in actions:
        if item["component_id"] not in first_action_order:
            first_action_order.append(item["component_id"])
    assert first_action_order[:3] == ["near_high", "near_low", "far"]
    priorities = {item["component_id"]: item["retry_priority"] for item in second["part_resolution_attempt"]["candidate_audit"]}
    assert priorities["near_high"]["remaining_proof_gap"] == priorities["near_low"]["remaining_proof_gap"]
    assert priorities["near_high"]["architecture_fanout"] > priorities["near_low"]["architecture_fanout"]
    assert priorities["far"]["remaining_proof_gap"] > priorities["near_high"]["remaining_proof_gap"]


class UrlOnlyProvider(NoChangeProvider):
    def resolve_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append((str(candidate.get("component_id") or ""), escalation))
        result = deepcopy(dict(candidate))
        result.update({
            "manufacturer": str(result.get("manufacturer") or "Acme"),
            "source_kind": "manufacturer",
            "manufacturer_product_url": "https://acme.example/product/exact",
        })
        record = {
            "evidence_id": "acme:url-authority",
            "authority": "manufacturer",
            "verified_domain": True,
            "source_url": result["manufacturer_product_url"],
            "extracted_fact_types": ["manufacturer", "product_model"],
        }
        result["evidence_records"] = [record]
        result["evidence"] = {"evidence_records": [deepcopy(record)], "evidence_ids": [record["evidence_id"]]}
        result["evidence_ids"] = [record["evidence_id"]]
        return result


class HashUnboundProvider(NoChangeProvider):
    def resolve_evidence(self, candidate, *, force=False, escalation=""):
        self.calls.append((str(candidate.get("component_id") or ""), escalation))
        result = deepcopy(dict(candidate))
        result.update({
            "manufacturer": str(result.get("manufacturer") or "Acme"),
            "source_kind": "manufacturer",
            "manufacturer_domain_trusted": True,
            "manufacturer_product_url": "https://acme.example/product/exact",
        })
        record = {
            "evidence_id": "acme:unbound",
            "authority": "manufacturer",
            "verified_domain": True,
            "source_url": result["manufacturer_product_url"],
            "content_hash": "sha256:unbound",
            "extracted_fact_types": ["manufacturer", "product_model"],
        }
        result["evidence_records"] = [record]
        result["evidence"] = {"evidence_records": [deepcopy(record)], "evidence_ids": [record["evidence_id"]]}
        result["evidence_ids"] = [record["evidence_id"]]
        return result


def test_trusted_url_without_hash_targets_fetch_document_on_retry(tmp_path, monkeypatch):
    provider = UrlOnlyProvider()
    source = _exact_source(identity="Acme Exact Module")
    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "1")
    first = _service(tmp_path, provider, "url-only").resolve(source, allow_provider_search=False)
    second = _service(tmp_path, provider, "url-only").resolve(source, existing_revision=first, allow_provider_search=False)
    actions = second["part_resolution_summary"]["proof_action_history_this_attempt"]
    assert actions[0]["task_type"] == FETCH_DOCUMENT


def test_hashed_unbound_document_targets_identity_binding_on_retry(tmp_path, monkeypatch):
    provider = HashUnboundProvider()
    source = _exact_source(identity="Acme Bound Module")
    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "1")
    first = _service(tmp_path, provider, "hash-unbound").resolve(source, allow_provider_search=False)
    second = _service(tmp_path, provider, "hash-unbound").resolve(source, existing_revision=first, allow_provider_search=False)
    actions = second["part_resolution_summary"]["proof_action_history_this_attempt"]
    assert actions[0]["task_type"] == BIND_DOCUMENT_IDENTITY


def test_generic_selected_product_retry_targets_proof_not_candidate_discovery(tmp_path, monkeypatch):
    class GenericProvider(ProofQueueProvider):
        def propose_product_candidates(self, query, **kwargs):
            cid = (kwargs.get("component") or {}).get("id")
            self.discovery_calls.append(("propose_product_candidates", query, cid))
            return [{
                "manufacturer": "Tattu",
                "exact_part": "Tattu R-Line 4S 1800",
                "product_code": "TA-4S-1800",
                "implementation_level": "external_device",
                # This fixture exercises proof retry after a grounded candidate.
                # Model-only identities are intentionally no longer exact selections.
                "source_kind": "distributor",
                "source_authority_verified": True,
                "specifications": {"series_cells": 4},
            }]

        def resolve_evidence(self, candidate, *, force=False, escalation=""):
            identity = str(candidate.get("product_code") or candidate.get("exact_part") or "")
            self.calls.append(("resolve_evidence", identity, escalation))
            return _official(candidate, identity=identity, ratings=False, interfaces=False)

    provider = GenericProvider()
    source = {
        "project_id": "generic-proof-retry",
        "system_revision_id": "generic-proof-retry:architecture:1",
        "components": [{
            "id": "battery",
            "type": "Battery Pack",
            "component_form": "external_device",
            "implementation_requirement": "4S LiPo battery pack",
            "part_search_query": "4S LiPo battery pack",
            "selection_constraints": {"series_cells": 4},
        }],
        "connections": [],
    }
    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "1")
    first = _service(tmp_path, provider, "generic-retry").resolve(source)
    assert _part(first, "battery")["selected_exact_identity"]["product_code"] == "TA-4S-1800"
    discovery_before = len([call for call in provider.discovery_calls if call[0] == "propose_product_candidates"])

    monkeypatch.setenv("ELECTRICAL_PROOF_TASKS_PER_COMPONENT_PASS", "6")
    second = _service(tmp_path, provider, "generic-retry").resolve(source, existing_revision=first)
    actions = second["part_resolution_summary"]["proof_action_history_this_attempt"]
    discovery_after = len([call for call in provider.discovery_calls if call[0] == "propose_product_candidates"])

    assert [item["task_type"] for item in actions] == [EXTRACT_INTERFACE]
    assert discovery_after == discovery_before
    assert all(item["task_type"] != SELECT_EXACT_PRODUCT for item in actions)
