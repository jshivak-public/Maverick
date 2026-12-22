"""Typed domain model for Maverick's generic hardware knowledge pipeline.

The existing electrical realization runtime remains dict-based.  These types are
an additive boundary that makes the intended semantics explicit before the
runtime is migrated:

requirement -> candidate -> identity -> source -> immutable evidence -> facts
-> deterministic proof -> verified part -> durable knowledge.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Any, TypeAlias


FrozenScalar: TypeAlias = str | int | float | bool | None
FrozenValue: TypeAlias = FrozenScalar | tuple["FrozenValue", ...] | tuple[tuple[str, "FrozenValue"], ...]


def freeze_value(value: Any) -> FrozenValue:
    """Recursively copy JSON-like data into an immutable representation."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return tuple(sorted((str(key), freeze_value(item)) for key, item in value.items()))
    if isinstance(value, (set, frozenset)):
        frozen = [freeze_value(item) for item in value]
        return tuple(sorted(frozen, key=repr))
    if isinstance(value, (list, tuple)):
        return tuple(freeze_value(item) for item in value)
    return str(value)


def thaw_value(value: FrozenValue) -> Any:
    """Convert :func:`freeze_value` output back to ordinary JSON-like data."""
    if isinstance(value, tuple):
        if all(
            isinstance(item, tuple)
            and len(item) == 2
            and isinstance(item[0], str)
            for item in value
        ):
            return {key: thaw_value(item) for key, item in value}
        return [thaw_value(item) for item in value]
    return value


def _text(value: Any) -> str:
    return str(value or "").strip()


def _clean_ids(values: tuple[str, ...]) -> tuple[str, ...]:
    output: list[str] = []
    for value in values:
        text = _text(value)
        if text and text not in output:
            output.append(text)
    return tuple(output)


class IdentityMode(str, Enum):
    EXACT_MPN = "EXACT_MPN"
    MANUFACTURER_PRODUCT_NUMBER = "MANUFACTURER_PRODUCT_NUMBER"
    FAMILY_VARIANT = "FAMILY_VARIANT"
    ORDERING_TABLE = "ORDERING_TABLE"
    CATALOG_SKU = "CATALOG_SKU"
    # Compatibility for finished products whose manufacturer publishes a unique
    # commercial name but no orderable code. New code should prefer one of the
    # five explicit commercial identity modes above whenever possible.
    MANUFACTURER_PRODUCT_NAME = "MANUFACTURER_PRODUCT_NAME"


class IdentityBindingStatus(str, Enum):
    """How strongly an identity expression is bound to a physical product."""

    UNANCHORED = "UNANCHORED"
    FAMILY_BOUND = "FAMILY_BOUND"
    EXACT_BOUND = "EXACT_BOUND"
    CONFLICT = "CONFLICT"


class IdentityAuthority(IntEnum):
    """Monotonic authority ordering for identity merges.

    The ordering is deliberately about *identity*, not electrical truth. A
    manufacturer-bound identity may still have completely unknown ratings.
    """

    UNKNOWN = 0
    MODEL_GENERATED_PROPOSAL = 10
    GENERAL_WEB_RESULT = 20
    TRUSTED_COMPONENT_CATALOG = 30
    AUTHORIZED_DISTRIBUTOR_EXACT = 40
    MANUFACTURER_FAMILY_VARIANT = 50
    MANUFACTURER_EXACT_ORDERABLE = 60


class SelectionPolicy(str, Enum):
    """How architecture constrains downstream physical part selection."""

    REQUIREMENT_ONLY = "REQUIREMENT_ONLY"
    PREFERRED_WITH_FALLBACK = "PREFERRED_WITH_FALLBACK"
    EXACT_REQUIRED = "EXACT_REQUIRED"


class ConstraintOperator(str, Enum):
    EQ = "EQ"
    NE = "NE"
    GTE = "GTE"
    LTE = "LTE"
    IN = "IN"
    CONTAINS = "CONTAINS"
    COMPATIBLE_WITH = "COMPATIBLE_WITH"


class SourceAuthority(str, Enum):
    MANUFACTURER = "MANUFACTURER"
    STANDARDS_BODY = "STANDARDS_BODY"
    AUTHORIZED_DISTRIBUTOR = "AUTHORIZED_DISTRIBUTOR"
    TRUSTED_CATALOG = "TRUSTED_CATALOG"
    APPROVED_REFERENCE = "APPROVED_REFERENCE"
    USER_PROVIDED = "USER_PROVIDED"
    THIRD_PARTY = "THIRD_PARTY"
    MODEL = "MODEL"
    UNKNOWN = "UNKNOWN"


