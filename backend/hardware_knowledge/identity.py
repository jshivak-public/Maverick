"""Pure typed identity semantics for Maverick hardware knowledge.

This module does not fetch evidence and does not evaluate electrical constraints.
It only represents commercial identity, compares identity expressions, and merges
identity assertions monotonically according to explicit authority.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping

from .models import (
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
)


CanonicalizeManufacturer = Callable[[str], str]


def _text(value: Any) -> str:
    return str(value or "").strip()


def _fold(value: Any) -> str:
    return "".join(ch for ch in _text(value).casefold() if ch.isalnum())


def _variant_key(identity: PartIdentity) -> tuple[tuple[str, str], ...]:
    return tuple(
        sorted(
            (str(key).casefold(), repr(value))
            for key, value in identity.variant_mapping.items()
        )
    )


def canonical_manufacturer_name(
    manufacturer: Any,
    canonicalize: CanonicalizeManufacturer | None = None,
) -> str:
    raw = _text(manufacturer)
    if not raw:
        return ""
    if canonicalize is None:
        return raw
    normalized = _text(canonicalize(raw))
    return normalized or raw


def with_canonical_manufacturer(
    identity: PartIdentity,
    canonicalize: CanonicalizeManufacturer | None = None,
) -> PartIdentity:
    canonical = canonical_manufacturer_name(identity.canonical_manufacturer or identity.manufacturer, canonicalize)
    aliases = list(identity.aliases)
    raw = _text(identity.manufacturer)
    if raw and canonical and _fold(raw) != _fold(canonical) and raw not in aliases:
        aliases.append(raw)
    return replace(identity, canonical_manufacturer=canonical, aliases=tuple(aliases))


def same_manufacturer(left: PartIdentity, right: PartIdentity) -> bool:
    left_name = _fold(left.canonical_manufacturer or left.manufacturer)
    right_name = _fold(right.canonical_manufacturer or right.manufacturer)
    if not left_name or not right_name:
        return True
    return left_name == right_name


def same_exact_identity(left: PartIdentity, right: PartIdentity) -> bool:
    """Return True only when two exact expressions identify the same product.

    Family membership is deliberately insufficient: sibling MPNs/orderable codes
    remain distinct exact identities even when they share one family.
    """
    if not left.has_exact_expression or not right.has_exact_expression:
        return False
    if not same_manufacturer(left, right):
        return False

    # Same explicit mode is the strongest deterministic comparison.
    if left.mode is right.mode:
        if left.mode is IdentityMode.FAMILY_VARIANT:
            return bool(
                _fold(left.product_family) == _fold(right.product_family)
                and _variant_key(left) == _variant_key(right)
            )
        return bool(_fold(left.exact_identifier) and _fold(left.exact_identifier) == _fold(right.exact_identifier))

    # An ordering-table row may publish the same literal code as an MPN or
    # manufacturer product number. Literal equality is enough; family similarity
    # alone is never enough.
    left_code = _fold(left.exact_identifier)
    right_code = _fold(right.exact_identifier)
    if left_code and right_code and left_code == right_code:
        return True

    # Family+variant is only equivalent to another representation when an alias
    # explicitly contains the other exact code. Do not guess from family prefixes.
    left_aliases = {_fold(value) for value in left.aliases if _fold(value)}
    right_aliases = {_fold(value) for value in right.aliases if _fold(value)}
    return bool((right_code and right_code in left_aliases) or (left_code and left_code in right_aliases))


def family_compatible(left: PartIdentity, right: PartIdentity) -> bool:
    if not same_manufacturer(left, right):
        return False
    left_family = _fold(left.product_family)
    right_family = _fold(right.product_family)
    if not left_family or not right_family:
        return True
    return left_family == right_family


def binding_rank(status: IdentityBindingStatus) -> int:
    return {
        IdentityBindingStatus.UNANCHORED: 0,
        IdentityBindingStatus.FAMILY_BOUND: 1,
        IdentityBindingStatus.EXACT_BOUND: 2,
        IdentityBindingStatus.CONFLICT: -1,
    }[status]


@dataclass(frozen=True, slots=True)
class IdentityMergeResult:
    identity: PartIdentity
    accepted_incoming: bool
    conflict: bool = False
    reason: str = ""


def _union_text(left: tuple[str, ...], right: tuple[str, ...]) -> tuple[str, ...]:
    values: list[str] = []
    for item in (*left, *right):
        text = _text(item)
        if text and text not in values:
            values.append(text)
    return tuple(values)


def _compatible_metadata_merge(stronger: PartIdentity, weaker: PartIdentity) -> PartIdentity:
    """Union provenance/aliases without allowing weaker identity fields to replace."""
    product_family = stronger.product_family or weaker.product_family
    package_variant = stronger.package_variant or weaker.package_variant
    display_name = stronger.display_name or weaker.display_name
    return replace(
        stronger,
        product_family=product_family,
        package_variant=package_variant,
        display_name=display_name,
        aliases=_union_text(stronger.aliases, weaker.aliases),
        identity_evidence_refs=_union_text(stronger.identity_evidence_refs, weaker.identity_evidence_refs),
    )


def merge_part_identities(current: PartIdentity, incoming: PartIdentity) -> IdentityMergeResult:
    """Merge two identity assertions with monotonic authority.

    Rules:
    * lower authority never overwrites a stronger manufacturer-bound identity;
    * a higher-authority contradictory identity may replace a weaker proposal;
    * equal-authority contradictory exact identities become an explicit conflict;
    * sibling MPNs are conflicts, not family-equivalent identities;
    * weaker family evidence may enrich, but never demote, an exact identity.
    """
    if current.binding_status is IdentityBindingStatus.CONFLICT:
        return IdentityMergeResult(current, False, True, "current_identity_is_conflicted")

    manufacturer_conflict = not same_manufacturer(current, incoming)
    if manufacturer_conflict:
        if incoming.authority < current.authority:
            return IdentityMergeResult(current, False, True, "lower_authority_manufacturer_conflict")
        if incoming.authority > current.authority:
            return IdentityMergeResult(incoming, True, True, "higher_authority_replaced_conflicting_manufacturer")
        conflicted = replace(
            current,
            binding_status=IdentityBindingStatus.CONFLICT,
            aliases=_union_text(current.aliases, incoming.aliases),
            identity_evidence_refs=_union_text(current.identity_evidence_refs, incoming.identity_evidence_refs),
        )
        return IdentityMergeResult(conflicted, False, True, "equal_authority_manufacturer_conflict")

    exact_conflict = bool(
        current.has_exact_expression
        and incoming.has_exact_expression
        and not same_exact_identity(current, incoming)
    )
    if exact_conflict:
        if incoming.authority < current.authority:
            return IdentityMergeResult(current, False, True, "lower_authority_exact_identity_conflict")
        if incoming.authority > current.authority:
            return IdentityMergeResult(incoming, True, True, "higher_authority_replaced_conflicting_exact_identity")
        conflicted = replace(
            current,
            binding_status=IdentityBindingStatus.CONFLICT,
            aliases=_union_text(current.aliases, incoming.aliases),
            identity_evidence_refs=_union_text(current.identity_evidence_refs, incoming.identity_evidence_refs),
        )
        return IdentityMergeResult(conflicted, False, True, "equal_authority_exact_identity_conflict")

    if not family_compatible(current, incoming):
        if incoming.authority < current.authority:
            return IdentityMergeResult(current, False, True, "lower_authority_family_conflict")
        if incoming.authority > current.authority:
            return IdentityMergeResult(incoming, True, True, "higher_authority_replaced_conflicting_family")
        conflicted = replace(current, binding_status=IdentityBindingStatus.CONFLICT)
        return IdentityMergeResult(conflicted, False, True, "equal_authority_family_conflict")

    # Same/equivalent identity: choose strongest authority first, then strongest
    # binding status. This is monotonic even when provider refreshes are sparse.
    if incoming.authority > current.authority:
        stronger, weaker, accepted = incoming, current, True
    elif incoming.authority < current.authority:
        stronger, weaker, accepted = current, incoming, False
    elif binding_rank(incoming.binding_status) > binding_rank(current.binding_status):
        stronger, weaker, accepted = incoming, current, True
    else:
        stronger, weaker, accepted = current, incoming, False

    # An exact expression should not be replaced by family-only metadata at the
    # same or lower authority even if the family assertion is newer.
    if current.has_exact_expression and not incoming.has_exact_expression and incoming.authority <= current.authority:
        stronger, weaker, accepted = current, incoming, False
    elif incoming.has_exact_expression and not current.has_exact_expression and incoming.authority >= current.authority:
        stronger, weaker, accepted = incoming, current, True

    merged = _compatible_metadata_merge(stronger, weaker)
    if binding_rank(weaker.binding_status) > binding_rank(merged.binding_status):
        merged = replace(merged, binding_status=weaker.binding_status)
    if weaker.authority > merged.authority:
        merged = replace(merged, authority=weaker.authority)
    return IdentityMergeResult(merged, accepted, False, "compatible_monotonic_merge")


__all__ = [
    "CanonicalizeManufacturer",
    "IdentityMergeResult",
    "binding_rank",
    "canonical_manufacturer_name",
    "family_compatible",
    "merge_part_identities",
    "same_exact_identity",
    "same_manufacturer",
    "with_canonical_manufacturer",
]
