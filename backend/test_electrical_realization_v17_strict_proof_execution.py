from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile
import time
import uuid

from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.official_source_candidate_cache import OfficialSourceCandidateCache
from electrical_design.proof_work_queue import (
    BIND_DOCUMENT_IDENTITY,
    FETCH_DOCUMENT,
    SELECT_EXACT_PRODUCT,
    build_proof_work_queue,
)
from electrical_design.selection_contract import (
    looks_like_implementation_requirement,
    physical_role_mismatch_reason,
)


def test_model_pseudo_skus_remain_selection_requirements() -> None:
    assert looks_like_implementation_requirement("LP4S1P-2200") is True
    assert looks_like_implementation_requirement("LIPO-4S1P-2200") is True
    assert looks_like_implementation_requirement("BLHeli_32 70A 6S-12S 4IN1 Drone ESC") is True
    assert looks_like_implementation_requirement("STM32G0B1CBT6") is False
    assert looks_like_implementation_requirement("0451002.MRL") is False


def test_obvious_discrete_role_mismatch_is_negative_only_gate() -> None:
    component = {
        "id": "input_protection__diode",
        "role": "reverse polarity diode",
        "implementation_requirement": {"description": "reverse polarity diode"},
    }
    wrong = {
        "manufacturer": "Diodes Incorporated",
        "mpn": "AP2202K-5.0TRG1",
        "description": "600mA low dropout regulator",
    }
    right_shape = {
        "manufacturer": "Nexperia",
        "mpn": "PMEG4050EP,115",
        "description": "40 V Schottky barrier diode",
    }
    assert "PHYSICAL_ROLE_CATEGORY_MISMATCH" in physical_role_mismatch_reason(component, wrong)
    # This gate never positively proves compatibility; it merely declines to reject.
    assert physical_role_mismatch_reason(component, right_shape) == ""


def test_wrong_prior_product_routes_back_to_selection() -> None:
    component = {
        "id": "input_protection__diode",
        "role": "reverse polarity diode",
        "implementation_level": "discrete_component",
        "implementation_requirement": {"description": "reverse polarity diode"},
    }
    selected = {
        "component_id": "input_protection__diode",
        "implementation_level": "discrete_component",
        "manufacturer": "Diodes Incorporated",
        "mpn": "AP2202K-5.0TRG1",
        "exact_part": "AP2202K-5.0TRG1",
        "description": "600mA low dropout regulator",
        "selected_exact_identity": {
            "manufacturer": "Diodes Incorporated",
            "mpn": "AP2202K-5.0TRG1",
            "exact_part": "AP2202K-5.0TRG1",
        },
    }
    queue = build_proof_work_queue(component, selected, include_downstream=False)
    assert queue[0]["task_type"] == SELECT_EXACT_PRODUCT


def test_trusted_source_candidate_routes_fetch_then_bind_without_manufacturer_rediscovery() -> None:
    component = {"id": "motor", "implementation_level": "external_device"}
    selected = {
        "component_id": "motor",
        "implementation_level": "external_device",
        "manufacturer": "Example Motors",
        "mpn": "M2207-1750",
        "exact_part": "M2207-1750",
        "implementation_proof": {
            "complete": False,
            "missing": ["verified_ratings", "verified_electrical_interface"],
        },
        "official_source_candidates": [{
            "source_url": "https://example.invalid/m2207.pdf",
            "source_type": "pdf",
            "domain_trusted": True,
            "fetch_status": "not_fetched",
        }],
    }
    queue = build_proof_work_queue(component, selected, include_downstream=False)
    assert queue[0]["task_type"] == FETCH_DOCUMENT

    selected["official_source_candidates"][0].update(
        fetch_status="fetched", content_hash="sha256:m2207"
    )
    queue = build_proof_work_queue(component, selected, include_downstream=False)
    assert queue[0]["task_type"] == BIND_DOCUMENT_IDENTITY


