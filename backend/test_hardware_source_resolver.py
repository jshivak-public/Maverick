from __future__ import annotations

from dataclasses import dataclass

import pytest

from electrical_design.hardware_evidence_research import (
    FetchArtifact,
    HardwareEvidenceResearchService,
    ParsedDocument,
    ResearchHit,
    SourceAuthorityTier,
)
from hardware_knowledge.models import (
    EvidenceSource,
    IdentityMode,
    PartIdentity,
    SourceAttemptStatus,
    SourceAuthority,
)
from hardware_knowledge.source_resolver import CallbackSourceDiscoveryAdapter, SourceResolver
from hardware_knowledge.sources import (
    EvidenceSourceType,
    SourceDiscoveryMethod,
    expected_claims_for,
    rank_sources,
    source_from_legacy,
    source_id_for_url,
    source_to_legacy,
    with_source_attempt,
)


def identity() -> PartIdentity:
    return PartIdentity(
        mode=IdentityMode.EXACT_MPN,
        manufacturer="Acme Semiconductor",
        canonical_manufacturer="Acme Semiconductor",
        mpn="ACM1234",
    )


def source(
    url: str,
    *,
    source_type: EvidenceSourceType = EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE,
    authority: SourceAuthority = SourceAuthority.MANUFACTURER,
    method: SourceDiscoveryMethod = SourceDiscoveryMethod.MANUFACTURER_SITE,
    status: SourceAttemptStatus = SourceAttemptStatus.UNTRIED,
    ranking: int = 0,
    verified: bool = True,
) -> EvidenceSource:
    return EvidenceSource(
        source_id=source_id_for_url(url),
        uri=url,
        source_type=source_type.value,
        authority=authority,
        manufacturer="Acme Semiconductor" if authority is SourceAuthority.MANUFACTURER else "",
        publisher="Acme Semiconductor" if authority is SourceAuthority.MANUFACTURER else "",
        expected_claims=expected_claims_for(source_type.value),
        discovery_method=method.value,
        identity_scope="exact_product",
        ranking=ranking,
        status=status,
        authority_verified=verified,
    )


def test_stale_cached_source_cannot_outrank_fresh_canonical_source_forever() -> None:
    stale = source(
        "https://acme.example/old/ACM1234",
        method=SourceDiscoveryMethod.CACHE_REHYDRATION,
        ranking=999999,
    )
    fresh = source("https://acme.example/products/ACM1234")

    ranked = rank_sources(identity(), [stale, fresh])

    assert ranked[0].url == fresh.url
    assert ranked[0].ranking > ranked[1].ranking
    assert ranked[1].ranking != 999999


def test_timeout_on_source_a_leaves_untried_source_b_eligible() -> None:
    timed_out = with_source_attempt(
        source("https://acme.example/products/ACM1234"),
        SourceAttemptStatus.TIMEOUT,
        operation="fetch",
    )
    backup = source(
        "https://acme.example/docs/ACM1234.pdf",
        source_type=EvidenceSourceType.MANUFACTURER_DATASHEET,
    )
    ranked = rank_sources(identity(), [timed_out, backup])

    chosen = SourceResolver.next_for_fetch(ranked)

    assert chosen is not None
    assert chosen.url == backup.url
    assert timed_out.status is SourceAttemptStatus.TIMEOUT


def test_identity_mismatch_on_one_source_does_not_poison_another() -> None:
    mismatch = with_source_attempt(
        source("https://acme.example/products/ACM1234"),
        SourceAttemptStatus.IDENTITY_MISMATCH,
        operation="bind_identity",
    )
    ordering = source(
        "https://acme.example/ordering/ACM1234",
        source_type=EvidenceSourceType.MANUFACTURER_ORDERING_TABLE,
    )
    chosen = SourceResolver.next_for_fetch(rank_sources(identity(), [mismatch, ordering]))

    assert chosen is not None
    assert chosen.url == ordering.url


def test_multiple_manufacturer_sources_coexist() -> None:
    product = source("https://acme.example/products/ACM1234")
    datasheet = source(
        "https://acme.example/docs/ACM1234.pdf",
        source_type=EvidenceSourceType.MANUFACTURER_DATASHEET,
    )
    ordering = source(
        "https://acme.example/ordering/ACM1234",
        source_type=EvidenceSourceType.MANUFACTURER_ORDERING_TABLE,
    )

    resolved = SourceResolver().resolve(identity(), seed_sources=[product, datasheet, ordering])

    assert {item.url for item in resolved} == {product.url, datasheet.url, ordering.url}
    assert all(item.authority is SourceAuthority.MANUFACTURER for item in resolved)


def test_product_page_and_datasheet_advertise_different_claims() -> None:
    product_claims = set(expected_claims_for(EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value))
    datasheet_claims = set(expected_claims_for(EvidenceSourceType.MANUFACTURER_DATASHEET.value))

    assert "commercial_status" in product_claims
    assert "electrical_ratings" not in product_claims
    assert "electrical_ratings" in datasheet_claims
    assert "interfaces" in datasheet_claims


