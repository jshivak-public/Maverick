from __future__ import annotations

import electrical_design.manufacturer_registry as registry_module
from electrical_design.manufacturer_registry import ManufacturerRegistry
from electrical_design.part_resolution import _candidate_evidence_merge
from electrical_design.selection_contract import exact_identity_record
from hardware_knowledge.identity import merge_part_identities, same_exact_identity
from hardware_knowledge.models import (
    IdentityAuthority,
    IdentityBindingStatus,
    IdentityMode,
    PartIdentity,
)
from product_identity import resolve_part_identity


def _manufacturer_evidence(*, binding: str, evidence_id: str = "identity-doc") -> dict:
    return {
        "evidence_id": evidence_id,
        "authority": "manufacturer",
        "verified_domain": True,
        "identity_binding": binding,
        "content_hash": f"sha256:{evidence_id}",
    }


def test_numeric_manufacturer_product_number_is_distinct_from_numeric_specification() -> None:
    product = resolve_part_identity({
        "manufacturer": "Example Motion",
        "manufacturer_product_number": "30902063",
        "source_kind": "distributor",
    })
    assert product is not None
    assert product.mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER
    assert product.manufacturer_product_number == "30902063"
    assert product.binding_status is IdentityBindingStatus.EXACT_BOUND

    numeric_proposal = resolve_part_identity({
        "manufacturer": "Example Motion",
        "exact_part": "30902063",
        "source_kind": "model",
    })
    assert numeric_proposal is not None
    assert numeric_proposal.mode is IdentityMode.MANUFACTURER_PRODUCT_NAME
    assert numeric_proposal.manufacturer_product_number == ""
    assert numeric_proposal.binding_status is IdentityBindingStatus.UNANCHORED


def test_exact_mpn_is_explicit_typed_identity() -> None:
    identity = resolve_part_identity({
        "manufacturer": "Example Semiconductor",
        "mpn": "EXM32F405RGT6",
        "source_kind": "distributor",
    })
    assert identity is not None
    assert identity.mode is IdentityMode.EXACT_MPN
    assert identity.mpn == "EXM32F405RGT6"
    assert identity.has_exact_expression is True


def test_family_variant_uses_structured_variant_attributes() -> None:
    identity = resolve_part_identity({
        "manufacturer": "Example Motors",
        "product_family": "V2207 V2",
        "variant_attributes": {"kv": 2550},
        "source_kind": "web",
    })
    assert identity is not None
    assert identity.mode is IdentityMode.FAMILY_VARIANT
    assert identity.product_family == "V2207 V2"
    assert identity.variant_mapping == {"kv": 2550}
    assert identity.mpn == ""


def test_ordering_table_exact_identity_is_first_class() -> None:
    identity = resolve_part_identity({
        "manufacturer": "Example Devices",
        "identity_mode": "ORDERING_TABLE",
        "product_family": "X100",
        "ordering_code": "X100-Q32-T",
        "evidence_records": [_manufacturer_evidence(binding="ordering_table")],
    })
    assert identity is not None
    assert identity.mode is IdentityMode.ORDERING_TABLE
    assert identity.ordering_code == "X100-Q32-T"
    assert identity.binding_status is IdentityBindingStatus.EXACT_BOUND
    assert identity.authority is IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE


def test_manufacturer_alias_is_canonicalized_without_changing_raw_alias(tmp_path, monkeypatch) -> None:
    registry = ManufacturerRegistry(tmp_path / "manufacturer_registry.json")
    registry.register_verified(
        "Example Devices Corporation",
        "example-devices.test",
        trust_basis="explicitly_configured",
        aliases=("Example Devices", "ExampleDev"),
        persist=False,
    )
    monkeypatch.setattr(registry_module, "_DEFAULT_REGISTRY", registry)

    identity = resolve_part_identity({
        "manufacturer": "ExampleDev",
        "mpn": "EX-100",
        "source_kind": "model",
    })
    assert identity is not None
    assert identity.manufacturer == "ExampleDev"
    assert identity.canonical_manufacturer == "Example Devices Corporation"
    assert "ExampleDev" in identity.aliases


