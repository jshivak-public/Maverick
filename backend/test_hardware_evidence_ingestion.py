from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from electrical_design.authoritative_evidence_cache import AuthoritativeEvidenceCache
from hardware_knowledge.adapters import evidence_document_to_legacy
from hardware_knowledge.evidence_ingestion import (
    EvidenceDocumentStore,
    binding_allows_authoritative_promotion,
    binding_from_match,
    content_hash_bytes,
    evidence_identity_binding_to_dict,
)
from hardware_knowledge.models import (
    EvidenceIdentityBindingStatus,
    EvidenceSource,
    IdentityMode,
    PartIdentity,
    SourceAuthority,
    thaw_value,
)
from hardware_knowledge.sources import EvidenceSourceType, SourceDiscoveryMethod, expected_claims_for, source_id_for_url


def exact_identity(mpn: str = "ACM1234") -> PartIdentity:
    return PartIdentity(
        mode=IdentityMode.EXACT_MPN,
        manufacturer="Acme Semiconductor",
        canonical_manufacturer="Acme Semiconductor",
        mpn=mpn,
    )


def manufacturer_source(url: str = "https://docs.acme.example/ACM1234.pdf") -> EvidenceSource:
    return EvidenceSource(
        source_id=source_id_for_url(url),
        uri=url,
        source_type=EvidenceSourceType.MANUFACTURER_DATASHEET.value,
        authority=SourceAuthority.MANUFACTURER,
        manufacturer="Acme Semiconductor",
        publisher="Acme Semiconductor",
        expected_claims=expected_claims_for(EvidenceSourceType.MANUFACTURER_DATASHEET.value),
        discovery_method=SourceDiscoveryMethod.MANUFACTURER_SITE.value,
        identity_scope="exact_product",
        authority_verified=True,
        trust_basis="verified_official_domain",
    )


def ingest(store: EvidenceDocumentStore, content: bytes, *, attempt: str = "attempt-1"):
    return store.ingest(
        manufacturer_source(),
        content,
        source_attempt_id=attempt,
        mime_type="application/pdf",
        parser_version="test_pdf_parser:1",
        rendered=False,
    )


def test_same_content_generates_stable_exact_content_hash(tmp_path: Path) -> None:
    store = EvidenceDocumentStore(tmp_path / "evidence")
    payload = b"%PDF-1.7\nmanufacturer datasheet bytes\n"

    first = ingest(store, payload)
    second = ingest(store, payload)

    assert first.content_hash == second.content_hash == content_hash_bytes(payload)
    assert first.document_id == second.document_id
    assert store.read_raw(first) == payload


def test_changed_source_content_creates_new_document_and_hash(tmp_path: Path) -> None:
    store = EvidenceDocumentStore(tmp_path / "evidence")

    first = ingest(store, b"%PDF-1.7\nrevision A\n", attempt="attempt-a")
    second = ingest(store, b"%PDF-1.7\nrevision B\n", attempt="attempt-b")

    assert first.content_hash != second.content_hash
    assert first.document_id != second.document_id
    assert store.load(first.document_id) == first
    assert store.load(second.document_id) == second


def test_evidence_document_is_immutable_and_nested_metadata_is_frozen(tmp_path: Path) -> None:
    store = EvidenceDocumentStore(tmp_path / "evidence")
    document = store.ingest(
        manufacturer_source(),
        b"immutable bytes",
        source_attempt_id="attempt-immutable",
        metadata={"nested": {"claims": ["identity", "ratings"]}},
    )

    with pytest.raises(FrozenInstanceError):
        document.source_url = "https://evil.example/changed"  # type: ignore[misc]

    assert thaw_value(document.metadata)["nested"]["claims"] == ["identity", "ratings"]
    assert not isinstance(document.metadata, dict)


def test_manufacturer_authorship_authority_and_domain_survive_snapshot(tmp_path: Path) -> None:
    store = EvidenceDocumentStore(tmp_path / "evidence")
    document = ingest(store, b"manufacturer-authored bytes")
    metadata = thaw_value(document.metadata)

    assert document.manufacturer == "Acme Semiconductor"
    assert document.source_authority is SourceAuthority.MANUFACTURER
    assert document.source_type == EvidenceSourceType.MANUFACTURER_DATASHEET.value
    assert document.source_url == "https://docs.acme.example/ACM1234.pdf"
    assert metadata["source_domain"] == "docs.acme.example"
    assert metadata["authority_verified"] is True
    assert metadata["trust_basis"] == "verified_official_domain"


def test_fetch_snapshot_does_not_bind_exact_identity(tmp_path: Path) -> None:
    store = EvidenceDocumentStore(tmp_path / "evidence")
    document = ingest(store, b"ACM1234 bytes")

    # Fetch success creates only a document snapshot. Binding is a later stage.
    assert document.identity_binding == ""

    binding = binding_from_match(
        document,
        manufacturer_source(),
        exact_identity(),
        {"accepted": True, "binding": "exact_product", "matched_identity": "ACM1234"},
    )
    assert binding.status is EvidenceIdentityBindingStatus.COMPATIBLE
    assert binding_allows_authoritative_promotion(binding) is True
    assert document.identity_binding == ""


def test_parsed_identity_mismatch_cannot_authorize_selected_part(tmp_path: Path) -> None:
    store = EvidenceDocumentStore(tmp_path / "evidence")
    document = ingest(store, b"Parsed document actually describes sibling ACM1235")

    binding = binding_from_match(
        document,
        manufacturer_source(),
        exact_identity("ACM1234"),
        {
            "accepted": False,
            "binding": "exact_product",
            "matched_identity": "ACM1235",
            "reason": "document identifies a sibling MPN",
        },
    )

    assert binding.status is EvidenceIdentityBindingStatus.IDENTITY_MISMATCH
    assert binding_allows_authoritative_promotion(binding) is False


