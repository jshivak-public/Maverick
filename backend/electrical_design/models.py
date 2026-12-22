"""Typed records for Maverick's canonical electrical-realization domain."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from enum import Enum
from typing import Any, Dict, List, Optional


class PhysicalTerminalStatus(str, Enum):
    UNRESOLVED = "unresolved"
    PROPOSED = "proposed"
    DOCUMENT_SUPPORTED = "document_supported"
    DETERMINISTICALLY_VERIFIED = "deterministically_verified"
    USER_VERIFIED = "user_verified"


class PartResolutionStatus(str, Enum):
    PARTS_UNRESOLVED = "parts_unresolved"
    PARTS_RESOLVING = "parts_resolving"
    PARTS_RESOLVED = "parts_resolved"
    EVIDENCE_INCOMPLETE = "evidence_incomplete"


class PartProofState(str, Enum):
    UNRESOLVED_ROLE = "UNRESOLVED_ROLE"
    IDENTITY_PROPOSED = "IDENTITY_PROPOSED"
    IDENTITY_SELECTED = "IDENTITY_SELECTED"
    MANUFACTURER_VERIFIED = "MANUFACTURER_VERIFIED"
    OFFICIAL_DOCUMENT_FOUND = "OFFICIAL_DOCUMENT_FOUND"
    RATINGS_PARTIAL = "RATINGS_PARTIAL"
    RATINGS_VERIFIED = "RATINGS_VERIFIED"
    INTERFACE_PARTIAL = "INTERFACE_PARTIAL"
    INTERFACE_VERIFIED = "INTERFACE_VERIFIED"
    TERMINALS_PARTIAL = "TERMINALS_PARTIAL"
    TERMINALS_VERIFIED = "TERMINALS_VERIFIED"
    SUPPORT_FACTS_VERIFIED = "SUPPORT_FACTS_VERIFIED"
    FULLY_RESOLVED = "FULLY_RESOLVED"
    REPLACEMENT_REQUIRED = "REPLACEMENT_REQUIRED"
    WAITING_FOR_EXTERNAL_EVIDENCE = "WAITING_FOR_EXTERNAL_EVIDENCE"
    WAITING_FOR_USER_DECISION = "WAITING_FOR_USER_DECISION"


class PartVerificationState(str, Enum):
    """Canonical monotonic verification milestones layered over legacy proof_state."""

    UNRESOLVED = "UNRESOLVED"
    CANDIDATE_SELECTED = "CANDIDATE_SELECTED"
    IDENTITY_BOUND = "IDENTITY_BOUND"
    AUTHORITATIVE_SOURCE_FOUND = "AUTHORITATIVE_SOURCE_FOUND"
    DOCUMENT_BOUND = "DOCUMENT_BOUND"
    FACTS_EXTRACTED = "FACTS_EXTRACTED"
    PROOF_EVALUATED = "PROOF_EVALUATED"
    VERIFIED = "VERIFIED"


class TerminalResolutionStatus(str, Enum):
    TERMINALS_UNRESOLVED = "terminals_unresolved"
    TERMINALS_RESOLVING = "terminals_resolving"
    TERMINALS_PARTIAL = "terminals_partial"
    DESIGN_DECISION_REQUIRED = "design_decision_required"
    TERMINALS_RESOLVED = "terminals_resolved"


class SupportSynthesisStatus(str, Enum):
    SUPPORT_UNRESOLVED = "support_unresolved"
    SUPPORT_SYNTHESIZING = "support_synthesizing"
    SUPPORT_PENDING_DEPENDENCY = "support_pending_dependency"
    SUPPORT_PROVISIONAL = "support_provisional"
    SUPPORT_RESOLVED = "support_resolved"


class SupportObligationStatus(str, Enum):
    NOT_APPLICABLE = "not_applicable"
    PENDING_DEPENDENCY = "pending_dependency"
    UNRESOLVED = "unresolved"
    PROVISIONAL = "provisional"
    RESOLVED = "resolved"
    VERIFIED = "verified"


class ElectricalGateStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    PENDING = "pending"
    VERIFICATION_REQUIRED = "verification_required"
    NOT_APPLICABLE = "not_applicable"


class SemanticNetlistStatus(str, Enum):
    NETLIST_UNRESOLVED = "netlist_unresolved"
    NETLIST_PARTIAL = "netlist_partial"
    NETLIST_RESOLVED = "netlist_resolved"


class SupportAuthority(str, Enum):
    MANUFACTURER_REFERENCE = "manufacturer_reference"
    DATASHEET_REQUIREMENT = "datasheet_requirement"
    DETERMINISTIC_CALCULATION = "deterministic_calculation"
    DETERMINISTIC_ENGINEERING_RULE = "deterministic_engineering_rule"
    GENERIC_ENGINEERING_RULE = "generic_engineering_rule"
    UNRESOLVED = "unresolved"


class ImplementationClass(str, Enum):
    USER_SUPPLIED_DEVICE = "user_supplied_device"
    EXTERNAL_DEVICE = "external_device"
    PREBUILT_MODULE = "prebuilt_module"
    BOARD_MODULE = "board_module"
    BARE_IC = "bare_ic"
    DISCRETE_COMPONENT = "discrete_component"
    CONNECTOR = "connector"
    MECHANICAL_ONLY = "mechanical_only"


@dataclass(frozen=True)
class Traceability:
    architecture_revision_id: str
    architecture_component_ids: List[str] = field(default_factory=list)
    architecture_interface_ids: List[str] = field(default_factory=list)
    requirement_ids: List[str] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class ElectricalRequirements:
    id: str
    kind: str
    subject_type: str
    subject_id: str
    description: str
    status: str = PhysicalTerminalStatus.UNRESOLVED.value
    blocking_scope: str = "electrical_realization"
    required: bool = True
    traceability: Traceability = field(default_factory=lambda: Traceability(""))
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ImplementationRole:
    id: str
    component_id: str
    implementation_class: str
    confidence: float
    basis: List[str]
    requires_internal_circuit_synthesis: bool
    expose_external_terminals_only: bool
    included_in_electrical_realization: bool
    traceability: Traceability


@dataclass(frozen=True)
class InterfaceEndpoint:
    component_id: str
    logical_role: str
    protocol: str
    direction: str
    voltage_domain: str = ""
    physical_terminal: Optional[str] = None
    physical_terminal_id: str = ""
    physical_pin_number: str = ""
    pad_number: str = ""
    candidate_terminal_ids: List[str] = field(default_factory=list)
    physical_terminal_status: str = PhysicalTerminalStatus.UNRESOLVED.value
    evidence_id: str = ""
    confidence: float = 0.0


@dataclass(frozen=True)
class InterfaceIntent:
    id: str
    architecture_interface_id: str
    protocol: str
    source: InterfaceEndpoint
    target: InterfaceEndpoint
    requirement_ids: List[str]
    evidence_ids: List[str]
    traceability: Traceability
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SelectedPart:
    id: str
    component_id: str
    implementation_requirement: Dict[str, Any] = field(default_factory=dict)
    selection_constraints: Dict[str, Any] = field(default_factory=dict)
    candidate_identity: Dict[str, Any] = field(default_factory=dict)
    selected_exact_identity: Dict[str, Any] = field(default_factory=dict)
    manufacturer: str = ""
    mpn: str = ""
    exact_part: str = ""
    model: str = ""
    product_family: str = ""
    package_variant: str = ""
    orderable_variant: str = ""
    display_description: str = ""
    user_locked_identity: bool = False
    maverick_replaceable_identity: bool = False
    normalized_identity: Dict[str, Any] = field(default_factory=dict)
    family_relationship: Dict[str, Any] = field(default_factory=dict)
    part_type: str = ""
    implementation_level: str = ""
    selection_status: str = PhysicalTerminalStatus.UNRESOLVED.value
    module_classification: str = ""
    package: str = ""
    symbol_id: str = ""
    footprint_id: str = ""
    footprint: str = ""
    datasheet_url: str = ""
    datasheet_source: str = ""
    datasheet_revision: str = ""
    lifecycle_status: str = ""
    availability_status: str = ""
    source_confidence: float = 0.0
    source_provider: str = ""
    selection_reason: str = ""
    hard_constraint_pass: Optional[bool] = None
    hard_constraint_count: int = 0
    unverified_constraints: List[str] = field(default_factory=list)
    rejection_reasons: List[str] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)
    evidence_revision: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    evidence_records: List[Dict[str, Any]] = field(default_factory=list)
    evidence_attempt_diagnostics: List[Dict[str, Any]] = field(default_factory=list)
    hardware_evidence_research: Dict[str, Any] = field(default_factory=dict)
    authoritative_evidence_cache: Dict[str, Any] = field(default_factory=dict)
    # Preserve partial authoritative implementation facts between bounded
    # resolution passes. These fields are not release authority by themselves;
    # build_implementation_proof and the later terminal/ERC stages still decide
    # whether the part is physically realizable.
    specifications: Dict[str, Any] = field(default_factory=dict)
    ratings: Dict[str, Any] = field(default_factory=dict)
    interfaces: List[Any] = field(default_factory=list)
    interface_contract: Dict[str, Any] = field(default_factory=dict)
    connector_contract: Dict[str, Any] = field(default_factory=dict)
    verified_physical_terminals: List[Dict[str, Any]] = field(default_factory=list)
    source_kind: str = ""
    product_code: str = ""
    manufacturer_product_url: str = ""
    official_product_url: str = ""
    manufacturer_domain: str = ""
    manufacturer_domain_trusted: bool = False
    manufacturer_trust_basis: str = ""
    resolution_wait_state: str = ""
    part_resolution_state: str = PartProofState.UNRESOLVED_ROLE.value
    proof_state: str = PartProofState.UNRESOLVED_ROLE.value
    last_durable_proof_state: str = PartProofState.UNRESOLVED_ROLE.value
    verification_state: str = PartVerificationState.UNRESOLVED.value
    last_durable_verification_state: str = PartVerificationState.UNRESOLVED.value
    verification_dependency_fingerprints: Dict[str, str] = field(default_factory=dict)
    verification_dependency_snapshot: Dict[str, Any] = field(default_factory=dict)
    current_strategy: str = ""
    resolution_attempts: Dict[str, int] = field(default_factory=dict)
    resolution_invalidations: List[Dict[str, Any]] = field(default_factory=list)
    resolution_state_history: List[Dict[str, Any]] = field(default_factory=list)
    state_architecture_revision_id: str = ""
    selected_identity_fingerprint: str = ""
    replacement_of_identity: str = ""
    resolution_diagnostics: Dict[str, Any] = field(default_factory=dict)
    proof_work_queue: List[Dict[str, Any]] = field(default_factory=list)
    proof_action_history: List[Dict[str, Any]] = field(default_factory=list)
    proof_checkpoint_history: List[Dict[str, Any]] = field(default_factory=list)
    implementation_proof: Dict[str, Any] = field(default_factory=dict)
    traceability: Traceability = field(default_factory=lambda: Traceability(""))


@dataclass(frozen=True)
class PhysicalTerminal:
    """Authoritative physical pin/pad/connector terminal.

    A record is valid only when its source is a verified part/module catalog, a
    user-verified definition, normalized manufacturer evidence, or an explicit
    connector specification. Architecture labels alone are never authority.
    Legacy ``terminal`` / ``terminal_type`` fields remain for compatibility.
    """
    id: str
    component_id: str
    terminal: str
    part_id: str = ""
    physical_pin_number: str = ""
    pad_number: str = ""
    pin_name: str = ""
    alternate_functions: List[str] = field(default_factory=list)
    electrical_type: str = ""
    direction: str = ""
    power_domain: str = ""
    logic_domain: str = ""
    absolute_max: Dict[str, Any] = field(default_factory=dict)
    recommended_operating_range: Dict[str, Any] = field(default_factory=dict)
    source: Dict[str, Any] = field(default_factory=dict)
    source_document: str = ""
    source_page: Optional[int] = None
    source_section: str = ""
    part_revision: str = ""
    accessibility: str = ""
    external_internal_classification: str = ""
    confidence: float = 0.0
    logical_roles: List[str] = field(default_factory=list)
    terminal_type: str = ""
    status: str = PhysicalTerminalStatus.UNRESOLVED.value
    verification_status: str = PhysicalTerminalStatus.UNRESOLVED.value
    evidence_id: str = ""
    evidence_ids: List[str] = field(default_factory=list)
    exposed: bool = True
    required: bool = False
    nc: bool = False
    exclusive: bool = True
    connector_id: str = ""
    traceability: Traceability = field(default_factory=lambda: Traceability(""))


@dataclass(frozen=True)
class DatasheetFact:
    id: str
    component_id: str
    fact_key: str
    value: Any
    unit: str = ""
    status: str = PhysicalTerminalStatus.UNRESOLVED.value
    evidence_id: str = ""
    source_authority: str = SupportAuthority.DATASHEET_REQUIREMENT.value
    source_reference: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    traceability: Traceability = field(default_factory=lambda: Traceability(""))


@dataclass(frozen=True)
class CircuitTerminal:
    """Canonical circuit-topology endpoint for a synthesized component.

    Circuit terminals are not package pins. They give CircuitBlock and future
    SemanticNet synthesis a stable endpoint identity while preserving the
    PhysicalTerminal authority rule: an exact package pin/pad record is created
    only after evidence-backed support-part selection resolves it.
    """
    id: str
    circuit_component_id: str
    name: str
    electrical_type: str = ""
    direction: str = "passive"
    physical_terminal_id: str = ""
    physical_terminal_status: str = PhysicalTerminalStatus.UNRESOLVED.value
    required: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)
    traceability: Traceability = field(default_factory=lambda: Traceability(""))


@dataclass(frozen=True)
class CircuitComponent:
    """Canonical support/implementation component owned by a CircuitBlock.

    These records are electrical design objects, not BOM notes. A synthesized
    support component carries terminal identities and explicit future
    connection requirements so semantic-netlist synthesis can wire it without
    recreating design intent from prose.
    """
    id: str
    circuit_block_id: str
    owner_component_id: str
    kind: str
    role: str
    reason_required: str
    status: str
    value: Any = None
    unit: str = ""
    value_status: str = PhysicalTerminalStatus.UNRESOLVED.value
    authority: str = SupportAuthority.UNRESOLVED.value
    authority_rank: int = 5
    selected_part_id: str = ""
    circuit_terminal_ids: List[str] = field(default_factory=list)
    physical_terminal_ids: List[str] = field(default_factory=list)
    semantic_net_ids: List[str] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)
    calculation_ids: List[str] = field(default_factory=list)
    placement_constraint: str = ""
    connection_requirements: List[Dict[str, Any]] = field(default_factory=list)
    connectivity_status: str = "pending_semantic_netlist"
    required: bool = True
    provisional: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)
    traceability: Traceability = field(default_factory=lambda: Traceability(""))


@dataclass(frozen=True)
class CircuitBlock:
    id: str
    component_ids: List[str]
    kind: str
    status: str
    description: str
    terminal_ids: List[str] = field(default_factory=list)
    circuit_terminal_ids: List[str] = field(default_factory=list)
    semantic_net_ids: List[str] = field(default_factory=list)
    owner_component_id: str = ""
    architecture_interface_ids: List[str] = field(default_factory=list)
    support_component_ids: List[str] = field(default_factory=list)
    primary_part_ids: List[str] = field(default_factory=list)
    requirement_ids: List[str] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)
    calculation_ids: List[str] = field(default_factory=list)
    unresolved_decision_ids: List[str] = field(default_factory=list)
    synthesis_authority: str = SupportAuthority.UNRESOLVED.value
    metadata: Dict[str, Any] = field(default_factory=dict)
    traceability: Traceability = field(default_factory=lambda: Traceability(""))


@dataclass(frozen=True)
class CalculationRecord:
    """Auditable deterministic electrical calculation.

    ``id/kind/expression/inputs/unit`` are retained for compatibility with the
    earlier support-synthesis calculations. The richer fields are the canonical
    ERC contract; __post_init__ mirrors legacy fields into them.
    """
    id: str
    kind: str
    expression: str
    inputs: Dict[str, Any]
    result: Any = None
    unit: str = ""
    status: str = PhysicalTerminalStatus.UNRESOLVED.value
    traceability: Traceability = field(default_factory=lambda: Traceability(""))
    calculation_id: str = ""
    rule_id: str = ""
    equation: str = ""
    typed_inputs: Dict[str, Any] = field(default_factory=dict)
    units: str = ""
    evidence_ids: List[str] = field(default_factory=list)
    assumptions: List[str] = field(default_factory=list)
    limit: Dict[str, Any] = field(default_factory=dict)
    margin: Dict[str, Any] = field(default_factory=dict)
    affected_parts: List[str] = field(default_factory=list)
    affected_nets: List[str] = field(default_factory=list)
    deterministic: bool = True
    overridable: bool = False

    def __post_init__(self) -> None:
        if not self.calculation_id:
            object.__setattr__(self, "calculation_id", self.id)
        if not self.rule_id:
            object.__setattr__(self, "rule_id", self.kind)
        if not self.equation:
            object.__setattr__(self, "equation", self.expression)
        if not self.typed_inputs:
            object.__setattr__(self, "typed_inputs", dict(self.inputs))
        if not self.units:
            object.__setattr__(self, "units", self.unit)


@dataclass(frozen=True)
class SemanticNet:
    """Canonical electrical connectivity with no geometry.

    Architecture interfaces may be traced into one or more SemanticNet records,
    but they are never themselves physical nets. Endpoints identify the selected
    physical part and, when resolved, the evidence-backed PhysicalTerminal.
    CircuitTerminal identifiers may appear on partial nets while a support part
    is still waiting for exact package-terminal realization.
    """
    id: str
    name: str = ""
    net_class: str = "SIGNAL"
    voltage_domain: str = ""
    signal_type: str = "signal"
    endpoints: List[Dict[str, Any]] = field(default_factory=list)
    physical_pin_numbers: List[str] = field(default_factory=list)
    part_ids: List[str] = field(default_factory=list)
    circuit_block_ids: List[str] = field(default_factory=list)
    architecture_intent_ids: List[str] = field(default_factory=list)
    calculation_ids: List[str] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)
    architecture_interface_ids: List[str] = field(default_factory=list)
    protocol: str = ""
    logical_roles: List[str] = field(default_factory=list)
    endpoint_component_ids: List[str] = field(default_factory=list)
    dependency_phase: str = "functional"
    dependency_order: int = 50
    realization_status: str = "partial"
    physical_net_id: str = ""
    traceability: Traceability = field(default_factory=lambda: Traceability(""))
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ElectricalFinding:
    id: str
    code: str
    severity: str
    subject_type: str
    subject_id: str
    message: str
    requirement_ids: List[str] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)
    traceability: Traceability = field(default_factory=lambda: Traceability(""))
    classification: str = ""
    root_cause_id: str = ""
    parent_finding_id: str = ""
    dependency_root_id: str = ""
    related_issue_count: int = 0
    is_root_cause_representative: bool = False
    affected_part_ids: List[str] = field(default_factory=list)
    affected_terminal_ids: List[str] = field(default_factory=list)
    affected_net_ids: List[str] = field(default_factory=list)
    affected_circuit_block_ids: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class ElectricalReadinessReport:
    readiness_percent: int
    total_obligations: int
    closed_obligations: int
    open_obligations: int
    by_kind: Dict[str, Dict[str, int]]
    obligations: List[Dict[str, Any]]
    deterministic: bool = True


@dataclass(frozen=True)
class ElectricalDesignRevision:
    schema_version: str
    project_id: str
    revision: int
    electrical_design_revision_id: str
    parent_electrical_design_revision_id: str
    content_hash: str
    architecture_revision: int
    architecture_revision_id: str
    status: str
    electrical_requirements: List[Dict[str, Any]]
    interface_intents: List[Dict[str, Any]]
    implementation_roles: List[Dict[str, Any]]
    selected_parts: List[Dict[str, Any]]
    physical_terminals: List[Dict[str, Any]]
    datasheet_facts: List[Dict[str, Any]]
    circuit_blocks: List[Dict[str, Any]]
    circuit_components: List[Dict[str, Any]]
    circuit_terminals: List[Dict[str, Any]]
    calculation_records: List[Dict[str, Any]]
    semantic_nets: List[Dict[str, Any]]
    findings: List[Dict[str, Any]]
    readiness_report: Dict[str, Any]
    revision_history: List[Dict[str, Any]]
    part_resolution_status: str = PartResolutionStatus.PARTS_UNRESOLVED.value
    # Full implementation/BOM verification and schematic electrical readiness are
    # intentionally distinct. Off-board COTS devices may be safe to wire as
    # authoritative black-box contracts while procurement evidence remains open.
    parts_ready: bool = False
    schematic_parts_ready: bool = False
    terminal_resolution_status: str = TerminalResolutionStatus.TERMINALS_UNRESOLVED.value
    wiring_ready: bool = False
    part_resolution_summary: Dict[str, Any] = field(default_factory=dict)
    terminal_resolution_summary: Dict[str, Any] = field(default_factory=dict)
    support_synthesis_status: str = SupportSynthesisStatus.SUPPORT_UNRESOLVED.value
    support_ready: bool = False
    support_netlist_ready: bool = False
    support_synthesis_summary: Dict[str, Any] = field(default_factory=dict)
    support_obligations: List[Dict[str, Any]] = field(default_factory=list)
    semantic_netlist_status: str = SemanticNetlistStatus.NETLIST_UNRESOLVED.value
    semantic_netlist_ready: bool = False
    semantic_netlist_summary: Dict[str, Any] = field(default_factory=dict)
    deterministic_gates: List[Dict[str, Any]] = field(default_factory=list)
    erc_rule_results: List[Dict[str, Any]] = field(default_factory=list)
    erc_status: str = "verification_required"
    complete_reviewable: bool = False
    electrical_analysis_summary: Dict[str, Any] = field(default_factory=dict)
    finding_summary: Dict[str, Any] = field(default_factory=dict)


def to_primitive(value: Any) -> Any:
    """Serialize typed records without leaking Enum objects to JSON payloads."""
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return to_primitive(asdict(value))
    if isinstance(value, dict):
        return {str(key): to_primitive(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_primitive(item) for item in value]
    return value


__all__ = [
    "CalculationRecord",
    "CircuitBlock",
    "CircuitComponent",
    "DatasheetFact",
    "ElectricalDesignRevision",
    "ElectricalFinding",
    "ElectricalReadinessReport",
    "ElectricalRequirements",
    "ImplementationClass",
    "ImplementationRole",
    "InterfaceEndpoint",
    "InterfaceIntent",
    "PhysicalTerminal",
    "PhysicalTerminalStatus",
    "PartResolutionStatus",
    "TerminalResolutionStatus",
    "SupportAuthority",
    "SupportObligationStatus",
    "SupportSynthesisStatus",
    "ElectricalGateStatus",
    "SemanticNetlistStatus",
    "SelectedPart",
    "SemanticNet",
    "Traceability",
    "to_primitive",
]
