from __future__ import annotations

from copy import deepcopy

from electrical_design.implementation_proof import (
    build_implementation_proof,
    build_schematic_readiness_proof,
)
from electrical_design.part_cache import NormalizedPartEvidenceCache
from electrical_design.part_resolution import PartResolutionService
from electrical_design.part_state import identity_fingerprint
from electrical_design.realization import derive_part_resolution_status
from test_schematic_evidence_implementation_aware import _load_schematic_evidence_module


def _approved_reference_record():
    return {
        "evidence_id": "approved:module:1",
        "authority": "approved_reference",
        "source_url": "https://reference.invalid/module-contract",
    }


def test_schematic_readiness_is_distinct_from_full_bom_verification():
    part = {
        "component_id": "camera",
        "exact_part": "Camera-X",
        "implementation_level": "prebuilt_module",
        "source_kind": "reference_design",
        "evidence_records": [_approved_reference_record()],
        # Deliberately no manufacturer/official manufacturer documentation.
    }
    full = build_implementation_proof(part)
    schematic = build_schematic_readiness_proof(part)

    assert full["complete"] is False
    assert "manufacturer" in full["missing"]
    assert schematic["complete"] is True

    status, parts_ready, summary = derive_part_resolution_status(
        [part],
        [{
            "component_id": "camera",
            "implementation_class": "prebuilt_module",
            "included_in_electrical_realization": True,
        }],
    )
    assert parts_ready is False
    assert status == "evidence_incomplete"
    assert summary["resolved_component_count"] == 0
    assert summary["schematic_ready_component_count"] == 1
    assert summary["schematic_evidence_incomplete_component_ids"] == []
    assert summary["bom_evidence_incomplete_component_ids"] == ["camera"]


def test_identity_fingerprint_ignores_family_and_package_evidence_enrichment():
    base = {
        "manufacturer": "Acme Semiconductor",
        "mpn": "ACME1234",
        "exact_part": "ACME1234",
        "product_family": "ACME12",
        "package": "QFN-32",
    }
    enriched = deepcopy(base)
    enriched["product_family"] = "ACME123x family"
    enriched["package"] = "QFN32 / 5x5 mm"
    enriched["package_variant"] = "RGE"
    assert identity_fingerprint(base) == identity_fingerprint(enriched)


def test_official_html_parser_preserves_structured_product_data_and_discovers_same_domain_pdf(monkeypatch):
    module = _load_schematic_evidence_module()
    html = b'''<!doctype html><html><head>
      <meta property="og:title" content="Acme X200 Control Module">
      <script type="application/ld+json">{
        "@type":"Product","name":"Acme X200","mpn":"X200",
        "manufacturer":{"name":"Acme Instruments"},
        "additionalProperty":[{"propertyID":"Supply voltage","value":"5 V"}]
      }</script></head><body>
      <h1>Acme X200</h1><table><tr><th>Interface</th><td>UART 3.3 V</td></tr></table>
      <a href="/docs/X200-datasheet.pdf">Download datasheet</a>
      <a href="https://untrusted.invalid/x.pdf">Other mirror</a>
    </body></html>'''
    monkeypatch.setattr(
        module,
        "_http_bytes",
        lambda *args, **kwargs: (html, {"Content-Type": "text/html; charset=utf-8"}),
    )

    pages, content_hash, documents = module._official_product_page_details(
        "https://acme.example/products/x200"
    )
    text = pages[0]["text"]
    assert "Acme X200" in text
    assert "mpn: X200" in text
    assert "Supply voltage" in text
    assert "UART 3.3 V" in text
    assert len(content_hash) == 64
    assert [item["url"] for item in documents] == ["https://acme.example/docs/X200-datasheet.pdf"]