def test_web_result_cannot_overwrite_manufacturer_source_for_same_url() -> None:
    url = "https://acme.example/products/ACM1234"
    manufacturer = source(url)
    web = source(
        url,
        source_type=EvidenceSourceType.OTHER_WEB_SOURCE,
        authority=SourceAuthority.THIRD_PARTY,
        method=SourceDiscoveryMethod.GENERAL_WEB,
        verified=False,
    )

    resolved = SourceResolver().resolve(identity(), seed_sources=[manufacturer, web])

    assert len(resolved) == 1
    assert resolved[0].authority is SourceAuthority.MANUFACTURER
    assert resolved[0].source_type == EvidenceSourceType.MANUFACTURER_PRODUCT_PAGE.value
    assert resolved[0].discovery_method == SourceDiscoveryMethod.MANUFACTURER_SITE.value


def test_source_resolver_has_no_fetch_side_effects() -> None:
    calls: list[str] = []

    def discover(part: PartIdentity, context: dict[str, object]):
        calls.append(part.mpn)
        return [source("https://acme.example/products/ACM1234")]

    resolver = SourceResolver([CallbackSourceDiscoveryAdapter("fake", discover)])
    resolved = resolver.resolve(identity())

    assert calls == ["ACM1234"]
    assert resolved[0].status is SourceAttemptStatus.UNTRIED
    assert resolved[0].attempts == ()


@dataclass
class FakeDiscoveryProvider:
    name: str = "native_manufacturer"

    def discover(self, **kwargs):
        return [
            ResearchHit(
                url="https://acme.example/products/ACM1234",
                provider=self.name,
                title="ACM1234 Product",
                authority_tier=SourceAuthorityTier.MANUFACTURER_TECHNICAL.value,
                discovery_kind="manufacturer_site",
            ),
            ResearchHit(
                url="https://acme.example/docs/ACM1234.pdf",
                provider=self.name,
                title="ACM1234 Datasheet",
                authority_tier=SourceAuthorityTier.MANUFACTURER_TECHNICAL.value,
                discovery_kind="manufacturer_site",
            ),
        ]


class FetchMustNotRun:
    name = "must_not_run"

    def fetch(self, url: str, *, timeout_seconds: float, max_bytes: int):
        raise AssertionError("source discovery fetched document bytes")


def test_research_service_discovery_does_not_fetch() -> None:
    service = HardwareEvidenceResearchService(
        approved_reference_provider=None,
        manufacturer_discovery_provider=FakeDiscoveryProvider(),
        direct_fetch_provider=FetchMustNotRun(),
        authority_resolver=lambda manufacturer, url, provider: SourceAuthorityTier.MANUFACTURER_TECHNICAL.value,
    )
    # Explicitly suppress the default reference corpus so this test has only the
    # fake provider lane and remains filesystem-independent.
    service.approved_reference_provider = None

    result = service.discover_sources(
        {"manufacturer": "Acme Semiconductor", "mpn": "ACM1234"},
        {"manufacturer": "Acme Semiconductor", "mpn": "ACM1234"},
        manufacturer_domain="acme.example",
    )

    assert len(result.sources) == 2
    assert all(item.status is SourceAttemptStatus.UNTRIED for item in result.sources)


class TimeoutFetcher:
    name = "timeout_fetcher"

    def fetch(self, url: str, *, timeout_seconds: float, max_bytes: int):
        raise TimeoutError("simulated timeout")


def test_fetch_timeout_is_recorded_only_on_that_source() -> None:
    service = HardwareEvidenceResearchService(
        approved_reference_provider=None,
        direct_fetch_provider=TimeoutFetcher(),
    )
    service.approved_reference_provider = None
    a = source("https://acme.example/products/ACM1234")
    b = source(
        "https://acme.example/docs/ACM1234.pdf",
        source_type=EvidenceSourceType.MANUFACTURER_DATASHEET,
    )

    outcome = service.fetch_source(a, manufacturer="Acme Semiconductor")
    next_source = SourceResolver.next_for_fetch(rank_sources(identity(), [outcome.source, b]))

    assert outcome.source.status is SourceAttemptStatus.TIMEOUT
    assert next_source is not None
    assert next_source.url == b.url
    assert b.status is SourceAttemptStatus.UNTRIED


@pytest.mark.parametrize(
    "status",
    [
        SourceAttemptStatus.UNTRIED,
        SourceAttemptStatus.FETCHED,
        SourceAttemptStatus.PARSED,
        SourceAttemptStatus.IDENTITY_MISMATCH,
        SourceAttemptStatus.TIMEOUT,
        SourceAttemptStatus.FORBIDDEN,
        SourceAttemptStatus.NOT_FOUND,
        SourceAttemptStatus.EXHAUSTED,
    ],
)
def test_canonical_source_attempt_status_survives_legacy_round_trip(status: SourceAttemptStatus) -> None:
    original = source("https://acme.example/products/ACM1234", status=status)
    legacy = source_to_legacy(original)
    restored = source_from_legacy(legacy, identity=identity(), default_manufacturer="Acme Semiconductor")

    assert restored is not None
    assert restored.status is status