class EvidenceIdentityBindingStatus(str, Enum):
    """Identity-binding result for one immutable EvidenceDocument.

    Fetch/parse success never implies any of these states.  A separate binding
    stage must compare document identity scope/content with the selected part.
    """

    UNBOUND = "UNBOUND"
    COMPATIBLE = "COMPATIBLE"
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    SCOPE_INCOMPATIBLE = "SCOPE_INCOMPATIBLE"
    CONFLICT = "CONFLICT"


class SourceAttemptStatus(str, Enum):
    """Per-source retrieval/binding state.

    The first eight values are the canonical source-resolution state machine.
    The trailing values are retained only so older dict-based diagnostics can be
    projected into the typed domain during migration. New source scheduling must
    use the canonical states and must keep them scoped to one ``EvidenceSource``.
    """

    UNTRIED = "UNTRIED"
    FETCHED = "FETCHED"
    PARSED = "PARSED"
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    TIMEOUT = "TIMEOUT"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    EXHAUSTED = "EXHAUSTED"

    # Compatibility-only states from the first typed-domain migration.
    DISCOVERED = "DISCOVERED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


class FactMethod(str, Enum):
    DETERMINISTIC_EXTRACTION = "DETERMINISTIC_EXTRACTION"
    LLM_EXTRACTION = "LLM_EXTRACTION"
    HUMAN_EXTRACTION = "HUMAN_EXTRACTION"
    IMPORTED = "IMPORTED"


class FactPredicate(str, Enum):
    """Canonical typed predicates for source-backed hardware facts.

    The catalog is intentionally generic.  Add a predicate when the engineering
    meaning is stable across products; do not encode a vendor/product name here.
    """

    SUPPLY_VOLTAGE_MIN_V = "supply_voltage_min_v"
    SUPPLY_VOLTAGE_MAX_V = "supply_voltage_max_v"
    RATED_SERIES_CELLS = "rated_series_cells"
    CONTINUOUS_CURRENT_A = "continuous_current_a"
    PEAK_CURRENT_A = "peak_current_a"
    MOTOR_KV = "motor_kv"
    CAPACITY_MAH = "capacity_mah"
    DISCHARGE_C = "discharge_c"
    BATTERY_CHEMISTRY = "battery_chemistry"
    ENERGY_WH = "energy_wh"
    PACKAGE = "package"
    PIN_COUNT = "pin_count"
    UART_COUNT = "uart_count"
    UART_SUPPORTED = "uart_supported"
    SPI_SUPPORTED = "spi_supported"
    I2C_SUPPORTED = "i2c_supported"
    CAN_SUPPORTED = "can_supported"
    USB_SUPPORTED = "usb_supported"
    LOGIC_VOLTAGE_V = "logic_voltage_v"
    LOGIC_VOLTAGE_MIN_V = "logic_voltage_min_v"
    LOGIC_VOLTAGE_MAX_V = "logic_voltage_max_v"
    CONNECTOR_TYPE = "connector_type"
    MASS_G = "mass_g"
    DIMENSIONS = "dimensions"
    PIN_FUNCTION = "pin_function"
    TERMINAL_TYPE = "terminal_type"
    LIFECYCLE_STATUS = "lifecycle_status"
    TEMPERATURE_MIN_C = "temperature_min_c"
    TEMPERATURE_MAX_C = "temperature_max_c"
    CHANNEL_COUNT = "channel_count"
    TOPOLOGY = "topology"
    FIRMWARE_COMPATIBILITY = "firmware_compatibility"
    PROTOCOL_COMPATIBILITY = "protocol_compatibility"


class ProofMethod(str, Enum):
    DETERMINISTIC_RULE = "DETERMINISTIC_RULE"
    PHYSICAL_TEST = "PHYSICAL_TEST"
    HUMAN_REVIEW = "HUMAN_REVIEW"
    LEGACY_DETERMINISTIC = "LEGACY_DETERMINISTIC"
    LLM = "LLM"


class ProofStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class PartIdentity:
    """First-class commercial hardware identity.

    ``mode`` describes how a manufacturer/commercial ecosystem expresses the
    product. ``binding_status`` and ``authority`` describe how strongly that
    expression is externally anchored. They do not imply electrical verification.

    ``identifier``/``family``/``variant`` remain compatibility aliases for the
    previous migration step. New callers should use the explicit fields.
    """

    mode: IdentityMode
    manufacturer: str = ""
    canonical_manufacturer: str = ""
    mpn: str = ""
    manufacturer_product_number: str = ""
    product_family: str = ""
    variant_attributes: FrozenValue = field(default_factory=tuple)
    ordering_code: str = ""
    catalog_sku: str = ""
    aliases: tuple[str, ...] = ()
    binding_status: IdentityBindingStatus = IdentityBindingStatus.UNANCHORED
    authority: IdentityAuthority = IdentityAuthority.UNKNOWN
    identity_evidence_refs: tuple[str, ...] = ()
    package_variant: str = ""
    display_name: str = ""
    # Backward-compatible constructor aliases.
    identifier: str = ""
    family: str = ""
    variant: str = ""

    def __post_init__(self) -> None:
        manufacturer = _text(self.manufacturer)
        canonical_manufacturer = _text(self.canonical_manufacturer) or manufacturer
        mpn = _text(self.mpn)
        manufacturer_product_number = _text(self.manufacturer_product_number)
        product_family = _text(self.product_family or self.family)
        ordering_code = _text(self.ordering_code)
        catalog_sku = _text(self.catalog_sku)
        identifier = _text(self.identifier)
        variant = _text(self.variant)
        variant_attributes = self.variant_attributes

        # Compatibility aliases are interpreted according to the explicit mode;
        # they never cause one identity mode to silently become another.
        if self.mode is IdentityMode.EXACT_MPN and not mpn:
            mpn = identifier
        elif self.mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER and not manufacturer_product_number:
            manufacturer_product_number = identifier
        elif self.mode is IdentityMode.ORDERING_TABLE and not ordering_code:
            ordering_code = identifier
        elif self.mode is IdentityMode.CATALOG_SKU and not catalog_sku:
            catalog_sku = identifier
        elif self.mode is IdentityMode.MANUFACTURER_PRODUCT_NAME and not self.display_name:
            object.__setattr__(self, "display_name", identifier)

        if self.mode is IdentityMode.FAMILY_VARIANT and variant and not variant_attributes:
            variant_attributes = (("variant", freeze_value(variant)),)
        elif self.mode is IdentityMode.ORDERING_TABLE and variant and not variant_attributes:
            variant_attributes = (("variant", freeze_value(variant)),)
        else:
            variant_attributes = freeze_value(variant_attributes)

        aliases = list(_clean_ids(tuple(self.aliases)))
        if manufacturer and canonical_manufacturer and manufacturer.casefold() != canonical_manufacturer.casefold():
            if manufacturer not in aliases:
                aliases.append(manufacturer)

        evidence_refs = _clean_ids(tuple(self.identity_evidence_refs))
        object.__setattr__(self, "manufacturer", manufacturer)
        object.__setattr__(self, "canonical_manufacturer", canonical_manufacturer)
        object.__setattr__(self, "mpn", mpn)
        object.__setattr__(self, "manufacturer_product_number", manufacturer_product_number)
        object.__setattr__(self, "product_family", product_family)
        object.__setattr__(self, "variant_attributes", variant_attributes)
        object.__setattr__(self, "ordering_code", ordering_code)
        object.__setattr__(self, "catalog_sku", catalog_sku)
        object.__setattr__(self, "aliases", tuple(aliases))
        object.__setattr__(self, "identity_evidence_refs", evidence_refs)
        object.__setattr__(self, "package_variant", _text(self.package_variant))
        object.__setattr__(self, "display_name", _text(self.display_name))

        # Keep compatibility views synchronized with the explicit fields.
        compatibility_identifier = {
            IdentityMode.EXACT_MPN: mpn,
            IdentityMode.MANUFACTURER_PRODUCT_NUMBER: manufacturer_product_number,
            IdentityMode.ORDERING_TABLE: ordering_code,
            IdentityMode.CATALOG_SKU: catalog_sku,
            IdentityMode.MANUFACTURER_PRODUCT_NAME: _text(self.display_name),
        }.get(self.mode, "")
        object.__setattr__(self, "identifier", compatibility_identifier)
        object.__setattr__(self, "family", product_family)
        if not variant:
            thawed = thaw_value(variant_attributes)
            if isinstance(thawed, Mapping) and len(thawed) == 1 and "variant" in thawed:
                variant = _text(thawed.get("variant"))
        object.__setattr__(self, "variant", variant)

        if self.mode is IdentityMode.EXACT_MPN and not mpn:
            raise ValueError("EXACT_MPN identity requires an MPN.")
        if self.mode is IdentityMode.MANUFACTURER_PRODUCT_NUMBER:
            if not manufacturer or not manufacturer_product_number:
                raise ValueError("MANUFACTURER_PRODUCT_NUMBER requires manufacturer and product number.")
        if self.mode is IdentityMode.FAMILY_VARIANT and not product_family:
            raise ValueError("FAMILY_VARIANT requires a product family.")
        if self.mode is IdentityMode.ORDERING_TABLE:
            if not manufacturer or not ordering_code:
                raise ValueError("ORDERING_TABLE requires manufacturer and ordering code.")
        if self.mode is IdentityMode.CATALOG_SKU and not catalog_sku:
            raise ValueError("CATALOG_SKU identity requires a catalog SKU.")
        if self.mode is IdentityMode.MANUFACTURER_PRODUCT_NAME:
            if not manufacturer or not _text(self.display_name):
                raise ValueError("MANUFACTURER_PRODUCT_NAME requires manufacturer and product name.")
        if self.binding_status is IdentityBindingStatus.EXACT_BOUND and not self.has_exact_expression:
            raise ValueError("EXACT_BOUND requires an exact commercial identity expression.")
        if self.binding_status is IdentityBindingStatus.FAMILY_BOUND and not product_family:
            raise ValueError("FAMILY_BOUND requires a product family.")

    @property
    def variant_mapping(self) -> dict[str, Any]:
        value = thaw_value(self.variant_attributes)
        return dict(value) if isinstance(value, Mapping) else {}

    @property
    def exact_identifier(self) -> str:
        return {
            IdentityMode.EXACT_MPN: self.mpn,
            IdentityMode.MANUFACTURER_PRODUCT_NUMBER: self.manufacturer_product_number,
            IdentityMode.ORDERING_TABLE: self.ordering_code,
            IdentityMode.CATALOG_SKU: self.catalog_sku,
            IdentityMode.MANUFACTURER_PRODUCT_NAME: self.display_name,
        }.get(self.mode, "")

    @property
    def has_exact_expression(self) -> bool:
        if self.mode is IdentityMode.FAMILY_VARIANT:
            return bool(self.product_family and self.variant_mapping)
        return bool(self.exact_identifier)

    @property
    def is_exact_bound(self) -> bool:
        return self.binding_status is IdentityBindingStatus.EXACT_BOUND and self.has_exact_expression

    @property
    def canonical_key(self) -> str:
        variant_items = tuple(sorted((key.casefold(), repr(freeze_value(value))) for key, value in self.variant_mapping.items()))
        fields = (
            self.mode.value,
            self.canonical_manufacturer.casefold(),
            self.mpn.casefold(),
            self.manufacturer_product_number.casefold(),
            self.product_family.casefold(),
            repr(variant_items),
            self.ordering_code.casefold(),
            self.catalog_sku.casefold(),
            self.package_variant.casefold(),
            self.display_name.casefold(),
        )
        return "|".join(fields)