def test_evidence_provenance_survives_authoritative_cache_round_trip(tmp_path: Path) -> None:
    store = EvidenceDocumentStore(tmp_path / "evidence")
    identity = exact_identity()
    source = manufacturer_source()
    document = ingest(store, b"ACM1234 manufacturer datasheet content", attempt="fetch-acm1234")
    binding = binding_from_match(
        document,
        source,
        identity,
        {"accepted": True, "binding": "exact_product", "matched_identity": "ACM1234"},
    )
    assert binding_allows_authoritative_promotion(binding)

    evidence_record = evidence_document_to_legacy(
        document,
        base={
            "evidence_id": "manufacturer_evidence_acm1234",
            "source_type": "manufacturer_datasheet",
            "authority": "manufacturer",
            "manufacturer": "Acme Semiconductor",
            "mpn": "ACM1234",
            "exact_product": "ACM1234",
            "identity_binding": "exact_product",
            "document_authorship_verified": True,
        },
    )
    evidence_record["evidence_binding"] = evidence_identity_binding_to_dict(binding)
    candidate = {
        "manufacturer": "Acme Semiconductor",
        "mpn": "ACM1234",
        "exact_part": "ACM1234",
        "documentation": {"manufacturer": "Acme Semiconductor", "mpn": "ACM1234"},
        "evidence": {"evidence_records": [evidence_record], "document_hash": document.content_hash},
        "evidence_records": [evidence_record],
    }

    cache_path = tmp_path / "authoritative" / "index.json"
    cache = AuthoritativeEvidenceCache(cache_path, revalidate_after_seconds=3600)
    remembered = cache.remember_verified(candidate)
    assert remembered is not None
    assert remembered["provenance"]["evidence_document_ids"] == [document.document_id]
    assert remembered["provenance"]["source_attempt_ids"] == ["fetch-acm1234"]
    assert remembered["provenance"]["raw_storage_references"] == [document.raw_storage_reference]

    reloaded = AuthoritativeEvidenceCache(cache_path, revalidate_after_seconds=3600)
    cached = reloaded.lookup_exact(candidate)
    assert cached is not None
    restored = reloaded.apply_to_candidate(candidate, cached)
    restored_record = restored["evidence_records"][0]

    assert restored_record["evidence_document"]["document_id"] == document.document_id
    assert restored_record["evidence_document"]["content_hash"] == document.content_hash
    assert restored_record["raw_storage_reference"] == document.raw_storage_reference
    assert restored_record["source_attempt_id"] == "fetch-acm1234"
    assert restored_record["evidence_binding"]["status"] == "COMPATIBLE"


def test_legacy_evidence_normalization_preserves_typed_document_provenance(tmp_path: Path) -> None:
    from evidence_contract import normalize_evidence

    store = EvidenceDocumentStore(tmp_path / "evidence")
    document = ingest(store, b"normalized provenance", attempt="fetch-normalize")
    record = evidence_document_to_legacy(
        document,
        base={
            "evidence_id": "ev-normalize",
            "authority": "manufacturer",
            "manufacturer": "Acme Semiconductor",
            "mpn": "ACM1234",
            "exact_product": "ACM1234",
            "identity_binding": "exact_product",
            "document_authorship_verified": True,
        },
    )
    normalized = normalize_evidence({"evidence_records": [record]})

    assert normalized["evidence_records"][0]["evidence_document_id"] == document.document_id
    assert normalized["evidence_records"][0]["raw_storage_reference"] == document.raw_storage_reference
    assert normalized["evidence_documents"][0]["content_hash"] == document.content_hash


def test_research_fetch_and_parse_are_distinct_stages(tmp_path: Path) -> None:
    from electrical_design.hardware_evidence_research import (
        CallbackFetchProvider,
        FetchArtifact,
        HardwareEvidenceResearchService,
        ParsedDocument,
    )

    parse_calls: list[str] = []

    class Parser:
        name = "spy_html_parser"

        def parse(self, artifact: FetchArtifact) -> ParsedDocument:
            parse_calls.append(artifact.url)
            return ParsedDocument(
                url=artifact.url,
                document_type="html",
                text=artifact.content.decode("utf-8"),
                document_hash=content_hash_bytes(artifact.content),
            )

    fetcher = CallbackFetchProvider(
        "fake_fetch",
        lambda **kwargs: (b"<html>ACM1234</html>", {"Content-Type": "text/html"}, kwargs["url"]),
    )
    store = EvidenceDocumentStore(tmp_path / "evidence")
    service = HardwareEvidenceResearchService(
        approved_reference_provider=None,
        direct_fetch_provider=fetcher,
        html_parser=Parser(),
        evidence_document_store=store,
    )
    source = EvidenceSource(
        source_id=source_id_for_url("https://docs.acme.example/ACM1234"),
        uri="https://docs.acme.example/ACM1234",
        source_type=EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value,
        authority=SourceAuthority.MANUFACTURER,
        manufacturer="Acme Semiconductor",
        identity_scope="exact_product",
        authority_verified=True,
    )

    fetched = service.fetch_evidence_source(source)
    assert fetched.evidence_document is not None
    assert fetched.document is None
    assert parse_calls == []

    parsed = service.parse_evidence_document(fetched)
    assert parsed.document is not None
    assert parse_calls == [source.url]
    assert parsed.document.metadata["evidence_document_id"] == fetched.evidence_document.document_id
    assert parsed.document.document_hash == fetched.evidence_document.content_hash