def test_source_candidate_cache_merges_same_url_progress_monotonically(tmp_path: Path) -> None:
    cache = OfficialSourceCandidateCache(tmp_path / "sources.json")
    candidate = {
        "manufacturer": "Example Semiconductor",
        "mpn": "EX1",
        "exact_part": "EX1",
        "documentation": {"manufacturer": "Example Semiconductor", "mpn": "EX1"},
        "official_source_candidates": [{
            "source_url": "https://example.invalid/ex1.pdf",
            "source_type": "pdf",
            "domain_trusted": True,
            "fetch_status": "not_fetched",
        }],
    }
    cache.remember(
        candidate,
        source_url="https://example.invalid/ex1.pdf",
        source_type="pdf",
        domain_trusted=True,
        discovery_stage="FETCH_DOCUMENT",
        fetch_status="fetched",
        content_hash="sha256:ex1",
    )
    restored = cache.apply_to_candidate(candidate)
    source = restored["official_source_candidates"][0]
    assert source["fetch_status"] == "fetched"
    assert source["content_hash"] == "sha256:ex1"

    stronger = deepcopy(restored)
    stronger["official_source_candidates"][0]["identity_binding"] = "exact_product"
    # A later weaker cache write must not erase stronger binding state already
    # carried by the working candidate.
    cache.remember(
        candidate,
        source_url="https://example.invalid/ex1.pdf",
        source_type="pdf",
        domain_trusted=True,
        discovery_stage="FETCH_DOCUMENT",
        fetch_status="fetch_failed",
        failure="temporary timeout",
    )
    restored_again = cache.apply_to_candidate(stronger)
    source = restored_again["official_source_candidates"][0]
    assert source["fetch_status"] == "fetched"
    assert source["content_hash"] == "sha256:ex1"
    assert source["identity_binding"] == "exact_product"


def test_adapter_fetch_and_bind_pass_strict_single_source_flags(monkeypatch) -> None:
    provider = ExistingEvidenceProvider()
    captured: list[dict] = []

    def fake_resolve(candidate, **kwargs):
        captured.append(deepcopy(dict(candidate)))
        result = deepcopy(dict(candidate))
        if result.get("proof_task_fetch_only"):
            result["official_source_candidates"] = [{
                "source_url": "https://example.invalid/ex1.pdf",
                "source_type": "pdf",
                "domain_trusted": True,
                "fetch_status": "fetched",
                "content_hash": "sha256:ex1",
            }]
        elif result.get("proof_task_bind_only"):
            record = {
                "authority": "manufacturer",
                "source_url": "https://example.invalid/ex1.pdf",
                "content_hash": "sha256:ex1",
                "identity_binding": "exact_product",
            }
            result["evidence_records"] = [record]
            result["evidence"] = {"evidence_records": [record]}
        return result

    monkeypatch.setattr(provider, "resolve_evidence", fake_resolve)
    candidate = {
        "component_id": "x",
        "manufacturer": "Example Semiconductor",
        "mpn": "EX1",
        "exact_part": "EX1",
        "documentation": {
            "manufacturer": "Example Semiconductor",
            "mpn": "EX1",
            "datasheet_url": "https://example.invalid/ex1.pdf",
        },
        "official_source_candidates": [{
            "source_url": "https://example.invalid/ex1.pdf",
            "source_type": "pdf",
            "domain_trusted": True,
            "fetch_status": "not_fetched",
        }],
    }
    fetched = provider.fetch_official_document_evidence(candidate)
    assert captured[-1]["proof_task_existing_source_only"] is True
    assert captured[-1]["proof_task_fetch_only"] is True
    assert captured[-1]["proof_task_target_source_url"] == "https://example.invalid/ex1.pdf"

    bound = provider.bind_document_identity_evidence(fetched)
    assert captured[-1]["proof_task_existing_source_only"] is True
    assert captured[-1]["proof_task_bind_only"] is True
    assert captured[-1]["proof_task_target_source_url"] == "https://example.invalid/ex1.pdf"
    assert bound.get("proof_task_failed") is None