def test_web_search_auto_prefers_configured_brave_index_and_keeps_no_key_fallback(monkeypatch):
    module = _load_schematic_evidence_module()
    brave_calls = []
    monkeypatch.setenv("ELECTRICAL_PART_WEB_SEARCH_PROVIDER", "auto")
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "configured")
    monkeypatch.setattr(module, "_brave_search_urls", lambda query, max_results=12, **kwargs: brave_calls.append(query) or ["https://acme.example/brave"])
    monkeypatch.setattr(module, "_duckduckgo_search_urls", lambda query, max_results=12, **kwargs: ["https://acme.example/fallback"])

    assert module._web_search_urls("X200") == ["https://acme.example/brave", "https://acme.example/fallback"]
    assert brave_calls == ["X200"]

    monkeypatch.delenv("BRAVE_SEARCH_API_KEY")
    brave_calls.clear()
    assert module._web_search_urls("X200") == ["https://acme.example/fallback"]
    assert brave_calls == []


def test_nexar_identity_discovery_is_structured_but_not_authority(monkeypatch):
    module = _load_schematic_evidence_module()
    monkeypatch.setenv("ELECTRICAL_PART_ENABLE_NEXAR", "true")
    monkeypatch.setenv("NEXAR_ACCESS_TOKEN", "token")
    monkeypatch.setattr(module, "_nexar_access_token", lambda **kwargs: "token")
    monkeypatch.setattr(
        module,
        "_http_json",
        lambda *args, **kwargs: {
            "data": {
                "supSearchMpn": {
                    "results": [{
                        "part": {
                            "mpn": "STM32G0B1CBT6",
                            "octopartUrl": "https://octopart.com/stm32g0b1cbt6",
                            "manufacturer": {
                                "name": "STMicroelectronics",
                                "homepageUrl": "https://www.st.com/",
                            },
                        }
                    }]
                }
            }
        },
    )
    result = module._nexar_lookup("STM32G0B1CBT6")
    assert result["mpn"] == "STM32G0B1CBT6"
    assert result["manufacturer"] == "STMicroelectronics"
    assert result["official_domain_hypothesis"] == "www.st.com"
    assert result["provider"] == "Nexar/Octopart"
    assert "evidence_records" not in result


class _ExactProofRecoveryProvider:
    def __init__(self):
        self.calls = []

    def normalize_identity(self, query, *, component=None, **kwargs):
        self.calls.append("normalize_identity")
        return [{
            "component_id": component["id"],
            "exact_part": query,
            "mpn": query,
            "manufacturer": "STMicroelectronics",
            "implementation_level": "bare_ic",
        }]

    def search_manufacturer_candidates(self, query, *, component=None, **kwargs):
        self.calls.append("search_manufacturer_candidates")
        return []

    def propose_product_candidates(self, *args, **kwargs):
        self.calls.append("propose_product_candidates")
        return []

    def search_candidates(self, *args, **kwargs):
        self.calls.append("search_candidates")
        return []

    def resolve_evidence(self, candidate, *, force=False):
        self.calls.append("resolve_evidence")
        # Simulate a temporary document-provider miss while preserving identity.
        return deepcopy(dict(candidate))


def test_exact_identity_with_manufacturer_does_not_rerun_llm_candidate_discovery(tmp_path):
    provider = _ExactProofRecoveryProvider()
    service = PartResolutionService(
        provider=provider,
        cache=NormalizedPartEvidenceCache(tmp_path / "part-cache"),
    )
    source = {
        "project_id": "proof-recovery",
        "system_revision_id": "proof-recovery:architecture:1",
        "components": [{
            "id": "mcu",
            "label": "MCU",
            "type": "IC",
            "component_form": "bare_ic",
            "implementation_class": "bare_ic",
            "exact_part": "STM32G0B1CBT6",
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32G0B1CBT6",
        }],
        "connections": [],
    }
    first = service.resolve(source)
    assert first["part_resolution_summary"]["resolved_component_count"] == 0
    first_discovery_calls = provider.calls.count("propose_product_candidates")
    assert first_discovery_calls >= 1

    second = service.resolve(source, existing_revision=first, force=True)
    assert second["part_resolution_summary"]["resolved_component_count"] == 0
    assert "resolve_evidence" in provider.calls
    # Retry is now missing-proof driven: do not spend another LLM discovery pass
    # rediscovering an exact identity + manufacturer already retained in state.
    assert provider.calls.count("propose_product_candidates") == first_discovery_calls