@dataclass(frozen=True, slots=True)
class HardConstraint:
    constraint_id: str
    field: str
    operator: ConstraintOperator
    expected: FrozenValue
    unit: str = ""
    source_path: str = ""

    def __post_init__(self) -> None:
        if not _text(self.constraint_id) or not _text(self.field):
            raise ValueError("HardConstraint requires constraint_id and field.")
        object.__setattr__(self, "expected", freeze_value(self.expected))


@dataclass(frozen=True, slots=True)
class SoftConstraint:
    constraint_id: str
    field: str
    preference: FrozenValue
    weight: float = 1.0
    unit: str = ""
    source_path: str = ""

    def __post_init__(self) -> None:
        if not _text(self.constraint_id) or not _text(self.field):
            raise ValueError("SoftConstraint requires constraint_id and field.")
        if self.weight < 0:
            raise ValueError("SoftConstraint weight cannot be negative.")
        object.__setattr__(self, "preference", freeze_value(self.preference))


@dataclass(frozen=True, slots=True)
class ProofRequirement:
    requirement_id: str
    proof_type: str
    description: str = ""
    required_fact_types: tuple[str, ...] = ()
    mandatory: bool = True

    def __post_init__(self) -> None:
        if not _text(self.requirement_id) or not _text(self.proof_type):
            raise ValueError("ProofRequirement requires requirement_id and proof_type.")
        object.__setattr__(self, "required_fact_types", _clean_ids(self.required_fact_types))


@dataclass(frozen=True, slots=True)
class PreferredCandidate:
    candidate_id: str
    identity: PartIdentity | None = None
    label: str = ""
    rationale: str = ""
    locked: bool = False

    def __post_init__(self) -> None:
        if not _text(self.candidate_id):
            raise ValueError("PreferredCandidate requires candidate_id.")


