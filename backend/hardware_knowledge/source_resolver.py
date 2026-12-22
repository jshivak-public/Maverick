"""Generic source resolution for hardware evidence.

``SourceResolver`` is intentionally side-effect free. It accepts a resolved
``PartIdentity`` plus source candidates produced by cache/registry/provider
adapters, merges duplicate URLs monotonically, derives source semantics, and
returns a ranked list. It never performs HTTP/browser fetches and never decides
whether an electrical constraint passes.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from .models import EvidenceSource, PartIdentity
from .sources import next_source_for_fetch, rank_sources, source_from_legacy


class SourceDiscoveryAdapter(Protocol):
    """Discovery-only adapter. Implementations must not fetch document bytes."""

    name: str

    def discover(self, identity: PartIdentity, context: Mapping[str, Any]) -> Iterable[EvidenceSource | Mapping[str, Any]]:
        ...


@dataclass(slots=True)
class CallbackSourceDiscoveryAdapter:
    name: str
    callback: Callable[[PartIdentity, Mapping[str, Any]], Iterable[EvidenceSource | Mapping[str, Any]]]

    def discover(self, identity: PartIdentity, context: Mapping[str, Any]) -> Iterable[EvidenceSource | Mapping[str, Any]]:
        return self.callback(identity, context)


class SourceResolver:
    """Resolve and rank source candidates for one already-resolved identity."""

    def __init__(self, adapters: Sequence[SourceDiscoveryAdapter] = ()) -> None:
        self.adapters = tuple(adapters)

    def resolve(
        self,
        identity: PartIdentity,
        *,
        context: Mapping[str, Any] | None = None,
        seed_sources: Iterable[EvidenceSource | Mapping[str, Any]] = (),
    ) -> list[EvidenceSource]:
        if not isinstance(identity, PartIdentity):
            raise TypeError("SourceResolver requires a typed PartIdentity")
        ctx = dict(context or {})
        manufacturer = identity.canonical_manufacturer or identity.manufacturer
        sources: list[EvidenceSource] = []

        def add(raw: EvidenceSource | Mapping[str, Any], *, cached: bool = False) -> None:
            if isinstance(raw, EvidenceSource):
                sources.append(raw)
                return
            if not isinstance(raw, Mapping):
                return
            source = source_from_legacy(
                raw,
                identity=identity,
                default_manufacturer=manufacturer,
                cached=cached,
            )
            if source is not None:
                sources.append(source)

        for raw in seed_sources:
            cached = isinstance(raw, Mapping) and str(raw.get("discovery_method") or raw.get("discovery_stage") or "").casefold() in {
                "cache", "cache_rehydration", "cached", "official_source_cache",
            }
            add(raw, cached=cached)
        for adapter in self.adapters:
            for raw in adapter.discover(identity, ctx):
                add(raw)
        return rank_sources(identity, sources)

    @staticmethod
    def next_for_fetch(
        sources: Sequence[EvidenceSource],
        *,
        excluded_urls: Iterable[str] = (),
    ) -> EvidenceSource | None:
        return next_source_for_fetch(sources, excluded_urls=excluded_urls)


__all__ = [
    "CallbackSourceDiscoveryAdapter",
    "SourceDiscoveryAdapter",
    "SourceResolver",
]
