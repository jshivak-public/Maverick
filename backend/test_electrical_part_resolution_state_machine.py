from __future__ import annotations

from copy import deepcopy

import pytest

from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from electrical_design.part_state import reconcile_part_resolution_state, verification_state_rank
from electrical_design.support_synthesis import synthesize_circuit_blocks
from electrical_design.terminal_resolution import resolve_revision_terminals


IDENTITY = "Acme Vision Module V2"


def _record(candidate, *, docs=False, ratings=False, interfaces=False, voltage=(4.5, 5.5)):
    result = deepcopy(dict(candidate))
    result.update({
        "manufacturer": "Acme Instruments",
        "exact_part": IDENTITY,
        "product_code": IDENTITY,
        "implementation_level": "external_device",
        "source_kind": "manufacturer",
        "source_provider": "official_manufacturer",
        "manufacturer_domain_trusted": True,
    })
    evidence_record = {
        "evidence_id": "acme:identity",
        "authority": "manufacturer",
        "verified_domain": True,
        "source_url": "https://docs.acme.example/catalog/vision-v2",
        "content_hash": "sha256:identity",
        "extracted_fact_types": ["manufacturer", "product_model"],
    }
    if docs:
        result["manufacturer_product_url"] = "https://docs.acme.example/vision-v2"
        evidence_record.update({
            "evidence_id": "acme:vision-v2:official",
            "source_url": result["manufacturer_product_url"],
            "content_hash": "sha256:vision-v2",
            "identity_binding": "exact_product",
            "extracted_fact_types": ["manufacturer", "product_model"],
        })
    if ratings:
        result["specifications"] = {
            "supply_voltage_min_v": voltage[0],
            "supply_voltage_max_v": voltage[1],
        }
        evidence_record["extracted_fact_types"] = [*evidence_record["extracted_fact_types"], "voltage_rating"]
    if interfaces:
        result["interfaces"] = ["analog_video", "power"]
        evidence_record["extracted_fact_types"] = [*evidence_record["extracted_fact_types"], "electrical_interface"]
    result["evidence_records"] = [evidence_record]
    result["evidence_ids"] = [evidence_record["evidence_id"]]
    result["evidence"] = {
        "evidence_records": deepcopy(result["evidence_records"]),
        "evidence_ids": deepcopy(result["evidence_ids"]),
    }
    return result


class StagedEvidenceProvider:
    def __init__(self, phase="manufacturer"):
        self.phase = phase
        self.calls = []
        self.search_calls = []

    def resolve_evidence(self, candidate, *, force=False):
        self.calls.append(("resolve_evidence", self.phase, bool(force)))
        if self.phase == "timeout":
            raise TimeoutError("temporary manufacturer evidence timeout")
        return _record(
            candidate,
            docs=self.phase in {"docs", "ratings", "interfaces", "bad_voltage"},
            ratings=self.phase in {"ratings", "interfaces", "bad_voltage"},
            interfaces=self.phase in {"interfaces", "bad_voltage"},
            voltage=(9.0, 12.0) if self.phase == "bad_voltage" else (4.5, 5.5),
        )

    def normalize_identity(self, query, **_kwargs):
        self.search_calls.append(("normalize_identity", query))
        return []

    def search_manufacturer_candidates(self, query, **_kwargs):
        self.search_calls.append(("search_manufacturer_candidates", query))
        return []

    def propose_product_candidates(self, query, **_kwargs):
        self.search_calls.append(("propose_product_candidates", query))
        return []

    def search_candidates(self, query, **_kwargs):
        self.search_calls.append(("search_candidates", query))
        return []

    def search_compatible_candidates(self, query, **_kwargs):
        self.search_calls.append(("search_compatible_candidates", query))
        return []