@dataclass(frozen=True, slots=True)
class ComponentRequirement:
    """Architecture-to-selection contract for one physical hardware role.

    The requirement describes *what must be implemented*.  A preferred
    candidate may accelerate discovery, but it is not the implementation unless
    ``selection_policy`` is :class:`SelectionPolicy.EXACT_REQUIRED`.
    """

    requirement_id: str
    component_id: str
    role: str
    taxonomy: str = ""
    quantity: int = 1
    description: str = ""
    implementation_level: str = ""
    hard_constraints: tuple[HardConstraint, ...] = ()
    soft_constraints: tuple[SoftConstraint, ...] = ()
    proof_requirements: tuple[ProofRequirement, ...] = ()
    preferred_candidates: tuple[PreferredCandidate, ...] = ()
    selection_policy: SelectionPolicy = SelectionPolicy.REQUIREMENT_ONLY

    def __post_init__(self) -> None:
        if not _text(self.requirement_id) or not _text(self.component_id):
            raise ValueError("ComponentRequirement requires requirement_id and component_id.")
        if int(self.quantity or 0) < 1:
            raise ValueError("ComponentRequirement quantity must be at least one.")
        object.__setattr__(self, "quantity", int(self.quantity))
        if self.selection_policy is SelectionPolicy.EXACT_REQUIRED:
            locked = [
                item for item in self.preferred_candidates
                if item.locked and (item.identity is not None or _text(item.label))
            ]
            if not locked:
                raise ValueError("EXACT_REQUIRED ComponentRequirement requires a locked exact candidate expression.")

    @property
    def component_class(self) -> str:
        """Compatibility alias for callers that use component_class terminology."""
        return self.taxonomy

    @property
    def required_proof(self) -> tuple[ProofRequirement, ...]:
        """Compatibility alias matching the architecture contract vocabulary."""
        return self.proof_requirements


@dataclass(frozen=True, slots=True)
class EvidenceSource:
    """A ranked source candidate. It is not itself evidence bytes.

    Source discovery, source attempts, immutable evidence documents, and product
    identity are deliberately separate concepts. ``EvidenceSource`` only says
    *where* Maverick may retrieve evidence and what that source is expected to
    be useful for. A manufacturer URL is therefore not proof by itself.

    ``uri`` is retained for compatibility with the previous migration step;
    ``url`` is the preferred public spelling.
    """

    source_id: str
    uri: str
    source_type: str = ""
    authority: SourceAuthority = SourceAuthority.UNKNOWN
    manufacturer: str = ""
    publisher: str = ""
    expected_claims: tuple[str, ...] = ()
    discovery_method: str = ""
    identity_scope: str = ""
    ranking: int = 0
    status: SourceAttemptStatus = SourceAttemptStatus.UNTRIED
    attempts: tuple["SourceAttempt", ...] = ()
    authority_verified: bool = False
    trust_basis: str = ""
    discovered_by: str = ""

    def __post_init__(self) -> None:
        if not _text(self.source_id) or not _text(self.uri):
            raise ValueError("EvidenceSource requires source_id and uri.")
        object.__setattr__(self, "source_type", _text(self.source_type))
        object.__setattr__(self, "manufacturer", _text(self.manufacturer))
        object.__setattr__(self, "publisher", _text(self.publisher))
        object.__setattr__(self, "expected_claims", _clean_ids(tuple(self.expected_claims)))
        object.__setattr__(self, "discovery_method", _text(self.discovery_method))
        object.__setattr__(self, "identity_scope", _text(self.identity_scope))
        try:
            object.__setattr__(self, "ranking", int(self.ranking or 0))
        except (TypeError, ValueError):
            object.__setattr__(self, "ranking", 0)
        if not isinstance(self.status, SourceAttemptStatus):
            try:
                object.__setattr__(self, "status", SourceAttemptStatus(_text(self.status).upper()))
            except ValueError:
                object.__setattr__(self, "status", SourceAttemptStatus.UNTRIED)
        object.__setattr__(self, "attempts", tuple(self.attempts))
        object.__setattr__(self, "trust_basis", _text(self.trust_basis))
        object.__setattr__(self, "discovered_by", _text(self.discovered_by))

    @property
    def url(self) -> str:
        return self.uri

    @property
    def is_authoritative(self) -> bool:
        return bool(
            self.authority_verified
            and self.authority
            in {
                SourceAuthority.MANUFACTURER,
                SourceAuthority.STANDARDS_BODY,
                SourceAuthority.APPROVED_REFERENCE,
                SourceAuthority.USER_PROVIDED,
            }
        )


@dataclass(frozen=True, slots=True)
class SourceAttempt:
    attempt_id: str
    status: SourceAttemptStatus
    source_id: str = ""
    query: str = ""
    provider: str = ""
    operation: str = ""
    started_at: str = ""
    completed_at: str = ""
    error_type: str = ""
    error_message: str = ""

    def __post_init__(self) -> None:
        if not _text(self.attempt_id):
            raise ValueError("SourceAttempt requires attempt_id.")