def test_lower_authority_conflicting_manufacturer_is_rejected() -> None:
    current = PartIdentity(
        mode=IdentityMode.EXACT_MPN,
        manufacturer="Manufacturer A",
        canonical_manufacturer="Manufacturer A",
        mpn="P-100",
        binding_status=IdentityBindingStatus.EXACT_BOUND,
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
        identity_evidence_refs=("mfg-a",),
    )
    incoming = PartIdentity(
        mode=IdentityMode.EXACT_MPN,
        manufacturer="Manufacturer B",
        canonical_manufacturer="Manufacturer B",
        mpn="P-100",
        binding_status=IdentityBindingStatus.UNANCHORED,
        authority=IdentityAuthority.MODEL_GENERATED_PROPOSAL,
    )
    merged = merge_part_identities(current, incoming)
    assert merged.accepted_incoming is False
    assert merged.conflict is True
    assert merged.identity.canonical_manufacturer == "Manufacturer A"
    assert merged.identity.authority is IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE


def test_sibling_mpn_cannot_satisfy_exact_identity() -> None:
    selected = PartIdentity(
        mode=IdentityMode.EXACT_MPN,
        manufacturer="Example Semiconductor",
        mpn="ABC-100-A",
        binding_status=IdentityBindingStatus.EXACT_BOUND,
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
    )
    sibling = PartIdentity(
        mode=IdentityMode.EXACT_MPN,
        manufacturer="Example Semiconductor",
        mpn="ABC-100-B",
        binding_status=IdentityBindingStatus.EXACT_BOUND,
        authority=IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE,
    )
    assert same_exact_identity(selected, sibling) is False
    merged = merge_part_identities(selected, sibling)
    assert merged.conflict is True
    assert merged.identity.binding_status is IdentityBindingStatus.CONFLICT


def test_model_generated_sku_remains_unanchored_without_external_support() -> None:
    identity = resolve_part_identity({
        "manufacturer": "Example Robotics",
        "mpn": "XR-4200-A",
        "source_kind": "model",
        "candidate_discovery_unverified": True,
    })
    assert identity is not None
    assert identity.mode is IdentityMode.EXACT_MPN
    assert identity.binding_status is IdentityBindingStatus.UNANCHORED
    assert identity.authority is IdentityAuthority.MODEL_GENERATED_PROPOSAL
    assert identity.identity_evidence_refs == ()


def test_product_family_is_not_silently_treated_as_exact_orderable() -> None:
    record = {
        "manufacturer": "Example Motors",
        "product_family": "V-Series",
        "source_kind": "manufacturer",
        "manufacturer_domain_trusted": True,
        "evidence_records": [_manufacturer_evidence(binding="product_family")],
    }
    identity = resolve_part_identity(record)
    assert identity is not None
    assert identity.mode is IdentityMode.FAMILY_VARIANT
    assert identity.binding_status is IdentityBindingStatus.FAMILY_BOUND
    assert identity.has_exact_expression is False
    assert exact_identity_record(record) == {}


def test_family_variant_can_be_exact_without_traditional_mpn() -> None:
    record = {
        "manufacturer": "Example Motors",
        "product_family": "V2207 V2",
        "variant_attributes": {"kv": 2550},
        "evidence_records": [_manufacturer_evidence(binding="product_family_variant")],
    }
    identity = resolve_part_identity(record)
    assert identity is not None
    assert identity.mode is IdentityMode.FAMILY_VARIANT
    assert identity.mpn == ""
    assert identity.variant_mapping == {"kv": 2550}
    assert identity.binding_status is IdentityBindingStatus.EXACT_BOUND
    assert identity.has_exact_expression is True
    legacy = exact_identity_record(record)
    assert legacy["mpn"] == ""
    assert legacy["product_family"] == "V2207 V2"
    assert legacy["variant_attributes"] == {"kv": 2550}