class TerminalProvider:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.calls = 0

    def resolve_terminal_evidence(self, candidate, *, force=False, **_kwargs):
        self.calls += 1
        if self.fail:
            raise TimeoutError("terminal provider timeout")
        result = deepcopy(dict(candidate))
        evidence = deepcopy(dict(result.get("evidence") or {}))
        evidence["external_pads"] = [
            {
                "name": "VCC",
                "pin_name": "VCC",
                "pad_number": "1",
                "electrical_type": "power_in",
                "accessibility": "external",
                "verification_status": "document_supported",
                "authority": "manufacturer",
                "evidence_id": "acme:vision-v2:official",
            },
            {
                "name": "GND",
                "pin_name": "GND",
                "pad_number": "2",
                "electrical_type": "ground",
                "accessibility": "external",
                "verification_status": "document_supported",
                "authority": "manufacturer",
                "evidence_id": "acme:vision-v2:official",
            },
            {
                "name": "VIDEO",
                "pin_name": "VIDEO",
                "pad_number": "3",
                "electrical_type": "signal",
                "accessibility": "external",
                "verification_status": "document_supported",
                "authority": "manufacturer",
                "evidence_id": "acme:vision-v2:official",
            },
        ]
        result["evidence"] = evidence
        return result


class ReplacementProvider(StagedEvidenceProvider):
    def __init__(self, replacement):
        super().__init__("bad_voltage")
        self.replacement = deepcopy(replacement)

    def search_compatible_candidates(self, query, **_kwargs):
        self.search_calls.append(("search_compatible_candidates", query))
        return [deepcopy(self.replacement)]


@pytest.fixture
def source():
    return {
        "project_id": "part-state-machine",
        "system_revision_id": "part-state-machine:architecture:1",
        "components": [{
            "id": "camera",
            "type": "External Device",
            "component_form": "external_device",
            "manufacturer": "Acme Instruments",
            "exact_part": IDENTITY,
            "electrical_constraints": {"supply_voltage_v": 5.0},
            "allow_compatible_alternative": True,
        }],
        "connections": [],
    }


def _part(revision):
    return next(item for item in revision["selected_parts"] if item.get("component_id") == "camera")


def _service(tmp_path, provider, cache=None):
    return PartResolutionService(
        provider=provider,
        cache=cache or NormalizedPartEvidenceCache(tmp_path / "parts"),
    )