@dataclass(frozen=True, slots=True)
class EvidenceDocument:
    """Immutable content-addressed snapshot created at the fetch boundary.

    A document records *what bytes Maverick retrieved* and their source
    provenance.  It intentionally does not assert that those bytes describe the
    selected part.  Identity binding, fact extraction, and proof happen later.

    ``locator``/``media_type``/``identity_binding`` remain compatibility fields
    for the dict-based runtime.  New ingestion code uses ``source_url``,
    ``mime_type`` and a separate :class:`EvidenceIdentityBinding`.
    """

    document_id: str
    source_id: str
    content_hash: str
    locator: str
    retrieved_at: str = ""
    media_type: str = ""
    title: str = ""
    revision: str = ""
    identity_binding: str = ""
    source_url: str = ""
    source_authority: SourceAuthority = SourceAuthority.UNKNOWN
    manufacturer: str = ""
    source_type: str = ""
    raw_storage_reference: str = ""
    parser_version: str = ""
    rendered: bool = False
    source_attempt_id: str = ""
    metadata: FrozenValue = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not _text(self.document_id) or not _text(self.source_id):
            raise ValueError("EvidenceDocument requires document_id and source_id.")
        digest = _text(self.content_hash).casefold()
        if not digest:
            raise ValueError("EvidenceDocument requires a content hash.")
        if not _text(self.locator or self.source_url):
            raise ValueError("EvidenceDocument requires a stable source locator.")
        if self.source_authority is not None and not isinstance(self.source_authority, SourceAuthority):
            try:
                object.__setattr__(self, "source_authority", SourceAuthority(_text(self.source_authority).upper()))
            except ValueError:
                object.__setattr__(self, "source_authority", SourceAuthority.UNKNOWN)
        source_url = _text(self.source_url or self.locator)
        media_type = _text(self.media_type)
        object.__setattr__(self, "content_hash", digest)
        object.__setattr__(self, "source_url", source_url)
        object.__setattr__(self, "locator", _text(self.locator or source_url))
        object.__setattr__(self, "media_type", media_type)
        object.__setattr__(self, "manufacturer", _text(self.manufacturer))
        object.__setattr__(self, "source_type", _text(self.source_type))
        object.__setattr__(self, "raw_storage_reference", _text(self.raw_storage_reference))
        object.__setattr__(self, "parser_version", _text(self.parser_version))
        object.__setattr__(self, "source_attempt_id", _text(self.source_attempt_id))
        object.__setattr__(self, "metadata", freeze_value(self.metadata))

    @property
    def mime_type(self) -> str:
        return self.media_type


@dataclass(frozen=True, slots=True)
class EvidenceIdentityBinding:
    """Result of binding a fetched document to one selected PartIdentity."""

    binding_id: str
    document_id: str
    selected_identity_key: str
    status: EvidenceIdentityBindingStatus = EvidenceIdentityBindingStatus.UNBOUND
    binding_scope: str = ""
    matched_identity: str = ""
    reason: str = ""
    identity_evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _text(self.binding_id) or not _text(self.document_id) or not _text(self.selected_identity_key):
            raise ValueError("EvidenceIdentityBinding requires binding_id, document_id, and selected identity.")
        if not isinstance(self.status, EvidenceIdentityBindingStatus):
            try:
                object.__setattr__(self, "status", EvidenceIdentityBindingStatus(_text(self.status).upper()))
            except ValueError:
                object.__setattr__(self, "status", EvidenceIdentityBindingStatus.UNBOUND)
        object.__setattr__(self, "binding_scope", _text(self.binding_scope))
        object.__setattr__(self, "matched_identity", _text(self.matched_identity))
        object.__setattr__(self, "reason", _text(self.reason))
        object.__setattr__(self, "identity_evidence_refs", _clean_ids(tuple(self.identity_evidence_refs)))

    @property
    def compatible(self) -> bool:
        return self.status is EvidenceIdentityBindingStatus.COMPATIBLE