def test_catalog_sku_requires_manufacturer_catalog_semantics() -> None:
    assert resolve_part_identity({
        "manufacturer": "Example Devices",
        "catalog_sku": "CAT-42",
        "source_kind": "catalog",
    }) is None

    identity = resolve_part_identity({
        "manufacturer": "Example Devices",
        "catalog_sku": "CAT-42",
        "catalog_semantics": "manufacturer_catalog",
        "source_kind": "catalog",
    })
    assert identity is not None
    assert identity.mode is IdentityMode.CATALOG_SKU
    assert identity.catalog_sku == "CAT-42"


def test_runtime_candidate_merge_preserves_stronger_manufacturer_bound_identity() -> None:
    durable = {
        "manufacturer": "Manufacturer A",
        "mpn": "P-100",
        "exact_part": "P-100",
        "source_kind": "manufacturer",
        "manufacturer_domain_trusted": True,
        "evidence_records": [_manufacturer_evidence(binding="exact_product", evidence_id="mfg-a")],
    }
    conflicting_refresh = {
        "manufacturer": "Manufacturer B",
        "mpn": "P-100",
        "exact_part": "P-100",
        "source_kind": "model",
        "candidate_discovery_unverified": True,
    }
    merged = _candidate_evidence_merge(durable, conflicting_refresh)
    assert merged["manufacturer"] == "Manufacturer A"
    assert merged["mpn"] == "P-100"
    assert merged["identity_authority"] == "MANUFACTURER_EXACT_ORDERABLE"
    assert merged["identity_binding_status"] == "EXACT_BOUND"
    assert merged["identity_merge_conflicts"][-1]["incoming_rejected"] is True


def test_stronger_evidence_monotonically_upgrades_persisted_model_authority() -> None:
    identity = resolve_part_identity({
        "manufacturer": "Example Devices",
        "mpn": "EX-200",
        "identity_authority": "MODEL_GENERATED_PROPOSAL",
        "identity_binding_status": "UNANCHORED",
        "evidence_records": [_manufacturer_evidence(binding="exact_product", evidence_id="mfg-upgrade")],
    })
    assert identity is not None
    assert identity.authority is IdentityAuthority.MANUFACTURER_EXACT_ORDERABLE
    assert identity.binding_status is IdentityBindingStatus.EXACT_BOUND


def test_changed_sibling_mpn_does_not_inherit_stale_nested_authority() -> None:
    identity = resolve_part_identity({
        "manufacturer": "Example Semiconductor",
        "mpn": "ABC-100-B",
        "source_kind": "model",
        "normalized_identity": {
            "manufacturer": "Example Semiconductor",
            "mpn": "ABC-100-A",
            "identity_mode": "EXACT_MPN",
            "identity_authority": "MANUFACTURER_EXACT_ORDERABLE",
            "identity_binding_status": "EXACT_BOUND",
            "identity_evidence_refs": ["evidence-for-a"],
        },
    })
    assert identity is not None
    assert identity.mpn == "ABC-100-B"
    assert identity.authority is IdentityAuthority.MODEL_GENERATED_PROPOSAL
    assert identity.binding_status is IdentityBindingStatus.UNANCHORED
    assert "evidence-for-a" not in identity.identity_evidence_refs


def test_manufacturer_family_source_uses_family_authority_tier() -> None:
    identity = resolve_part_identity({
        "manufacturer": "Example Motors",
        "product_family": "V-Series",
        "source_kind": "manufacturer",
        "manufacturer_domain_trusted": True,
    })
    assert identity is not None
    assert identity.authority is IdentityAuthority.MANUFACTURER_FAMILY_VARIANT
    assert identity.binding_status is IdentityBindingStatus.FAMILY_BOUND