def test_part_selection_rejects_ldo_for_reverse_polarity_diode() -> None:
    from electrical_design.part_resolution import PartResolutionService

    class Provider:
        def propose_product_candidates(self, query, **kwargs):
            return [
                {
                    "manufacturer": "Diodes Incorporated",
                    "mpn": "AP2202K-5.0TRG1",
                    "exact_part": "AP2202K-5.0TRG1",
                    "description": "600mA low dropout regulator",
                    "source_kind": "model",
                },
                {
                    "manufacturer": "Nexperia",
                    "mpn": "PMEG4050EP,115",
                    "exact_part": "PMEG4050EP,115",
                    "description": "40 V Schottky barrier diode",
                    "source_kind": "model",
                },
            ]

        def search_candidates(self, *args, **kwargs):
            return []

    component = {
        "id": "input_protection__diode",
        "label": "reverse polarity diode",
        "type": "Diode",
        "role": "reverse polarity diode",
        "implementation_level": "discrete_component",
        "part_search_query": "reverse polarity diode",
        "implementation_requirement": {
            "kind": "implementation_requirement",
            "description": "reverse polarity diode",
            "physical_role": "diode",
            "requires_product_selection": True,
        },
    }
    source = {
        "project_id": "v17-role-gate",
        "system_revision_id": "arch:v17-role-gate",
        "components": [component],
        "connections": [],
    }
    revision = PartResolutionService(provider=Provider()).resolve(
        source,
        allow_provider_search=True,
        eligible_component_ids=["input_protection__diode"],
        proof_task_by_component={"input_protection__diode": SELECT_EXACT_PRODUCT},
    )
    selected = revision["selected_parts"][0]
    assert selected.get("mpn") == "PMEG4050EP,115"
    # The wrong LDO was presented first, so selecting the second MPN proves the
    # production selection gate rejected the category mismatch.

def test_strict_pdf_fetch_does_not_parse_bind_or_fallback(monkeypatch, tmp_path: Path) -> None:
    # Reuse the repository's lightweight Flask/module shim; this test exercises
    # the production resolve_material_evidence implementation without live web.
    from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module
    from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache

    module = _load_schematic_evidence_module()
    source_cache = OfficialSourceCandidateCache(tmp_path / "sources.json")
    auth_cache = AuthoritativeEvidenceCache(tmp_path / "authority.json")
    monkeypatch.setattr(module, "get_official_source_candidate_cache", lambda: source_cache)
    monkeypatch.setattr(module, "get_authoritative_evidence_cache", lambda: auth_cache)

    class Registry:
        def canonical_name(self, value):
            return value
        def is_domain_trusted(self, manufacturer, url):
            return True
        def trust_basis(self, manufacturer):
            return "deterministic test registry"
        def primary_domain(self, manufacturer):
            return "example.invalid"
        def establish_from_distributor(self, *args, **kwargs):
            return None

    monkeypatch.setattr(module, "get_manufacturer_registry", lambda: Registry())
    pdf_path = tmp_path / "source.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 deterministic fixture")
    calls: list[str] = []

    def download(url, deadline, source_context=None):
        calls.append("fetch")
        return pdf_path, "sha256:strict-fetch"

    def parse(_path):
        calls.append("parse")
        raise AssertionError("FETCH_DOCUMENT must not parse the document")

    monkeypatch.setattr(module, "_download_datasheet_with_deadline", download)
    monkeypatch.setattr(module, "_extract_pdf_pages", parse)
    monkeypatch.setattr(
        module,
        "_manufacturer_documentation_lookup",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("strict fetch must not rediscover sources")),
    )

    identity = f"EX{uuid.uuid4().hex[:8]}"
    material = {
        "id": "strict_fetch",
        "name": identity,
        "exact_part": identity,
        "manufacturer": "Example Semiconductor",
        "mpn": identity,
        "documentation": {
            "manufacturer": "Example Semiconductor",
            "mpn": identity,
            "datasheet_url": "https://example.invalid/ex.pdf",
        },
        "implementation_level": "bare_ic",
        "evidence": {},
        "official_source_candidates": [{
            "source_url": "https://example.invalid/ex.pdf",
            "source_type": "pdf",
            "domain_trusted": True,
            "fetch_status": "not_fetched",
        }],
        "proof_task_existing_source_only": True,
        "proof_task_fetch_only": True,
        "proof_task_target_source_url": "https://example.invalid/ex.pdf",
    }
    result = module.resolve_part_evidence(
        material,
        force=True,
        evidence_scope="identity_document",
        deadline_monotonic=time.monotonic() + 5.0,
    )
    assert calls == ["fetch"]
    source = result["official_source_candidates"][0]
    assert source["fetch_status"] == "fetched"
    assert source["content_hash"] == "sha256:strict-fetch"
    assert result.get("evidence_records") in (None, [])