@dataclass(frozen=True, slots=True, init=False)
class FactClaim:
    """One atomic, typed fact with provenance to exactly one evidence snapshot.

    New code uses ``fact_id``/``predicate``/``evidence_document_id`` and the
    extraction/provenance fields below.  The previous migration exposed
    ``claim_id``/``fact_type``/``evidence_document_ids``/``method``; read-only
    compatibility aliases and constructor aliases are retained while callers
    migrate.
    """

    fact_id: str
    subject_id: str
    predicate: str
    value: FrozenValue
    evidence_document_id: str
    source_authority: SourceAuthority
    unit: str
    page: int | None
    section: str
    text_anchor: str
    extraction_method: FactMethod
    confidence: float | None
    timestamp: str
    version: str

    def __init__(
        self,
        fact_id: str = "",
        subject_id: str = "",
        predicate: str = "",
        value: Any = None,
        evidence_document_id: str = "",
        source_authority: SourceAuthority | str = SourceAuthority.UNKNOWN,
        unit: str = "",
        page: int | None = None,
        section: str = "",
        text_anchor: str = "",
        extraction_method: FactMethod | str = FactMethod.IMPORTED,
        confidence: float | None = None,
        timestamp: str = "",
        version: str = "",
        *,
        # Backward-compatible aliases from the first typed-domain migration.
        claim_id: str = "",
        fact_type: str = "",
        evidence_document_ids: tuple[str, ...] = (),
        method: FactMethod | str | None = None,
        extracted_at: str = "",
        extractor_version: str = "",
    ) -> None:
        resolved_fact_id = _text(fact_id or claim_id)
        resolved_subject = _text(subject_id)
        resolved_predicate = _text(predicate or fact_type)
        legacy_docs = _clean_ids(tuple(evidence_document_ids))
        resolved_document = _text(evidence_document_id) or (legacy_docs[0] if len(legacy_docs) == 1 else "")
        if len(legacy_docs) > 1 and not _text(evidence_document_id):
            raise ValueError("FactClaim must point to exactly one EvidenceDocument; split multi-document facts into atomic claims.")
        if not resolved_fact_id or not resolved_subject or not resolved_predicate:
            raise ValueError("FactClaim requires fact_id, subject_id, and predicate.")
        if not resolved_document:
            raise ValueError("FactClaim requires provenance to exactly one EvidenceDocument.")
        if confidence is not None and not 0.0 <= float(confidence) <= 1.0:
            raise ValueError("FactClaim confidence must be between 0 and 1.")

        authority = source_authority
        if not isinstance(authority, SourceAuthority):
            try:
                authority = SourceAuthority(_text(authority).upper())
            except ValueError:
                authority = SourceAuthority.UNKNOWN
        extraction = method if method is not None else extraction_method
        if not isinstance(extraction, FactMethod):
            try:
                extraction = FactMethod(_text(extraction).upper())
            except ValueError:
                extraction = FactMethod.IMPORTED
        resolved_page: int | None
        try:
            parsed_page = int(page) if page is not None and _text(page) else None
            resolved_page = parsed_page if parsed_page and parsed_page > 0 else None
        except (TypeError, ValueError):
            resolved_page = None

        object.__setattr__(self, "fact_id", resolved_fact_id)
        object.__setattr__(self, "subject_id", resolved_subject)
        object.__setattr__(self, "predicate", resolved_predicate)
        object.__setattr__(self, "value", freeze_value(value))
        object.__setattr__(self, "evidence_document_id", resolved_document)
        object.__setattr__(self, "source_authority", authority)
        object.__setattr__(self, "unit", _text(unit))
        object.__setattr__(self, "page", resolved_page)
        object.__setattr__(self, "section", _text(section))
        object.__setattr__(self, "text_anchor", _text(text_anchor))
        object.__setattr__(self, "extraction_method", extraction)
        object.__setattr__(self, "confidence", None if confidence is None else float(confidence))
        object.__setattr__(self, "timestamp", _text(timestamp or extracted_at))
        object.__setattr__(self, "version", _text(version or extractor_version))

    @property
    def claim_id(self) -> str:
        return self.fact_id

    @property
    def fact_type(self) -> str:
        return self.predicate

    @property
    def evidence_document_ids(self) -> tuple[str, ...]:
        return (self.evidence_document_id,)

    @property
    def method(self) -> FactMethod:
        return self.extraction_method

    @property
    def extracted_at(self) -> str:
        return self.timestamp

    @property
    def extractor_version(self) -> str:
        return self.version

    @property
    def subject_identity(self) -> str:
        return self.subject_id


@dataclass(frozen=True, slots=True)
class ProofClaim:
    """A proposition evaluated from facts, not directly from model prose."""

    claim_id: str
    proof_requirement_id: str
    subject_id: str
    predicate: str
    fact_claim_ids: tuple[str, ...]
    evaluation_method: ProofMethod
    expected: FrozenValue = None
    operator: ConstraintOperator | None = None

    def __post_init__(self) -> None:
        if not _text(self.claim_id) or not _text(self.proof_requirement_id) or not _text(self.subject_id):
            raise ValueError("ProofClaim requires claim_id, proof_requirement_id, and subject_id.")
        fact_ids = _clean_ids(self.fact_claim_ids)
        if not fact_ids:
            raise ValueError("ProofClaim requires provenance to one or more FactClaims.")
        object.__setattr__(self, "fact_claim_ids", fact_ids)
        object.__setattr__(self, "expected", freeze_value(self.expected))


