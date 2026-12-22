from __future__ import annotations

import json

from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.native_evidence import NativeEvidenceStore
from electrical_design.part_cache import NormalizedPartEvidenceCache, stable_part_cache_key


def test_manufacturer_registry_drops_historical_generic_and_search_engine_authority(tmp_path):
    path = tmp_path / "manufacturer_registry.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "manufacturers": [
            {
                "canonical_name": "channel",
                "aliases": [],
                "domains": ["www.pioneerdj.com"],
                "trust_basis": "verified_official_domain",
            },
            {
                "canonical_name": "Input",
                "aliases": [],
                "domains": ["duckduckgo.com"],
                "trust_basis": "verified_official_domain",
            },
        ],
    }), encoding="utf-8")

    registry = ManufacturerRegistry(path)
    assert registry.lookup("channel") is None
    assert registry.lookup("Input") is None
    persisted = json.loads(path.read_text(encoding="utf-8"))
    names = {item["canonical_name"] for item in persisted["manufacturers"]}
    assert "channel" not in names
    assert "Input" not in names


def test_authoritative_cache_drops_generic_four_channel_dj_poison(tmp_path):
    path = tmp_path / "authoritative.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "records": [{
            "cache_key": "bad",
            "manufacturer": "channel",
            "exact_identity": "4-channel",
            "mpn": "4-channel",
            "evidence_records": [{
                "evidence_id": "bad-evidence",
                "authority": "manufacturer",
                "identity_binding": "exact_product",
                "content_hash": "sha256:bad",
                "verified_domain": True,
                "source_url": "https://www.pioneerdj.com/en/product/controller/ddj-flx10/black/overview/",
            }],
        }],
    }), encoding="utf-8")

    cache = AuthoritativeEvidenceCache(path)
    assert cache._records == {}
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == 2
    assert persisted["records"] == []


def test_native_evidence_store_drops_generic_manufacturer_identity(tmp_path):
    path = tmp_path / "native.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "records": [{
            "manufacturer": "channel",
            "mpn": "4-channel",
            "exact_part": "4-channel",
            "manufacturer_domain": "www.pioneerdj.com",
            "trust_level": "manufacturer_verified",
        }],
    }), encoding="utf-8")

    store = NativeEvidenceStore(path, bootstrap_legacy=False)
    assert store.lookup("4-channel") == []
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == 2
    assert persisted["records"] == []


def test_normalized_part_cache_refuses_and_purges_generic_requirement_authority(tmp_path):
    root = tmp_path / "parts"
    cache = NormalizedPartEvidenceCache(root)
    poisoned = {
        "manufacturer": "channel",
        "mpn": "4-channel",
        "exact_part": "4-channel",
        "evidence_revision": "bad-rev",
        "manufacturer_domain_trusted": True,
        "manufacturer_product_url": "https://www.pioneerdj.com/en/product/controller/ddj-flx10/black/overview/",
    }
    assert cache.put(poisoned) == ""

    # Simulate a historical legacy manufacturer+MPN cache entry created before
    # the authority hardening. Legacy reads must pass through the same safety
    # gate as implementation-key reads.
    root.mkdir(parents=True, exist_ok=True)
    key = stable_part_cache_key("channel", "4-channel", "bad-rev")
    path = root / f"{key}.json"
    path.write_text(json.dumps({"record": poisoned}), encoding="utf-8")
    assert cache.get_record("channel", "4-channel", "bad-rev") is None
    assert path.exists() is False
