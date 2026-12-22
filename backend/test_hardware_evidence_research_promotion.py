from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import types

import pytest

BACKEND = Path(__file__).resolve().parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from electrical_design.hardware_evidence_research import FetchArtifact, ResearchResult


def _load_schematic_evidence_module():
    """Load the production module without leaking Flask stubs into other tests."""
    replacements = {}
    flask_missing = "flask" not in sys.modules and importlib.util.find_spec("flask") is None
    if flask_missing:
        flask = types.ModuleType("flask")

        class Blueprint:
            def __init__(self, *args, **kwargs):
                pass

            def post(self, *args, **kwargs):
                return lambda fn: fn

            def get(self, *args, **kwargs):
                return lambda fn: fn

            def route(self, *args, **kwargs):
                return lambda fn: fn

        class Response:
            def __init__(self, *args, **kwargs):
                self.status_code = 200

        flask.Blueprint = Blueprint
        flask.Response = Response
        flask.jsonify = lambda value=None, *args, **kwargs: value if value is not None else kwargs
        flask.request = types.SimpleNamespace(get_json=lambda silent=True: {})
        flask.stream_with_context = lambda fn: fn
        replacements["flask"] = flask

    document_upload = types.ModuleType("document_upload")
    document_upload.attachment_context = lambda *args, **kwargs: []
    document_upload.attachment_evidence_records = lambda *args, **kwargs: []
    replacements["document_upload"] = document_upload

    security = types.ModuleType("security")
    security.current_demo_subject = lambda: ""
    replacements["security"] = security

    llm = types.ModuleType("llm")
    llm.call_llm_json = lambda *args, **kwargs: {}
    llm.parse_json_from_llm = lambda value: json.loads(value) if isinstance(value, str) else value
    llm.looks_like_truncated_json = lambda value: False
    llm.raw_response_ended_cleanly = lambda value: True
    replacements["llm"] = llm

    previous = {name: sys.modules.get(name) for name in replacements}
    sys.modules.update(replacements)
    try:
        path = BACKEND / "schematic_evidence.py"
        spec = importlib.util.spec_from_file_location("_hardware_research_promotion_schematic_evidence", path)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        return module
    finally:
        for name, value in previous.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


class _Registry:
    def canonical_name(self, manufacturer):
        return str(manufacturer or "")

    def match_name(self, value):
        return "Vendor Example" if "vendor" in str(value or "").casefold() else ""

    def primary_domain(self, manufacturer):
        return "vendor.example" if manufacturer else ""

    def is_domain_trusted(self, manufacturer, url):
        return str(url).startswith("https://vendor.example/")

    def trust_basis(self, manufacturer):
        return "test_verified_manufacturer"

    def lookup(self, manufacturer):
        return {"canonical_name": str(manufacturer or ""), "aliases": ["Vendor Example"]}

    def establish_from_distributor(self, candidate):
        return None

    def establish_from_approved_reference(self, candidate):
        return None


class _ResearchService:
    def __init__(self, url, html):
        self.url = url
        self.artifact = FetchArtifact(
            url=url,
            final_url=url,
            provider="fake_http",
            content=html.encode("utf-8"),
            content_type="text/html",
        )

    def research(self, material, documentation, *, manufacturer_domain="", search_mode=None, max_results=24):
        return ResearchResult(
            manufacturer="Vendor Example",
            identity="ABC123",
            search_mode="native",
            manufacturer_domain="vendor.example",
            manufacturer_product_url=self.url,
        )

    def cached_artifact(self, url):
        return self.artifact if url == self.url else None


def test_manufacturer_html_research_candidate_is_promoted_by_production_evidence_gate(monkeypatch):
    schematic_evidence = _load_schematic_evidence_module()
    url = "https://vendor.example/products/abc123"
    html = """
    <html><head><title>ABC123 Product</title></head><body>
      <h1>Vendor Example ABC123</h1>
      <p>ABC123 is the exact orderable module. Supply 3.3 V. Interfaces I2C and SPI.</p>
    </body></html>
    """
    registry = _Registry()
    research = _ResearchService(url, html)
    monkeypatch.setattr(schematic_evidence, "get_manufacturer_registry", lambda: registry)
    monkeypatch.setattr(schematic_evidence, "_hardware_evidence_research_service", lambda: research)
    monkeypatch.setattr(schematic_evidence, "_allow_distributor_evidence_lookup", lambda material: False)

    resolved = schematic_evidence._resolve_single_material(
        {
            "id": "U1",
            "name": "ABC123",
            "exact_part": "ABC123",
            "manufacturer": "Vendor Example",
            "mpn": "ABC123",
            "implementation_level": "external_device",
            "category": "module",
        },
        allow_official_web_override=True,
        evidence_scope="identity_document",
    )

    records = resolved["evidence"]["evidence_records"]
    manufacturer_record = next(record for record in records if record.get("authority") == "manufacturer")
    assert manufacturer_record["source_url"] == url
    assert manufacturer_record["verified_domain"] is True
    assert manufacturer_record["identity_binding"] in {"exact_product", "product_family_variant"}
    assert manufacturer_record["content_hash"]
    assert resolved["evidence_resolution"]["status"] == "resolved"
    assert resolved["documentation"]["manufacturer_product_url"] == url
    assert resolved["hardware_evidence_research"]["manufacturer_product_url"] == url