def test_exact_part_progresses_monotonically_through_proof_and_downstream_stages(tmp_path, source):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("manufacturer")

    rev1 = _service(tmp_path, provider, cache).resolve(source)
    assert _part(rev1)["proof_state"] == "MANUFACTURER_VERIFIED"
    assert _part(rev1)["current_strategy"] == "official_documentation_retrieval"
    assert _part(rev1)["resolution_attempts"]["manufacturer_attempts"] == 1

    provider.phase = "docs"
    rev2 = _service(tmp_path, provider, cache).resolve(source, existing_revision=rev1, force=True)
    assert _part(rev2)["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert _part(rev2)["current_strategy"] == "rating_evidence_retrieval"
    assert _part(rev2)["resolution_attempts"]["documentation_attempts"] == 1

    provider.phase = "ratings"
    rev3 = _service(tmp_path, provider, cache).resolve(source, existing_revision=rev2, force=True)
    assert _part(rev3)["proof_state"] == "RATINGS_VERIFIED"
    assert _part(rev3)["current_strategy"] == "interface_evidence_retrieval"
    assert _part(rev3)["resolution_attempts"]["rating_extraction_attempts"] == 1

    provider.phase = "interfaces"
    rev4 = _service(tmp_path, provider, cache).resolve(source, existing_revision=rev3, force=True)
    assert _part(rev4)["proof_state"] == "INTERFACE_VERIFIED"
    assert _part(rev4)["implementation_proof"]["complete"] is True
    assert _part(rev4)["current_strategy"] == "terminal_evidence_retrieval"
    assert _part(rev4)["resolution_attempts"]["interface_attempts"] == 1

    terminal_provider = TerminalProvider()
    rev5 = resolve_revision_terminals(
        rev4,
        components=source["components"],
        part_cache=cache,
        evidence_provider=terminal_provider,
        allow_provider_resolution=True,
    )
    assert _part(rev5)["proof_state"] == "TERMINALS_VERIFIED"
    assert _part(rev5)["resolution_attempts"]["terminal_attempts"] == 1

    # A no-support-obligation result is a valid completed support stage and is
    # counted independently from terminal/document attempts.
    rev6 = synthesize_circuit_blocks(rev5, components=source["components"])
    assert _part(rev6)["proof_state"] == "FULLY_RESOLVED"
    assert _part(rev6)["part_resolution_state"] == "FULLY_RESOLVED"
    assert _part(rev6)["resolution_attempts"]["support_attempts"] == 1


def test_timeout_after_official_docs_does_not_regress_or_restart_discovery(tmp_path, source):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    docs_provider = StagedEvidenceProvider("docs")
    first = _service(tmp_path, docs_provider, cache).resolve(source)
    before = _part(first)
    assert before["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"

    timeout_provider = StagedEvidenceProvider("timeout")
    second = _service(tmp_path, timeout_provider, cache).resolve(source, existing_revision=first, force=True)
    after = _part(second)
    assert after["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert after["part_resolution_state"] != "REPLACEMENT_REQUIRED"
    assert after["current_strategy"] == "rating_evidence_retrieval"
    assert not timeout_provider.search_calls


def test_terminal_failure_retries_only_terminal_stage(tmp_path, source):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("interfaces")
    resolved = _service(tmp_path, provider, cache).resolve(source)
    before_attempts = deepcopy(_part(resolved)["resolution_attempts"])

    terminal_provider = TerminalProvider(fail=True)
    first = resolve_revision_terminals(
        resolved,
        components=source["components"],
        part_cache=cache,
        evidence_provider=terminal_provider,
        allow_provider_resolution=True,
    )
    second = resolve_revision_terminals(
        first,
        components=source["components"],
        part_cache=cache,
        evidence_provider=terminal_provider,
        allow_provider_resolution=True,
    )
    attempts = _part(second)["resolution_attempts"]
    assert attempts["terminal_attempts"] == 2
    for key in ("identity_attempts", "manufacturer_attempts", "documentation_attempts", "rating_extraction_attempts", "interface_attempts", "replacement_attempts"):
        assert attempts[key] == before_attempts[key]
    assert _part(second)["current_strategy"] == "terminal_evidence_retrieval"


def test_authoritative_voltage_contradiction_records_explicit_regression(tmp_path, source):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("interfaces")
    first = _service(tmp_path, provider, cache).resolve(source)
    assert _part(first)["proof_state"] == "INTERFACE_VERIFIED"

    # Explicit revalidation is the only way a fully implementation-proven part is
    # revisited during a bulk evidence pass.
    invalidated_input = deepcopy(first)
    _part(invalidated_input)["authoritative_revalidation_required"] = True
    provider.phase = "bad_voltage"
    second = _service(tmp_path, provider, cache).resolve(source, existing_revision=invalidated_input, force=True)
    part = _part(second)
    assert part["hard_constraint_pass"] is False
    assert part["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert any(item.get("kind") == "authoritative_hard_constraint_invalidation" for item in part["resolution_invalidations"])
    typed_fact_invalidation = next(item for item in part["resolution_invalidations"] if item.get("kind") == "typed_fact_changed")
    assert typed_fact_invalidation["affected_dependency"] == "typed_fact"


def test_model_proposed_incompatible_exact_product_can_transition_to_replacement(tmp_path, source):
    replacement = _record({
        "manufacturer": "Better Devices",
        "exact_part": "Compatible Vision Module",
        "product_code": "Compatible Vision Module",
    }, docs=True, ratings=True, interfaces=True, voltage=(4.5, 5.5))
    replacement["manufacturer"] = "Better Devices"
    replacement["exact_part"] = "Compatible Vision Module"
    replacement["product_code"] = "Compatible Vision Module"
    replacement["evidence_records"][0]["evidence_id"] = "better:compatible"
    replacement["evidence_records"][0]["source_url"] = "https://better.example/compatible"
    replacement["evidence"]["evidence_records"] = deepcopy(replacement["evidence_records"])
    replacement["evidence_ids"] = ["better:compatible"]
    replacement["evidence"]["evidence_ids"] = ["better:compatible"]

    provider = ReplacementProvider(replacement)
    result = _service(tmp_path, provider).resolve(source)
    part = _part(result)
    assert part["exact_part"] == "Compatible Vision Module"
    assert part.get("replacement_of_identity") == IDENTITY
    assert part["resolution_attempts"]["replacement_attempts"] == 1
    assert any(call[0] == "search_compatible_candidates" for call in provider.search_calls)


def test_user_locked_exact_product_never_silently_replaced(tmp_path, source, monkeypatch):
    monkeypatch.setenv("ELECTRICAL_PART_RESOLUTION_MAX_ATTEMPTS", "2")
    locked = deepcopy(source)
    locked["components"][0]["exact_part_locked"] = True
    provider = StagedEvidenceProvider("timeout")

    first = _service(tmp_path, provider).resolve(locked, force=True)
    second = _service(tmp_path, provider).resolve(locked, existing_revision=first, force=True)
    part = _part(second)
    assert part["exact_part"] == IDENTITY
    assert part.get("replacement_of_identity") in (None, "")
    assert part["part_resolution_state"] == "WAITING_FOR_EXTERNAL_EVIDENCE"
    assert not any(call[0] == "search_compatible_candidates" for call in provider.search_calls)


def test_official_identity_or_document_progress_prevents_candidate_rediscovery(tmp_path, source):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("docs")
    first = _service(tmp_path, provider, cache).resolve(source)
    provider.search_calls.clear()

    provider.phase = "timeout"
    _service(tmp_path, provider, cache).resolve(source, existing_revision=first, force=True)
    assert not any(call[0] in {"normalize_identity", "search_manufacturer_candidates", "propose_product_candidates", "search_candidates", "search_compatible_candidates"} for call in provider.search_calls)


def test_retry_budget_exhaustion_after_docs_waits_without_replacement(tmp_path, source, monkeypatch):
    monkeypatch.setenv("ELECTRICAL_PART_RESOLUTION_MAX_ATTEMPTS", "2")
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("docs")
    first = _service(tmp_path, provider, cache).resolve(source)
    assert _part(first)["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"

    provider.phase = "timeout"
    second = _service(tmp_path, provider, cache).resolve(source, existing_revision=first, force=True)
    third = _service(tmp_path, provider, cache).resolve(source, existing_revision=second, force=True)
    part = _part(third)
    assert part["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert part["part_resolution_state"] == "WAITING_FOR_EXTERNAL_EVIDENCE"
    assert part["current_strategy"] == "external_evidence_or_user_supplied_contract"
    assert part["resolution_attempts"]["rating_extraction_attempts"] == 2
    assert not any(call[0] == "search_compatible_candidates" for call in provider.search_calls)


def test_revision_increment_without_proof_input_change_does_not_reset_state(tmp_path, source):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("docs")
    first = _service(tmp_path, provider, cache).resolve(source)
    assert _part(first)["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert _part(first)["verification_state"] == "DOCUMENT_BOUND"

    changed_source = deepcopy(source)
    changed_source["system_revision_id"] = "part-state-machine:architecture:2"
    provider.phase = "timeout"
    second = _service(tmp_path, provider, cache).resolve(changed_source, existing_revision=first, force=True)
    part = _part(second)
    assert part["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert part["verification_state"] == "DOCUMENT_BOUND"
    assert part["resolution_invalidations"] == []


def test_changed_requirement_records_dependency_and_allows_reprojection(tmp_path, source):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("docs")
    first = _service(tmp_path, provider, cache).resolve(source)
    assert _part(first)["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"

    changed_source = deepcopy(source)
    changed_source["system_revision_id"] = "part-state-machine:architecture:2"
    changed_source["components"][0]["electrical_constraints"]["supply_voltage_v"] = 3.3
    provider.phase = "timeout"
    second = _service(tmp_path, provider, cache).resolve(changed_source, existing_revision=first, force=True)
    part = _part(second)
    assert part["proof_state"] in {"IDENTITY_SELECTED", "IDENTITY_PROPOSED"}
    invalidation = next(item for item in part["resolution_invalidations"] if item.get("kind") == "requirement_changed")
    assert invalidation["affected_dependency"] == "component_requirement"
    assert invalidation["reason"]


def test_document_and_fact_progress_survives_restart_revision_and_timeout(tmp_path, source):
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("ratings")
    first = _service(tmp_path, provider, cache).resolve(source)
    before = _part(first)
    assert before["proof_state"] == "RATINGS_VERIFIED"
    assert verification_state_rank(before["verification_state"]) >= verification_state_rank("FACTS_EXTRACTED")

    restarted = deepcopy(source)
    restarted["system_revision_id"] = "part-state-machine:architecture:99"
    provider.phase = "timeout"
    second = _service(tmp_path, provider, cache).resolve(restarted, existing_revision=first, force=True)
    after = _part(second)
    assert after["proof_state"] == "RATINGS_VERIFIED"
    assert verification_state_rank(after["verification_state"]) >= verification_state_rank(before["verification_state"])
    assert after["resolution_invalidations"] == []


def test_authoritative_document_hash_change_is_explicit_before_regression():
    prior = {
        "component_id": "sensor-1",
        "manufacturer": "Acme Sensors",
        "mpn": "ACM-S1",
        "exact_part": "ACM-S1",
        "manufacturer_domain_trusted": True,
        "manufacturer_product_url": "https://acme.example/acm-s1",
        "evidence_records": [{
            "evidence_id": "acm-s1-datasheet",
            "authority": "manufacturer",
            "verified_domain": True,
            "identity_binding": "exact_product",
            "source_url": "https://acme.example/acm-s1.pdf",
            "content_hash": "hash-v1",
        }],
        "ratings": {"supply_voltage_max_v": 5.5},
        "proof_state": "RATINGS_VERIFIED",
        "last_durable_proof_state": "RATINGS_VERIFIED",
        "part_resolution_state": "RATINGS_VERIFIED",
    }
    durable = reconcile_part_resolution_state(prior, architecture_revision_id="arch:1")
    refreshed = {
        key: deepcopy(value) for key, value in prior.items()
        if key not in {"ratings", "proof_state", "last_durable_proof_state", "part_resolution_state"}
    }
    refreshed["evidence_records"][0]["content_hash"] = "hash-v2"

    result = reconcile_part_resolution_state(
        refreshed, prior_record=durable, architecture_revision_id="arch:2"
    )
    invalidation = next(item for item in result["resolution_invalidations"] if item.get("kind") == "source_document_hash_changed")
    assert invalidation["affected_dependency"] == "authoritative_document"
    assert invalidation["reason"]
    assert result["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert result["verification_state"] == "DOCUMENT_BOUND"


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("request_restarted", "Request restarted with the same proof inputs."),
        ("orchestrator_revision_incremented", "Orchestrator revision incremented only."),
        ("browser_timeout", "Browser timeout while retrying manufacturer documentation."),
        ("retry_lane_restarted", "Retry lane restarted after a transient provider failure."),
    ],
)
def test_transient_control_flow_events_cannot_be_used_as_state_invalidation(kind, reason):
    prior = {
        "component_id": "regulator-1",
        "manufacturer": "Acme Power",
        "mpn": "APR-5V",
        "exact_part": "APR-5V",
        "proof_state": "RATINGS_VERIFIED",
        "last_durable_proof_state": "RATINGS_VERIFIED",
        "part_resolution_state": "RATINGS_VERIFIED",
    }
    retry = {
        "component_id": "regulator-1",
        "manufacturer": "Acme Power",
        "mpn": "APR-5V",
        "exact_part": "APR-5V",
    }
    result = reconcile_part_resolution_state(
        retry,
        prior_record=prior,
        architecture_revision_id="arch:2",
        invalidations=({
            "kind": kind,
            "reason": reason,
            "affected_dependency": "authoritative_document",
        },),
    )
    assert result["proof_state"] == "RATINGS_VERIFIED"
    assert result["verification_state"] == "FACTS_EXTRACTED"
    assert result["resolution_invalidations"] == []


def test_proof_engine_contract_change_is_a_dependency_invalidation():
    prior = {
        "component_id": "sensor-2",
        "manufacturer": "Acme Sensors",
        "mpn": "ACM-S2",
        "exact_part": "ACM-S2",
        "proof_state": "RATINGS_VERIFIED",
        "last_durable_proof_state": "RATINGS_VERIFIED",
        "part_resolution_state": "RATINGS_VERIFIED",
        "implementation_proof": {
            "proof_semantics_version": "component_contract_v1",
            "component_proof_class": "sensor",
            "required_engineering_facts": ["supply_voltage"],
        },
    }
    durable = reconcile_part_resolution_state(prior, architecture_revision_id="arch:1")
    current = {
        "component_id": "sensor-2",
        "manufacturer": "Acme Sensors",
        "mpn": "ACM-S2",
        "exact_part": "ACM-S2",
        "implementation_proof": {
            "proof_semantics_version": "component_contract_v2",
            "component_proof_class": "sensor",
            "required_engineering_facts": ["supply_voltage"],
        },
    }
    result = reconcile_part_resolution_state(
        current, prior_record=durable, architecture_revision_id="arch:2"
    )
    invalidation = next(item for item in result["resolution_invalidations"] if item.get("kind") == "proof_engine_contract_changed")
    assert invalidation["affected_dependency"] == "proof_engine_contract"
    assert invalidation["reason"]
    assert result["proof_state"] in {"IDENTITY_SELECTED", "IDENTITY_PROPOSED"}


def test_user_locked_authoritative_incompatibility_waits_for_user_decision(tmp_path, source):
    locked = deepcopy(source)
    locked["components"][0]["exact_part_locked"] = True
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = StagedEvidenceProvider("interfaces")
    first = _service(tmp_path, provider, cache).resolve(locked)
    assert _part(first)["proof_state"] == "INTERFACE_VERIFIED"

    invalidated_input = deepcopy(first)
    _part(invalidated_input)["authoritative_revalidation_required"] = True
    provider.phase = "bad_voltage"
    second = _service(tmp_path, provider, cache).resolve(locked, existing_revision=invalidated_input, force=True)
    part = _part(second)
    assert part["part_resolution_state"] == "WAITING_FOR_USER_DECISION"
    assert part["current_strategy"] == "localized_architecture_decision"
    assert part.get("replacement_of_identity") in (None, "")
    assert not any(call[0] == "search_compatible_candidates" for call in provider.search_calls)


def test_disproven_model_proposal_stays_replacement_required_until_replacement_exists(tmp_path, source):
    provider = StagedEvidenceProvider("bad_voltage")
    result = _service(tmp_path, provider).resolve(source)
    part = _part(result)
    assert part["part_resolution_state"] == "REPLACEMENT_REQUIRED"
    assert part["current_strategy"] == "compatible_replacement"
    assert result["part_resolution_status"] != "parts_resolved"


class ModuleRatingsProvider(StagedEvidenceProvider):
    def resolve_evidence(self, candidate, *, force=False):
        self.calls.append(("resolve_evidence", self.phase, bool(force)))
        result = deepcopy(dict(candidate))
        result.update({
            "manufacturer": "Texas Instruments",
            "exact_part": "TI Evaluation Module X",
            "product_code": "TI Evaluation Module X",
            "implementation_level": "board_module",
            "source_kind": "manufacturer",
            "manufacturer_domain_trusted": True,
            "manufacturer_product_url": "https://www.ti.com/tool/eval-x",
        })
        record = {
            "evidence_id": "ti:eval-x",
            "authority": "manufacturer",
            "verified_domain": True,
            "identity_binding": "exact_product",
            "source_url": result["manufacturer_product_url"],
            "content_hash": "sha256:eval-x",
            "extracted_fact_types": ["manufacturer", "product_model"],
        }
        if self.phase == "ratings":
            result["specifications"] = {"supply_voltage_min_v": 4.5, "supply_voltage_max_v": 5.5}
            record["extracted_fact_types"].append("voltage_rating")
        result["evidence_records"] = [record]
        result["evidence_ids"] = [record["evidence_id"]]
        result["evidence"] = {"evidence_records": [deepcopy(record)], "evidence_ids": [record["evidence_id"]]}
        return result


def test_module_with_official_docs_but_unproven_required_rating_stays_on_rating_stage(tmp_path):
    source = {
        "project_id": "module-rating-stage",
        "system_revision_id": "module-rating-stage:architecture:1",
        "components": [{
            "id": "camera",
            "type": "Camera Module",
            "component_form": "board_module",
            "manufacturer": "Texas Instruments",
            "exact_part": "TI Evaluation Module X",
            "electrical_constraints": {"supply_voltage_v": 5.0},
        }],
        "connections": [],
    }
    cache = NormalizedPartEvidenceCache(tmp_path / "parts")
    provider = ModuleRatingsProvider("docs")
    first = _service(tmp_path, provider, cache).resolve(source)
    part = _part(first)
    assert part["proof_state"] == "OFFICIAL_DOCUMENT_FOUND"
    assert part["implementation_proof"]["complete"] is True
    assert part["hard_constraint_pass"] is None
    assert part["current_strategy"] == "rating_evidence_retrieval"
    assert first["part_resolution_status"] == "evidence_incomplete"
    compact = "\n".join(first["part_resolution_attempt"]["compact_diagnostics"])
    assert "state=OFFICIAL_DOCUMENT_FOUND strategy=rating_evidence_retrieval" in compact
    assert "accepted=1 complete=0" in compact

    provider.phase = "ratings"
    second = _service(tmp_path, provider, cache).resolve(source, existing_revision=first, force=True)
    part = _part(second)
    assert part["proof_state"] == "RATINGS_VERIFIED"
    assert part["hard_constraint_pass"] is True
    assert part["current_strategy"] == "terminal_evidence_retrieval"
    assert not provider.search_calls


class UnavailableReplacementProvider(StagedEvidenceProvider):
    def __init__(self, replacement):
        super().__init__("interfaces")
        self.replacement = deepcopy(replacement)

    def resolve_evidence(self, candidate, *, force=False):
        result = super().resolve_evidence(candidate, force=force)
        if result.get("exact_part") == IDENTITY:
            result["lifecycle_status"] = "discontinued"
        return result

    def search_compatible_candidates(self, query, **_kwargs):
        self.search_calls.append(("search_compatible_candidates", query))
        return [deepcopy(self.replacement)]


def test_authoritatively_unavailable_model_proposal_can_be_replaced_when_availability_is_required(tmp_path, source):
    source = deepcopy(source)
    source["components"][0]["selection_constraints"] = {"availability": "required"}
    replacement = _record({
        "manufacturer": "Better Devices",
        "exact_part": "Available Vision Module",
        "product_code": "Available Vision Module",
    }, docs=True, ratings=True, interfaces=True)
    replacement["manufacturer"] = "Better Devices"
    replacement["exact_part"] = "Available Vision Module"
    replacement["product_code"] = "Available Vision Module"
    replacement["lifecycle_status"] = "active"
    replacement["evidence_records"][0]["evidence_id"] = "better:available"
    replacement["evidence_records"][0]["source_url"] = "https://better.example/available"
    replacement["evidence"]["evidence_records"] = deepcopy(replacement["evidence_records"])
    replacement["evidence_ids"] = ["better:available"]
    replacement["evidence"]["evidence_ids"] = ["better:available"]

    provider = UnavailableReplacementProvider(replacement)
    result = _service(tmp_path, provider).resolve(source)
    part = _part(result)
    assert part["exact_part"] == "Available Vision Module"
    assert part.get("replacement_of_identity") == IDENTITY
    assert any(call[0] == "search_compatible_candidates" for call in provider.search_calls)