@dataclass(frozen=True, slots=True)
class ProofResult:
    claim: ProofClaim
    status: ProofStatus
    reason: str = ""
    evaluated_at: str = ""

    def __post_init__(self) -> None:
        # Models can extract/organize evidence, but a model assertion is never a
        # deterministic proof.  It may only result in UNKNOWN/FAIL until another
        # evaluator closes the claim.
        if self.status is ProofStatus.PASS and self.claim.evaluation_method is ProofMethod.LLM:
            raise ValueError("An LLM-generated proof claim can never directly create PASS.")


@dataclass(frozen=True, slots=True)
class CandidatePart:
    """A discovered/selected candidate.  Presence of identity is not verification."""

    candidate_id: str
    requirement_id: str
    identity: PartIdentity | None = None
    display_name: str = ""
    discovery_source_ids: tuple[str, ...] = ()
    source_attempt_ids: tuple[str, ...] = ()
    evidence_document_ids: tuple[str, ...] = ()
    fact_claims: tuple[FactClaim, ...] = ()

    def __post_init__(self) -> None:
        if not _text(self.candidate_id) or not _text(self.requirement_id):
            raise ValueError("CandidatePart requires candidate_id and requirement_id.")
        discovery_ids = _clean_ids(self.discovery_source_ids)
        attempt_ids = _clean_ids(self.source_attempt_ids)
        evidence_ids = _clean_ids(self.evidence_document_ids)
        object.__setattr__(self, "discovery_source_ids", discovery_ids)
        object.__setattr__(self, "source_attempt_ids", attempt_ids)
        object.__setattr__(self, "evidence_document_ids", evidence_ids)
        evidence_set = set(evidence_ids)
        for fact in self.fact_claims:
            missing = set(fact.evidence_document_ids) - evidence_set
            if missing:
                raise ValueError(
                    f"FactClaim {fact.claim_id} references EvidenceDocument IDs not attached to candidate: {sorted(missing)}"
                )


@dataclass(frozen=True, slots=True)
class VerifiedPart:
    """A candidate promoted only after all required typed proofs PASS."""

    verified_part_id: str
    candidate: CandidatePart
    required_proof_requirement_ids: tuple[str, ...]
    proof_results: tuple[ProofResult, ...]
    verified_at: str = ""

    def __post_init__(self) -> None:
        if not _text(self.verified_part_id):
            raise ValueError("VerifiedPart requires verified_part_id.")
        if self.candidate.identity is None:
            raise ValueError("VerifiedPart requires a candidate with a concrete identity.")
        required = _clean_ids(self.required_proof_requirement_ids)
        if not required:
            raise ValueError("VerifiedPart requires at least one proof requirement.")
        if not self.proof_results:
            raise ValueError("VerifiedPart requires proof results.")
        object.__setattr__(self, "required_proof_requirement_ids", required)

        known_fact_ids = {fact.claim_id for fact in self.candidate.fact_claims}
        covered: set[str] = set()
        for result in self.proof_results:
            if result.status is not ProofStatus.PASS:
                raise ValueError("VerifiedPart cannot contain FAIL or UNKNOWN required proofs.")
            unknown_facts = set(result.claim.fact_claim_ids) - known_fact_ids
            if unknown_facts:
                raise ValueError(
                    f"ProofClaim {result.claim.claim_id} references unknown FactClaims: {sorted(unknown_facts)}"
                )
            covered.add(result.claim.proof_requirement_id)
        missing = set(required) - covered
        if missing:
            raise ValueError(f"VerifiedPart is missing required proof results: {sorted(missing)}")


__all__ = [
    "CandidatePart",
    "ComponentRequirement",
    "ConstraintOperator",
    "EvidenceDocument",
    "EvidenceSource",
    "FactClaim",
    "FactMethod",
    "FactPredicate",
    "HardConstraint",
    "IdentityAuthority",
    "IdentityBindingStatus",
    "IdentityMode",
    "PartIdentity",
    "PreferredCandidate",
    "ProofClaim",
    "ProofMethod",
    "ProofRequirement",
    "ProofResult",
    "ProofStatus",
    "SoftConstraint",
    "SourceAttempt",
    "SourceAttemptStatus",
    "SourceAuthority",
    "VerifiedPart",
    "freeze_value",
    "thaw_value",
]
