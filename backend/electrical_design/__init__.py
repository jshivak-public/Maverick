"""Canonical electrical-realization contracts between architecture and schematic.

Architecture remains authoritative for functional topology.  This package owns
physical electrical realization facts and readiness obligations without turning
unknown part/pin/datasheet details into architecture structural blockers.
"""

from .models import (
    CalculationRecord,
    CircuitBlock,
    CircuitComponent,
    CircuitTerminal,
    DatasheetFact,
    ElectricalDesignRevision,
    ElectricalFinding,
    ElectricalReadinessReport,
    ElectricalRequirements,
    ImplementationClass,
    ImplementationRole,
    InterfaceEndpoint,
    InterfaceIntent,
    PhysicalTerminal,
    PhysicalTerminalStatus,
    PartResolutionStatus,
    PartVerificationState,
    TerminalResolutionStatus,
    SupportAuthority,
    SupportObligationStatus,
    SupportSynthesisStatus,
    ElectricalGateStatus,
    SemanticNetlistStatus,
    SelectedPart,
    SemanticNet,
)
from .realization import build_electrical_design_revision, classify_component
from .part_resolution import PartResolutionService, evaluate_hard_constraints, extract_hard_constraints, resolve_electrical_parts
from .readiness import build_readiness_report
from .terminal_cache import NormalizedPhysicalTerminalCache
from .terminal_resolution import PhysicalTerminalCatalogService, filter_renderer_endpoints, normalize_terminal_catalog, resolve_revision_terminals
from .support_synthesis import datasheet_facts_from_selected_part, merge_datasheet_facts, synthesize_circuit_blocks, validate_support_circuits
from .semantic_netlist import synthesize_semantic_netlist, validate_semantic_netlist
from .analysis import analyze_electrical_design
from .units import Quantity, UnitError, parse_quantity, quantity_from_domain, try_quantity

__all__ = [
    "CalculationRecord",
    "CircuitBlock",
    "CircuitComponent",
    "CircuitTerminal",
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
    "PartVerificationState",
    "TerminalResolutionStatus",
    "SupportAuthority",
    "SupportObligationStatus",
    "SupportSynthesisStatus",
    "ElectricalGateStatus",
    "SemanticNetlistStatus",
    "SelectedPart",
    "SemanticNet",
    "PartResolutionService",
    "NormalizedPhysicalTerminalCache",
    "PhysicalTerminalCatalogService",
    "filter_renderer_endpoints",
    "normalize_terminal_catalog",
    "resolve_revision_terminals",
    "datasheet_facts_from_selected_part",
    "merge_datasheet_facts",
    "synthesize_circuit_blocks",
    "validate_support_circuits",
    "synthesize_semantic_netlist",
    "validate_semantic_netlist",
    "analyze_electrical_design",
    "Quantity",
    "UnitError",
    "parse_quantity",
    "quantity_from_domain",
    "try_quantity",
    "build_electrical_design_revision",
    "evaluate_hard_constraints",
    "extract_hard_constraints",
    "resolve_electrical_parts",
    "build_readiness_report",
    "classify_component",
]
